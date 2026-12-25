# -*- coding: utf-8 -*-
"""AI 目录生成：给没有原始目录的书抓取标题生成导航目录（与翻译完全独立）。

管线：候选收集（短文本启发式）→ 本地 AI 批量判定（Ollama qwen3-vl 纯文本）
→ 层级树（最近祖先栈）→ nav 表入库。
结果只用于导航显示，不改变 blocks 状态、不参与翻译队列与合成。
"""
from __future__ import annotations

import asyncio
import json
import re

from . import db
from .config import PROJECTS_DIR

MAX_CAND_PER_FILE = 30   # 每文件候选上限
MAX_CAND_TOTAL = 800     # 全项目候选上限
BATCH = 40               # 每批交给 AI 判定的候选数

# 标题模式（中英）：命中即强候选
_PATTERN = re.compile(
    r"^(chapter|chapters?|part|parts?|book|books?|volume|prologue|epilogue|interlude|"
    r"appendix|introduction|preface|contents?|"
    r"第[一二三四五六七八九十百千万零0-9]+[章卷部节回集]|"
    r"序章|序言|序|尾声|终章|后记|目录|引子|楔子|番外|"
    r"[\d一二三四五六七八九十]+\s*[.、．]?\s*\S)",
    re.IGNORECASE,
)
_ENDP = re.compile(r"[.。，,;；:：!?！?…~～\-–—]$")
_DIALOG = re.compile(r"[“”『』「」\"']")
_CN_PUNCT = re.compile(r"[，。；！？、…：]")   # 中文句读 → 正文句特征
_NUM_ONLY = re.compile(r"^[\s\d\-–—.]+$")
_ISBN = re.compile(r"^\s*isbn[\s:]*\d", re.IGNORECASE)
_URL = re.compile(r"https?://|www\.")
# 词汇表条目（"word n. 释义"/"zero　n．零"）排除
_LEX = re.compile(r"(?:^|[\s　])(?:n|adj|adv|v|vt|vi|prep|pron|conj|interj|abbr)\.?[．.。]", re.IGNORECASE)


def _halfwidth(s: str) -> str:
    """全角字母/数字 → 半角（词汇表常用全角 n．、全角大写标题等）。"""
    return "".join(chr(ord(c) - 0xFEE0) if 0xFF01 <= ord(c) <= 0xFF5E else c for c in s)


def _candidate_ok(text: str) -> bool:
    """短文本启发式：正文短句/对话/页码/词汇表排除；模式/大写/中文短句进候选。"""
    t = text.strip()
    if not t or len(t) > 40:
        return False
    th = _halfwidth(t)
    if _ENDP.search(t) or _NUM_ONLY.match(th) or _ISBN.search(t) or _URL.search(t) or _LEX.search(th):
        return False
    if len(t) == 1:
        return False
    if _PATTERN.match(th):
        return True
    if _DIALOG.search(t):
        return False
    upper = sum(1 for c in th if c.isupper())
    letters = sum(1 for c in th if c.isalpha())
    if letters >= 4 and upper / letters >= 0.5:
        return True                       # 英文标题（全大写/大写居多）
    if re.search(r"[一-鿿]", t) and len(t) <= 18 and not _CN_PUNCT.search(t):
        return True                       # 中文短句无句读（交由 AI 判定）
    return False


def collect_candidates(conn) -> list[dict]:
    """从 blocks 收集候选标题（elem 块，短文本启发式，限量）。"""
    rows = conn.execute(
        "SELECT b.id, b.file_id, b.text, b.seq, b.page_no FROM blocks b "
        "WHERE b.kind='elem' AND LENGTH(b.text) BETWEEN 1 AND 40 "
        "ORDER BY b.file_id, b.seq"
    ).fetchall()
    cands: list[dict] = []
    per_file: dict[int, int] = {}
    for r in rows:
        if not _candidate_ok(r["text"]):
            continue
        fid = r["file_id"]
        if per_file.get(fid, 0) >= MAX_CAND_PER_FILE:
            continue
        per_file[fid] = per_file.get(fid, 0) + 1
        cands.append({
            "id": r["id"], "file_id": fid, "text": r["text"].strip()[:60],
            "seq": r["seq"], "page_no": r["page_no"],
        })
        if len(cands) >= MAX_CAND_TOTAL:
            break
    return cands


