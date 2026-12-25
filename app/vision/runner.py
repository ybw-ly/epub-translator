# -*- coding: utf-8 -*-
"""OCR 任务循环：识别图片块文字（qwen3-vl:8b 本地串行）。

img 块状态机：pending(待识别) → translating(识别中) → ocr_done(已识别,待翻译) / failed
识别完成后 text=原文，translate runner 会把它当普通待译块处理（status='ocr_done'）。
断点续识 = DB 状态本身；取消 = cancel_event 置位后在检查点退出。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from .. import db
from ..config import PROJECTS_DIR, get_settings
from .client import OllamaClient, OllamaDownError, jpeg_for_ocr
from .prompts import build_ocr_prompt

CONSEC_FAIL_STOP = 8   # 连续失败熔断阈值


def _ensure_image_bytes(pdir: Path, img_path: str, page_no: int) -> bytes:
    """确保图片存在并返回字节。PDF render 页（pages/pNNN.png）惰性渲染。"""
    from ..cleanup import image_path
    src = image_path(pdir, img_path)
    if src.is_file():
        return src.read_bytes()
    # 惰性渲染：PDF 页 → source/pages/pNNN.png
    if img_path.startswith("pages/"):
        book = pdir / "book.pdf"
        if book.exists():
            import fitz
            dpi = int(get_settings().get("ocr_dpi", 200))
            doc = fitz.open(str(book))
            try:
                pix = doc[page_no].get_pixmap(dpi=dpi)
                data = pix.tobytes("png")
                pix = None
                src.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with src.open("xb") as handle:
                        handle.write(data)
                except FileExistsError:
                    return image_path(pdir, img_path).read_bytes()
                return data
            finally:
                doc.close()
    # source/ 被缓存策略清过：嵌入图（images/*）按页重提一次再试
    try:
        from .. import cleanup
        data = cleanup.ensure_one_image(pdir.name, img_path, page_no)
        if data:
            return data
    except Exception:
        pass
    raise FileNotFoundError(f"图片不存在：{img_path}")


async def ocr_project(pid: str, cancel_event: asyncio.Event) -> dict:
    """识别全部待识别图片块。返回 {stopped, reason, ocr_done, ocr_failed}。"""
    from ..cleanup import project_dir
    pdir = project_dir(pid)
    if not (pdir / "state.db").is_file():
        raise FileNotFoundError("项目状态不存在")
    conn = db.connect(pdir / "state.db")
    client = None
    done_count = 0
    fail_count = 0
    consec_fail = 0
    reason = ""
    stopped = "completed"
    try:
        client = OllamaClient()
        while not cancel_event.is_set():
            row = conn.execute(
                "SELECT b.id, b.img_path, b.page_no FROM blocks b "
                "WHERE b.kind='img' AND b.status='pending' ORDER BY b.id LIMIT 1"
            ).fetchone()
            if not row:
                break
            conn.execute("UPDATE blocks SET status='translating', error=NULL WHERE id=?", (row["id"],))
            conn.commit()
            try:
                if cancel_event.is_set():
                    _back_to_pending(conn, row["id"])
                    break
                img_bytes = await asyncio.to_thread(_ensure_image_bytes, pdir, row["img_path"], row["page_no"])
                if cancel_event.is_set():
                    _back_to_pending(conn, row["id"])
                    break
                ocr_input = jpeg_for_ocr(img_bytes)
                text = await client.ocr(ocr_input, build_ocr_prompt())
                if cancel_event.is_set():
                    _back_to_pending(conn, row["id"])
                    break
                conn.execute(
                    "UPDATE blocks SET text=?, status='ocr_done', error=NULL, "
                    "version=version+1, updated_at=datetime('now') WHERE id=?",
                    (text, row["id"]),
                )
                conn.commit()
                done_count += 1
                consec_fail = 0
                db.set_meta(conn, "ocr_done", int(db.get_meta(conn, "ocr_done", 0) or 0) + 1)
                conn.commit()
            except asyncio.CancelledError:
                _back_to_pending(conn, row["id"])
                raise
            except OllamaDownError:
                _back_to_pending(conn, row["id"])
                reason = "识别服务不可达，已暂停"
                stopped = "paused"
                break
            except Exception as e:  # noqa: BLE001
                fail_count += 1
                consec_fail += 1
                conn.execute(
                    "UPDATE blocks SET status='failed', error=? WHERE id=?",
                    (str(e)[:300], row["id"]),
                )
                conn.commit()
                if consec_fail >= CONSEC_FAIL_STOP:
                    reason = f"连续 {CONSEC_FAIL_STOP} 张识别失败，已暂停（最后错误：{e}）"
                    stopped = "paused"
                    break
        if cancel_event.is_set() and not reason:
            reason = "用户暂停"
            stopped = "paused"
        return {"stopped": stopped, "reason": reason,
                "ocr_done": done_count, "ocr_failed": fail_count}
    finally:
        try:
            if client is not None:
                await client.close()
        finally:
            conn.close()


def _back_to_pending(conn, bid: int):
    conn.execute("UPDATE blocks SET status='pending', error=NULL WHERE id=? AND status='translating'", (bid,))
    conn.commit()
