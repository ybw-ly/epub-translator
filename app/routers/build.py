# -*- coding: utf-8 -*-
"""合成与下载路由。"""
from __future__ import annotations

import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .. import db, projects as svc
from ..epub.build import build_epub
from ..schemas import BuildReq

router = APIRouter(prefix="/api/projects/{pid}", tags=["build"])

# Windows 文件名非法字符。书名里很常见（尤其含副标题的 "Ciaphas Cain: Choose Your
# Enemies"），不替换会导致 open() 抛 OSError [Errno 22] 或 [Errno 123]，合成整个失败。
_ILLEGAL = '\\/:*?"<>|'


def _safe_name(name: str) -> str:
    """把书名转成合法文件名：替换非法字符、去掉尾部空格与点。"""
    out = "".join("_" if c in _ILLEGAL else c for c in (name or "book"))
    out = "".join(c for c in out if ord(c) >= 32)  # 去掉控制字符
    out = out.rstrip(" .")
    return out or "book"


@router.post("/build")
def build_project(pid: str, body: BuildReq = None):
    pdir = svc.project_dir(pid)
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    from ..tasks import manager
    if manager.is_running(pid):
        raise HTTPException(409, "翻译/识别任务运行中，请先暂停再合成")

    # source/ 可能已被缓存策略清掉（合成过一次就会清）：按需重建，
    # 源书副本也没了就明确告知，而不是让它 500。
    from .. import cleanup
    if not cleanup.ensure_source(pid):
        which = "book.pdf" if (pdir / "book.pdf").exists() else "源文件"
        raise HTTPException(
            409,
            f"该项目的源文件已按缓存策略清理（只剩成品与译文），无法重新合成。"
            f"要重做请重新导入原书（{which} 不在项目目录里）。")

    conn = db.connect(pdir / "state.db", db.READONLY)
    meta = db.get_all_meta(conn)
    fmt = meta.get("fmt", "epub")
    rows = conn.execute(
        "SELECT f.id AS file_id, f.path AS file_path, b.path bp, b.kind, b.text, b.translation, "
        "b.img_path, b.pos_y "
        "FROM blocks b JOIN files f ON f.id=b.file_id "
        "WHERE b.translation IS NOT NULL AND b.translation != '' "
        "AND b.status IN ('done','confirmed') ORDER BY b.file_id, b.seq"
    ).fetchall()
    conn.close()

    suffix = meta.get("tgt_lang", "zh-CN") == "en" and "（EN）" or "（译文）"
    out_dir = pdir / "output"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"{_safe_name(meta.get('title', 'book'))}{suffix}.epub"

    if fmt == "pdf":
        cleanup.ensure_embedded_images(pid)      # 缺 pages/images 素材时按需补
        from ..builders.epub_from_dir import build_epub_from_dir
        blocks_by_file: dict[int, list[dict]] = {}
        for r in rows:
            blocks_by_file.setdefault(r["file_id"], []).append({
                "path": r["bp"], "kind": r["kind"], "text": r["text"],
                "translation": r["translation"], "img_path": r["img_path"] or "",
                "pos_y": r["pos_y"] or 0,
            })
        res = build_epub_from_dir(
            pdir, blocks_by_file,
            target_lang=body.target_lang if body and body.target_lang else meta.get("tgt_lang", ""),
            current_lang=meta.get("src_lang", ""),
            output_path=out,
            title=meta.get("title", ""),
        )
    else:
        from ..epub.build import build_epub
        blocks_by_file: dict[str, list[dict]] = {}
        for r in rows:
            blocks_by_file.setdefault(r["file_path"], []).append({
                "path": r["bp"], "kind": r["kind"], "text": r["text"],
                "translation": r["translation"], "img_path": r["img_path"] or "",
            })
        res = build_epub(
            pdir / "book.epub", blocks_by_file,
            target_lang=body.target_lang if body and body.target_lang else meta.get("tgt_lang", ""),
            current_lang=meta.get("src_lang", ""),
            output_path=out, ncx_path=meta.get("ncx_path", ""),
        )
    if not res.ok:
        raise HTTPException(500, f"合成未通过：{res.summary}")
    data = res.as_dict()
    # 合成成功 = 这本已经"出成品"，中间的 source/（和源书副本）就可以清了
    from ..config import get_settings
    if get_settings().get("cleanup_after_build", True):
        try:
            data["cleanup"] = cleanup.clean_project(
                pid, drop_book=bool(get_settings().get("cleanup_drop_book", True)))
        except Exception as e:  # noqa: BLE001 - 清理失败不该影响合成结果
            data["cleanup"] = {"error": f"{type(e).__name__}: {e}"}
    return data


@router.get("/download")
def download(pid: str):
    f = _latest_output(pid)
    return FileResponse(f, filename=f.name, media_type="application/epub+zip")


def _latest_output(pid: str):
    out_dir = svc.project_dir(pid) / "output"
    if not out_dir.exists():
        raise HTTPException(404, "还没有合成产物，请先合成")
    files = sorted(out_dir.glob("*.epub"))
    if not files:
        raise HTTPException(404, "还没有合成产物，请先合成")
    return files[-1]


@router.get("/output")
def output_info(pid: str):
    """成品信息：路径/文件名/大小/修改时间（无成品返回 null）。"""
    out_dir = svc.project_dir(pid) / "output"
    if not out_dir.exists():
        return {"output": None}
    files = sorted(out_dir.glob("*.epub"), key=lambda p: p.stat().st_mtime)
    if not files:
        return {"output": None}
    f = files[-1]
    from datetime import datetime
    return {"output": {
        "path": str(f),
        "name": f.name,
        "size": f.stat().st_size,
        "mtime": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
    }}


@router.post("/output/open")
def open_output(pid: str):
    """用系统默认阅读器打开成品（本地操作）。"""
    f = _latest_output(pid)
    import os
    os.startfile(str(f))  # noqa: S606 - 本地软件，用户主动触发
    return {"ok": True, "msg": f"已打开：{f.name}"}


@router.post("/output/reveal")
def reveal_output(pid: str):
    """在资源管理器中定位成品文件。"""
    f = _latest_output(pid)
    import subprocess
    subprocess.Popen(["explorer", "/select,", str(f)])  # noqa: S603 - 本地软件
    return {"ok": True, "msg": f"已在资源管理器中定位：{f.name}"}