JUDGE_PROMPT = """你是书籍目录整理助手。下面是电子书正文中提取的候选短句（可能混有正文片段、对话、页眉、词汇表）。
请判断哪些是章节/小节标题，并给出层级：
- level 1：部/卷/辑（PART/BOOK/第X卷）
- level 2：章（CHAPTER/第X章）
- level 3：节/小节/话（其他小标题）
判定规则：
1. 完整句子（含谓语、以句号结尾）、对话、正文片段、页眉、版权信息 = 不是标题
2. 词汇表/术语解释条目（如 "zero n. 零"、"word　n. 释义"、"某词 意味 某某"）不是标题
3. CHAPTER/Chapter/第X章/Part/序/尾声/楔子 等模式一定是标题
4. 短标题（2-20 字符）、编号开头（"1. xxx"）、全大写/大写居多的独立行 很可能是标题
5. 宁多勿漏：候选看起来像标题就判定为标题（宁可多列，用户会筛选）
6. 同类的标题给相同层级
只输出 JSON，不要任何其他文字：
{"headings":[{"i":候选编号,"level":层级,"title":"整理后的标题文本"}]}

候选列表：
"""


def _parse_json(text: str) -> dict | None:
    """解析 AI 输出（容忍 markdown 围栏与前后杂文）。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.IGNORECASE).strip()
    m = re.search(r"\{.*\}", t, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


async def ai_judge(client, batch: list[dict], start_idx: int) -> list[dict]:
    """一批候选交本地 AI 判定。返回 [{i, level, title}]（i 为全局候选下标）。"""
    items = [{"i": start_idx + k, "text": c["text"]} for k, c in enumerate(batch)]
    prompt = JUDGE_PROMPT + json.dumps(items, ensure_ascii=False)
    text = await client.chat_text([{"role": "user", "content": prompt}], max_tokens=3000)
    data = _parse_json(text)
    if not data or not isinstance(data.get("headings"), list):
        raise RuntimeError("AI 输出格式错误")
    out = []
    for h in data["headings"]:
        # AI 可能输出字符串/浮点数编号（"i": "44" 或 44.0）→ 容错转 int
        try:
            i = int(float(h.get("i")))
        except (TypeError, ValueError):
            continue
        if not (start_idx <= i < start_idx + len(batch)):
            continue
        try:
            level = int(h.get("level", 2))
        except (TypeError, ValueError):
            level = 2
        if level not in (1, 2, 3):
            level = 2
        title = str(h.get("title", "")).strip()[:60]
        if title:
            out.append({"i": i, "level": level, "title": title})
    return out


SCAN_TOC_PROMPT = """你是书籍目录识别器。这是扫描版书籍的一页图片。
1) 判断这一页是否包含书的目录（章节列表）。如果包含，提取每个条目的标题与印刷页码（条目右侧的数字）。
2) 无论是否目录页，都要识别该页页脚的印刷页码（若有；无则 -1）。
只输出 JSON：
{"is_toc": true, "page_number": 本页印刷页码, "entries": [{"title": "标题", "page": 印刷页码}, ...]}
不是目录页时：{"is_toc": false, "page_number": 本页印刷页码}
"""


def _guess_level(title: str) -> int:
    """目录条目层级推断：编号段数（1→2，1.1→3），PART/部→1，无编号→2。"""
    t = title.strip()
    if re.match(r"^(part|book|第[一二三四五六七八九十百千万0-9]+[卷部])", t, re.IGNORECASE):
        return 1
    m = re.match(r"^(\d+(?:\.\d+)*)", t)
    if m:
        return 3 if m.group(1).count(".") >= 1 else 2
    return 2


async def generate_nav_scan(pid: str, cancel_event: asyncio.Event) -> dict:
    """扫描版 PDF 目录生成：视觉 OCR 书内印刷目录页 → 条目+页码 → 偏移校正 → nav 表。

    仅当项目无文本块（候选=0）且为 PDF 时由 generate_nav 分发调用。
    """
    from .vision.client import OllamaClient, OllamaDownError, jpeg_for_ocr

    pdir = PROJECTS_DIR / pid
    book = pdir / "book.pdf"
    if not book.exists():
        return {"stopped": "paused", "reason": "无 book.pdf", "n_headings": 0,
                "method": "scan"}
    conn = db.connect(pdir / "state.db")
    db.migrate_db(conn)
    conn.commit()
    client = OllamaClient()
    stats = {"method": "scan", "n_headings": 0, "toc_pages": 0, "batch_failed": 0}
    stopped = "completed"
    reason = ""
    try:
        import fitz
        doc = fitz.open(str(book))
        try:
            pages = doc.page_count
            toc_pages = []
            offset: int | None = None
            scanned = 0
            total_pages = min(20, pages)
            db.set_meta(conn, "nav_progress", f"视觉OCR 0/{total_pages}")
            conn.commit()

            async def _ocr_page(pno: int) -> dict | None:
                """渲染 + OCR 一页，返回解析 JSON（None = 失败/暂停）。"""
                nonlocal scanned, stopped, reason
                if cancel_event.is_set():
                    stopped = "paused"
                    reason = "用户暂停"
                    return None
                pix = doc[pno].get_pixmap(dpi=150)
                img = jpeg_for_ocr(pix.tobytes("png"))
                try:
                    text = await client.ocr(img, SCAN_TOC_PROMPT, max_tokens=2000)
                except OllamaDownError as e:
                    stopped = "paused"
                    reason = f"Ollama 不可达：{e}"
                    return None
                data = _parse_json(text)
                scanned += 1
                if scanned % 2 == 0 or scanned == total_pages:
                    db.set_meta(conn, "nav_progress", f"视觉OCR {scanned}/{total_pages}")
                    conn.commit()
                return data

            # 阶段 1：找印刷目录页（找到即停，通常 1-3 页）
            for pno in range(total_pages):
                data = await _ocr_page(pno)
                if data is None:
                    break
                pg_no = -1
                try:
                    pg_no = int(data.get("page_number") or -1)
                except (TypeError, ValueError):
                    pg_no = -1
                if data.get("is_toc") and isinstance(data.get("entries"), list) \
                        and data["entries"]:
                    toc_pages.append({"pdf_idx": pno, "page_number": pg_no,
                                      "entries": data["entries"]})
                    if pg_no > 0:
                        offset = pno - pg_no
                    break
            stats["toc_pages"] = len(toc_pages)
            if not toc_pages:
                return {"stopped": stopped, "reason": "前 20 页未找到印刷目录页",
                        "scanned": scanned, **stats}

            # 阶段 2：目录页无页脚页码 → 补扫其后至多 4 页正文取页码锚点
            if offset is None:
                for pno in range(toc_pages[0]["pdf_idx"] + 1,
                                 min(toc_pages[0]["pdf_idx"] + 5, pages)):
                    data = await _ocr_page(pno)
                    if data is None:
                        break
                    try:
                        pg_no = int(data.get("page_number") or -1)
                    except (TypeError, ValueError):
                        pg_no = -1
                    if pg_no > 0 and 0 <= pno - pg_no <= 60:
                        offset = pno - pg_no
                        break
            entries = []
            seen = set()
            for tp in toc_pages:
                for e in tp["entries"]:
                    title = str(e.get("title") or "").strip()[:60]
                    try:
                        pg = int(e.get("page") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not title or pg <= 0:
                        continue
                    if offset is not None:
                        pdf_page = pg + offset
                    else:
                        pdf_page = None   # 无偏移信息 → 用目录页自身索引近似
                    if pdf_page is not None and not (0 <= pdf_page - 1 < pages):
                        continue
                    key = (title, pdf_page)
                    if key in seen:
                        continue
                    seen.add(key)
                    entries.append({
                        "level": _guess_level(title), "title": title,
                        "page_no": (pdf_page - 1) if pdf_page is not None else tp["pdf_idx"],
                    })

            if not entries:
                return {"stopped": stopped, "reason": "目录页解析无有效条目", **stats}
            # 树入库（source='scan'）
            conn.execute("DELETE FROM nav WHERE source='scan'")
            conn.commit()
            stack: list[dict] = []
            for e in entries:
                level = e["level"]
                while stack and stack[-1]["level"] >= level:
                    stack.pop()
                cur = conn.execute(
                    "INSERT INTO nav(parent_id,level,title,block_id,file_id,page_no,seq,source) "
                    "VALUES(?,?,?,?,?,?,?, 'scan')",
                    (stack[-1]["id"] if stack else 0, level, e["title"], 0, 0,
                     e["page_no"], 0),
                )
                e["id"] = cur.lastrowid
                stack.append(e)
            stats["n_headings"] = len(entries)
            db.set_meta(conn, "nav_progress", "")
            db.set_meta(conn, "nav_generated", str(len(entries)))
            conn.commit()
            return {"stopped": stopped, "reason": reason, **stats}
        finally:
            doc.close()
    finally:
        await client.close()
        conn.close()


async def generate_nav(pid: str, cancel_event: asyncio.Event) -> dict:
    """AI 目录生成任务主体。结束返回 {stopped, reason, stats}。

    provider：设置 nav_provider = ollama（本地 qwen3-vl）| deepseek（API，默认）。
    """
    from .config import get_api_key, get_settings
    from .vision.client import OllamaClient, OllamaDownError

    pdir = PROJECTS_DIR / pid
    if not pdir.exists():
        return {"stopped": "paused", "reason": "项目不存在", "n_headings": 0}
    s = get_settings()
    provider = (s.get("nav_provider") or "deepseek").lower()
    batch_size = int(s.get("nav_batch") or BATCH)
    batch_size = max(10, min(batch_size, 200))

    conn = db.connect(pdir / "state.db")
    db.migrate_db(conn)
    conn.commit()
    if provider == "ollama":
        client = OllamaClient()
    else:
        from .translate.client import DeepSeekClient
        api_key = get_api_key()
        if not api_key:
            conn.close()
            return {"stopped": "paused", "reason": "未配置 DeepSeek API key（设置→API）",
                    "n_headings": 0}
        client = DeepSeekClient(api_key=api_key)

    stats = {"n_candidates": 0, "n_headings": 0, "batches": 0, "batch_failed": 0,
             "provider": provider}
    stopped = "completed"
    reason = ""
    try:
        cands = collect_candidates(conn)
        stats["n_candidates"] = len(cands)
        if not cands:
            # 扫描版 PDF（无文本层）→ 视觉目录页管线（本地 qwen3-vl OCR 印刷目录）
            meta = db.get_all_meta(conn)
            if meta.get("fmt") == "pdf" and (pdir / "book.pdf").exists():
                conn.close()
                await client.close()
                return await generate_nav_scan(pid, cancel_event)
            return {"stopped": stopped, "reason": "未找到候选标题", **stats}
        # 进度 meta（供 UI 轮询）
        db.set_meta(conn, "nav_progress", f"0/{len(cands)}")
        conn.commit()

        def _fatal(e: Exception) -> bool:
            """网络/余额类错误 → 暂停任务；其余（格式）重试。"""
            if isinstance(e, OllamaDownError):
                return True
            msg = str(e)
            return ("余额" in msg or "402" in msg or "401" in msg
                    or "网络错误" in msg or "不可达" in msg)

        headings: list[dict] = []
        for start in range(0, len(cands), batch_size):
            if cancel_event.is_set():
                stopped = "paused"
                reason = "用户暂停"
                break
            batch = cands[start:start + batch_size]
            try:
                res = await ai_judge(client, batch, start)
                headings.extend(res)
                stats["batches"] += 1
            except Exception as e:  # noqa: BLE001
                if _fatal(e):
                    stopped = "paused"
                    reason = f"{provider} 不可用：{e}"
                    break
                # 输出格式不稳定（AI 偶发非 JSON）→ 重试一次再放弃
                try:
                    res = await ai_judge(client, batch, start)
                    headings.extend(res)
                    stats["batches"] += 1
                except Exception:  # noqa: BLE001
                    stats["batch_failed"] += 1
            db.set_meta(conn, "nav_progress", f"{min(start + BATCH, len(cands))}/{len(cands)}")
            conn.commit()

        if cancel_event.is_set() and not reason:
            stopped = "paused"
            reason = "用户暂停"

        if headings and not cancel_event.is_set():
            # 生成前清空旧 AI 目录 → 候选下标 → 文档序树 → 入库
            conn.execute("DELETE FROM nav WHERE source='ai'")
            conn.commit()
            entries = []
            stack: list[dict] = []
            for i in sorted(headings, key=lambda h: h["i"]):
                cand = cands[i["i"]]
                level = i["level"]
                while stack and stack[-1]["level"] >= level:
                    stack.pop()
                cur = conn.execute(
                    "INSERT INTO nav(parent_id,level,title,block_id,file_id,page_no,seq,source) "
                    "VALUES(?,?,?,?,?,?,?, 'ai')",
                    (stack[-1]["id"] if stack else 0, level, i["title"],
                     cand["id"], cand["file_id"], cand["page_no"], 0),
                )
                i["id"] = cur.lastrowid
                stack.append(i)
                entries.append(i)
            stats["n_headings"] = len(entries)
        db.set_meta(conn, "nav_progress", "")
        db.set_meta(conn, "nav_generated", str(stats["n_headings"]))
        conn.commit()
        return {"stopped": stopped, "reason": reason, **stats}
    finally:
        await client.close()
        conn.close()
