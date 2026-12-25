# -*- coding: utf-8 -*-
"""项目服务层：创建（导入器分发）/查询/删除。每个项目一个目录 + 一个 state.db。"""
from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path

from . import db
from .config import PROJECTS_DIR
from .epub.parse import EpubError, parse_ncx


def safe_name(name: str, max_len: int = 80) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().strip(".")
    return (name or "book")[:max_len]


def project_dir(pid: str) -> Path:
    return PROJECTS_DIR / pid


def project_exists(pid: str) -> bool:
    return (PROJECTS_DIR / pid / "state.db").exists()


def new_project_id() -> str:
    import uuid
    return uuid.uuid4().hex[:8]


def list_projects() -> list[dict]:
    """扫描 projects/ 目录，返回项目摘要列表（按创建时间倒序）。"""
    out = []
    if not PROJECTS_DIR.exists():
        return out
    for d in sorted(PROJECTS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        state = d / "state.db"
        if not state.exists():
            continue
        try:
            conn = db.connect(state, db.READONLY)
            meta = db.get_all_meta(conn)
            n_blocks = conn.execute("SELECT COUNT(*) c FROM blocks").fetchone()["c"]
            n_done = conn.execute(
                "SELECT COUNT(*) c FROM blocks WHERE status IN ('done','confirmed')"
            ).fetchone()["c"]
            n_failed = conn.execute("SELECT COUNT(*) c FROM blocks WHERE status='failed'").fetchone()["c"]
            n_img = conn.execute("SELECT COUNT(*) c FROM blocks WHERE kind='img'").fetchone()["c"]
            n_img_ocr = conn.execute(
                "SELECT COUNT(*) c FROM blocks WHERE kind='img' AND status IN ('ocr_done','done','confirmed')"
            ).fetchone()["c"]
            conn.close()
            cover = d / "cover.jpg"
            out.append({
                "id": d.name,
                "title": meta.get("title", ""),
                "fmt": meta.get("fmt", "epub"),
                "src_lang": meta.get("src_lang", ""),
                "tgt_lang": meta.get("tgt_lang", ""),
                "src_name": meta.get("src_name", ""),
                "version": meta.get("version", ""),
                "created": meta.get("created", ""),
                "book_size": int(meta.get("book_size", 0)),
                "n_blocks": n_blocks,
                "n_done": n_done,
                "n_failed": n_failed,
                "n_img": n_img,
                "n_img_ocr": n_img_ocr,
                "has_cover": cover.exists(),
            })
        except Exception:
            continue
    return out


def create_project(src_epub: str | Path) -> dict:
    """导入电子书建项目（按格式分发到 importers）。"""
    from .importers import import_project
    return import_project(src_epub)


def get_project(pid: str) -> dict:
    """项目详情：meta + 文件树（spine/页序，含每文件进度）+ 统计。"""
    if not project_exists(pid):
        raise EpubError(f"项目不存在：{pid}")
    pdir = project_dir(pid)
    conn = db.connect(pdir / "state.db", db.READONLY)
    meta = db.get_all_meta(conn)
    files = []
    for r in conn.execute(
        "SELECT id,path,kind,size,block_count,done_count,status,error FROM files "
        "WHERE kind='xhtml' ORDER BY id"
    ):
        files.append({
            "id": r["id"], "path": r["path"], "kind": r["kind"], "size": r["size"],
            "block_count": r["block_count"], "done_count": r["done_count"],
            "status": r["status"], "error": r["error"],
        })
    n_blocks = conn.execute("SELECT COUNT(*) c FROM blocks").fetchone()["c"]
    n_done = conn.execute("SELECT COUNT(*) c FROM blocks WHERE status IN ('done','confirmed')").fetchone()["c"]
    n_failed = conn.execute("SELECT COUNT(*) c FROM blocks WHERE status='failed'").fetchone()["c"]
    n_img = conn.execute("SELECT COUNT(*) c FROM blocks WHERE kind='img'").fetchone()["c"]
    n_img_ocr = conn.execute(
        "SELECT COUNT(*) c FROM blocks WHERE kind='img' AND status IN ('ocr_done','done','confirmed')"
    ).fetchone()["c"]
    n_pending = n_blocks - n_done - n_failed
    conn.close()
    return {
        "id": pid,
        "meta": meta,
        "files": files,
        "stats": {"n_blocks": n_blocks, "n_done": n_done, "n_failed": n_failed, "n_pending": n_pending},
        "img_stats": {"n_img": n_img, "n_img_ocr": n_img_ocr},
        "dirs": {
            "book": str(pdir / "book.epub" if (pdir / "book.epub").exists() else pdir / f"book.{meta.get('fmt','epub')}"),
            "source": str(pdir / "source"),
            "output": str(pdir / "output"),
        },
    }


def delete_project(pid: str) -> None:
    if not project_exists(pid):
        return
    shutil.rmtree(project_dir(pid), ignore_errors=True)


def get_ncx_titles(pid: str) -> list[dict]:
    """NCX 标题清单（epub/azw3 项目）。PDF 项目返回空。"""
    pdir = project_dir(pid)
    if not project_exists(pid):
        return []
    conn = db.connect(pdir / "state.db", db.READONLY)
    ncx = db.get_meta(conn, "ncx_path", "")
    fmt = db.get_meta(conn, "fmt", "epub")
    conn.close()
    if not ncx or fmt == "pdf":
        return []
    book = pdir / "book.epub"
    if not book.exists():
        return []
    try:
        with zipfile.ZipFile(book) as zf:
            titles = parse_ncx(ncx, zf)
        return [{"order": o, "title": t} for o, t in titles]
    except Exception:
        return []


def _now() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
