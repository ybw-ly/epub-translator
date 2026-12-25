# -*- coding: utf-8 -*-
"""翻译任务循环：DB 驱动队列、并发 worker、对齐降级链、熔断、优雅取消。

生产者从 SQLite 取 pending 块组批 → asyncio.Queue → N 个 worker 并发翻译并回填。
暂停 = cancel_event 置位：worker 在飞请求被取消，translating 块回 pending。
断点续翻 = 状态本身在 DB，重新 start 即从 pending 续跑。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from .. import db
from ..config import PROJECTS_DIR, get_settings
from .client import BalanceError, DeepSeekClient, GoogleTranslateClient, TranslateError
from .prompts import build_messages

MAX_SINGLE = 2500          # 超长段预检：直接单发
MAX_ALIGN_DEPTH = 2        # 拆半重试最大深度
SINGLE_RETRY = 2           # 单发重试次数
CIRCUIT_BREAK = 10         # 连续失败熔断阈值
CONTEXT_KEEP = 2           # 批间参考译文条数


class PausedError(Exception):
    """任务被用户暂停。"""


class NoKeyError(Exception):
    """未配置 API key。"""


class TaskState:
    """共享任务状态。"""

    def __init__(self):
        self.tokens_in = 0
        self.tokens_out = 0
        self.saved_in = self.saved_out = 0
        self.consec_fail = 0
        self.recent_translations: list[str] = []
        self.blocks_done = 0
        self.blocks_failed = 0
        self.pause_reason = ""


async def translate_project(
    pid: str,
    cancel_event: asyncio.Event,
    concurrency: int = 0,
    batch_size: int = 0,
) -> dict:
    """翻译整个项目。结束返回 {stopped, reason, stats}。"""
    s = get_settings()
    concurrency = concurrency or int(s.get("concurrency", 8))
    batch_size = batch_size or int(s.get("batch_size", 4))
    batch_size = max(1, min(batch_size, 16))
    if concurrency < 1:
        raise ValueError("翻译并发数须为正数")

    pdir = PROJECTS_DIR.resolve() / pid
    if (not pid or pid in (".", "..") or Path(pid).name != pid or pdir.resolve() != pdir
            or not (pdir / "state.db").is_file() or (pdir / "state.db").resolve() != pdir / "state.db"):
        raise PausedError("项目不存在")

    from ..config import get_api_key
    provider = str(s.get("provider", "google")).strip().lower()
    if provider == "google":
        if not str(s.get("google_api_key", "")).strip():
            raise NoKeyError("未配置 Google API key，请到设置中填写（默认翻译引擎）")
        client: DeepSeekClient | GoogleTranslateClient = GoogleTranslateClient()
    else:
        api_key = get_api_key()
        if provider != "lumina" and not api_key:
            raise NoKeyError("未配置 API key，请到设置中填写")
        client = DeepSeekClient(api_key=api_key)

    conn = None
    try:
        conn = db.connect(pdir / "state.db")
        meta = db.get_all_meta(conn)
        src_lang = meta.get("src_lang", "en")
        tgt_lang = meta.get("tgt_lang", "zh-CN")
        glossary = _load_glossary(conn, src_lang, tgt_lang)
        state = TaskState()

        def claim():
            # Only mark a batch after a worker is available. No unbounded pending queue.
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    "SELECT id, text FROM blocks WHERE (kind != 'img' AND status='pending') "
                    "OR (kind='img' AND status='ocr_done') ORDER BY file_id,seq,id LIMIT ?",
                    (batch_size,),
                ).fetchall()
                ids = [r["id"] for r in rows]
                if ids:
                    conn.execute(
                        "UPDATE blocks SET status='translating' WHERE id IN (%s)"
                        % ",".join("?" * len(ids)), ids)
                return ids, [r["text"] for r in rows]

        async def worker():
            while not cancel_event.is_set():
                ids, texts = claim()
                if not ids:
                    return
                try:
                    await asyncio.wait_for(
                        _process_batch(conn, client, ids, texts, src_lang, tgt_lang,
                                       glossary, state, cancel_event), timeout=900)
                except PausedError:
                    # The batch already chose its state. Never overwrite its completed rows.
                    state.pause_reason = state.pause_reason or "任务已暂停"
                    cancel_event.set()
                    return
                except asyncio.TimeoutError:
                    state.pause_reason = "单批超时，已暂停"
                    cancel_event.set()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    conn.rollback()
                    state.pause_reason = "批次处理异常，已暂停"
                    cancel_event.set()
                    raise
                finally:
                    # Also covers cancellation before _process_batch first ran.
                    _mark_pending(conn, ids)

        workers = [asyncio.create_task(worker()) for _ in range(concurrency)]

        async def watchdog():
            await cancel_event.wait()
            for job in workers:
                job.cancel()

        watch = asyncio.create_task(watchdog())
        try:
            results = await asyncio.gather(*workers, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                    raise result
            if any(isinstance(result, asyncio.CancelledError) for result in results):
                cancel_event.set()
        finally:
            for job in [watch, *workers]:
                if not job.done():
                    job.cancel()
            await asyncio.gather(watch, *workers, return_exceptions=True)

        stopped = "paused" if cancel_event.is_set() else "completed"
        return {
            "stopped": stopped,
            "reason": state.pause_reason or ("用户暂停" if cancel_event.is_set() else ""),
            "tokens_in": state.tokens_in,
            "tokens_out": state.tokens_out,
            "blocks_done": state.blocks_done,
            "blocks_failed": state.blocks_failed,
            "errors": [],
        }
    finally:
        try:
            await client.close()
        finally:
            if conn is not None:
                conn.close()


def _load_glossary(conn, src_lang: str, tgt_lang: str) -> list[tuple[str, str]]:
    direction = "both"
    if src_lang.startswith("en"):
        direction = "en2zh"
    elif src_lang.startswith("zh"):
        direction = "zh2en"
    rows = conn.execute(
        "SELECT term, trans FROM glossary WHERE direction=? OR direction='both' LIMIT 200",
        (direction,),
    ).fetchall()
    return [(r["term"], r["trans"]) for r in rows]


async def _process_batch(conn, client, ids, texts, src_lang, tgt_lang,
                         glossary, state: TaskState, cancel_event):
    """处理一批：翻译 → 对齐降级 → 回填。"""
    try:
        translations = await _translate_group(
            client, texts, src_lang, tgt_lang, glossary, state, cancel_event,
            depth=0,
        )
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        if not isinstance(translations, (list, tuple)) or len(translations) != len(ids):
            raise ValueError("批次译文数量不符")
    except PausedError:
        _mark_pending(conn, ids)
        cancel_event.set()
        raise
    except BalanceError:
        state.pause_reason = "API 余额不足（402），已暂停"
        _mark_pending(conn, ids)
        cancel_event.set()
        raise PausedError(state.pause_reason)
    except asyncio.CancelledError:
        _mark_pending(conn, ids)
        raise
    except Exception as e:  # noqa: BLE001
        state.consec_fail += 1
        state.blocks_failed += len(ids)
        _mark_failed(conn, ids, "批处理异常：" + type(e).__name__)
        if state.consec_fail >= CIRCUIT_BREAK:
            state.pause_reason = "连续失败过多，已熔断暂停"
            cancel_event.set()
            raise PausedError(state.pause_reason)
        return

    for bid, text, tr in zip(ids, texts, translations):
        if not isinstance(tr, str) or not tr.strip():
            state.blocks_failed += 1
            state.consec_fail += 1
            conn.execute(
                "UPDATE blocks SET status='failed', error=?, version=version+1, "
                "updated_at=datetime('now') WHERE id=?",
                ("翻译失败", bid),
            )
        else:
            state.blocks_done += 1
            state.consec_fail = 0
            conn.execute(
                "UPDATE blocks SET translation=?, status='done', error=NULL, version=version+1, "
                "updated_at=datetime('now') WHERE id=?",
                (tr, bid),
            )
            state.recent_translations.append(tr)
            if len(state.recent_translations) > CONTEXT_KEEP:
                state.recent_translations = state.recent_translations[-CONTEXT_KEEP:]
    # token 实时累计（增量写入 meta，任务结束后 UI 可查）
    delta_in = state.tokens_in - state.saved_in
    delta_out = state.tokens_out - state.saved_out
    if delta_in or delta_out:
        db.set_meta(conn, "tokens_in", int(db.get_meta(conn, "tokens_in", 0) or 0) + delta_in)
        db.set_meta(conn, "tokens_out", int(db.get_meta(conn, "tokens_out", 0) or 0) + delta_out)
    conn.commit()
    state.saved_in, state.saved_out = state.tokens_in, state.tokens_out

    if state.consec_fail >= CIRCUIT_BREAK:
        state.pause_reason = "连续失败过多，已熔断暂停"
        cancel_event.set()
        raise PausedError(state.pause_reason)


def _mark_pending(conn, ids):
    conn.execute(
        "UPDATE blocks SET status=CASE WHEN kind='img' THEN 'ocr_done' ELSE 'pending' END, "
        "error=NULL WHERE status='translating' AND id IN (%s)"
        % ",".join("?" * len(ids)),
        ids,
    )
    conn.commit()


def _mark_failed(conn, ids, err):
    conn.execute(
        "UPDATE blocks SET status='failed', error=? WHERE id IN (%s)"
        % ",".join("?" * len(ids)),
        [err] + list(ids),
    )
    conn.commit()


async def _translate_group(client, texts, src_lang, tgt_lang, glossary,
                           state: TaskState, cancel_event, depth: int) -> list[str | None]:
    """降级链：批请求 → 数量对齐失败则拆半递归 → 逐段单发。"""
    if cancel_event.is_set():
        raise asyncio.CancelledError()

    # 超长单段：直接单发
    if len(texts) == 1 or max(len(t) for t in texts) > MAX_SINGLE:
        out = []
        for t in texts:
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            out.append(await _single(client, t, src_lang, tgt_lang, glossary, state))
        return out

    messages = build_messages(src_lang, tgt_lang, texts, glossary, state.recent_translations)
    res = await client.translate_batch(messages, texts)
    state.tokens_in += res.usage.prompt_tokens
    state.tokens_out += res.usage.completion_tokens
    if res.translations is not None:
        if len(res.translations) != len(texts):
            raise ValueError("译文批次数量不符")
        return res.translations

    if res.error.startswith("BALANCE"):
        raise BalanceError(res.error)

    if res.error.startswith("ALIGN") and depth < MAX_ALIGN_DEPTH and len(texts) >= 2:
        # 拆半递归
        left, right = split_batch(texts)
        out: list[str | None] = []
        out += await _translate_group(client, left, src_lang, tgt_lang, glossary,
                                      state, cancel_event, depth + 1)
        out += await _translate_group(client, right, src_lang, tgt_lang, glossary,
                                      state, cancel_event, depth + 1)
        return out

    # 其他失败（FAIL/超深度 ALIGN）：逐段单发
    out = []
    for t in texts:
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        out.append(await _single(client, t, src_lang, tgt_lang, glossary, state))
    return out


async def _single(client, text, src_lang, tgt_lang, glossary, state) -> str | None:
    """单段翻译，重试 SINGLE_RETRY 次。"""
    for attempt in range(SINGLE_RETRY + 1):
        try:
            messages = build_messages(src_lang, tgt_lang, [text], glossary, state.recent_translations)
            res = await client.translate_batch(messages, [text], max_tokens=8192 if len(text) > MAX_SINGLE else None)
            state.tokens_in += res.usage.prompt_tokens
            state.tokens_out += res.usage.completion_tokens
            if res.translations is not None:
                if len(res.translations) != 1:
                    raise ValueError("单段译文数量不符")
                return res.translations[0]
            if res.error.startswith("BALANCE"):
                raise BalanceError(res.error)
            if attempt < SINGLE_RETRY:
                await asyncio.sleep(1.5 * (attempt + 1))
        except (BalanceError, PausedError):
            raise
        except Exception:  # noqa: BLE001
            if attempt < SINGLE_RETRY:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            return None
    return None


def split_batch(texts: list[str]) -> tuple[list[str], list[str]]:
    mid = (len(texts) + 1) // 2
    return texts[:mid], texts[mid:]
