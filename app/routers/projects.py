# -*- coding: utf-8 -*-
"""项目路由：列表/导入/详情/删除/统计/书库扫描。"""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile

from .. import db, projects as svc
from ..config import get_settings
from ..epub.parse import EpubError
from ..schemas import ProjectCreate

router = APIRouter(prefix="/api/projects", tags=["projects"])


def _ok(data=None, **kw):
    out = dict(kw)
    if data is not None:
        out.update(data)
    return out


@router.get("")
def list_projects():
    return _ok(projects=svc.list_projects())


def _do_import(src_path: str) -> dict:
    """执行导入并返回项目信息（失败抛 HTTPException）。"""
    try:
        info = svc.create_project(src_path)
    except EpubError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"导入失败：{e}")
    return info


def _set_tgt_lang(info: dict, tgt_lang: str) -> dict:
    pdir = svc.project_dir(info["id"])
    conn = db.connect(pdir / "state.db")
    db.set_meta(conn, "tgt_lang", tgt_lang)
    conn.commit()
    conn.close()
    return svc.get_project(info["id"])


@router.post("")
async def create_project(body: ProjectCreate = None):
    """导入建项目（书库路径）：JSON body {src_path, tgt_lang}。"""
    if body is None or not body.src_path:
        raise HTTPException(400, "需要 src_path")
    info = _do_import(body.src_path)
    if body.tgt_lang:
        info = _set_tgt_lang(info, body.tgt_lang)
    return _ok(info)


@router.post("/upload")
async def upload_project(file: UploadFile = None):
    """导入建项目（本地上传）：multipart file。"""
    if file is None:
        raise HTTPException(400, "缺少上传文件")
    # 上传文件 → 先落盘到 projects/_uploads/
    up_dir = svc.PROJECTS_DIR / "_uploads"
    up_dir.mkdir(exist_ok=True)
    dst = up_dir / file.filename
    with open(dst, "wb") as f:
        while chunk := await file.read(1 << 20):
            f.write(chunk)
    src_path = str(dst)
    try:
        info = _do_import(src_path)
    finally:
        try:
            Path(src_path).unlink()
        except OSError:
            pass
    return _ok(info)


@router.get("/{pid}")
def get_project(pid: str):
    try:
        return _ok(svc.get_project(pid))
    except EpubError as e:
        raise HTTPException(404, str(e))


@router.get("/{pid}/stats")
def get_stats(pid: str):
    try:
        info = svc.get_project(pid)
    except EpubError as e:
        raise HTTPException(404, str(e))
    pdir = svc.project_dir(pid)
    conn = db.connect(pdir / "state.db", db.READONLY)
    tokens_in = int(db.get_meta(conn, "tokens_in", 0) or 0)
    tokens_out = int(db.get_meta(conn, "tokens_out", 0) or 0)
    conn.close()
    from ..tasks import manager
    running = manager.is_running(pid)
    task = manager.get(pid)
    running_info = None
    if task:
        running_info = {
            "kind": task.kind,
            "started_at": task.started_at,
            "last_result": task.last_result,
        }
    return _ok(
        stats=info["stats"],
        img_stats=info["img_stats"],
        tokens={"in": tokens_in, "out": tokens_out},
        running=running,
        task=running_info,
    )


@router.get("/{pid}/ncx")
def get_ncx(pid: str):
    return _ok(titles=svc.get_ncx_titles(pid))


@router.get("/{pid}/toc")
def get_toc(pid: str):
    """读取原文件中的目录导航结构（独立功能，不影响翻译流程）。

    - epub/azw3：解析 book.epub 的 NCX（优先）/ nav.xhtml toc 导航
    - PDF：PyMuPDF 书签 outline（get_toc）
    条目带 file_id（href 解析到 files 表）/ page_no，前端点击定位。
    """
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    pdir = svc.project_dir(pid)
    conn = db.connect(pdir / "state.db", db.READONLY)
    meta = db.get_all_meta(conn)
    fmt = meta.get("fmt", "epub")
    rows = conn.execute("SELECT id, path FROM files").fetchall()
    conn.close()
    # path → file_id（归一化：去前导 /、小写，忽略锚点）
    def norm(p: str) -> str:
        return (p or "").strip().lstrip("/").split("#")[0].lower()
    path_to_fid = {}
    for r in rows:
        path_to_fid.setdefault(norm(r["path"]), r["id"])

    tree = []
    try:
        if fmt == "pdf":
            book = pdir / "book.pdf"
            if book.exists():
                import fitz
                doc = fitz.open(str(book))
                try:
                    raw = doc.get_toc()  # [[level, title, page, ...]] page 1-based
                finally:
                    doc.close()
                # PDF 每页一个 xhtml 文件（页序 = id 序）
                page_files = [r for r in rows if r["path"].startswith("pages/")]
                for level, title, page in raw:
                    fid = 0
                    if 1 <= page <= len(page_files):
                        fid = page_files[page - 1]["id"]
                    tree.append({"id": len(tree) + 1, "parent_id": 0, "level": level,
                                 "title": title, "file_id": fid, "page_no": page - 1})
                tree = _tree_parents(tree)
        else:
            book = pdir / "book.epub"
            if book.exists():
                import posixpath
                import zipfile as _zip
                with _zip.ZipFile(book) as zf:
                    names = zf.namelist()
                    ncx_path = meta.get("ncx_path") or ""
                    if not (ncx_path and ncx_path in names):
                        cand = [n for n in names if n.lower().endswith(".ncx")]
                        ncx_path = cand[0] if cand else ""
                    raw = []
                    if ncx_path:
                        from ..epub.parse import parse_ncx_tree
                        raw = parse_ncx_tree(ncx_path, zf)
                        base = posixpath.dirname(ncx_path)
                        for nid, title, level, parent, href in raw:
                            fid = 0
                            if href:
                                rel = posixpath.normpath(posixpath.join(base, href.split("#")[0]))
                                fid = path_to_fid.get(norm(rel), 0)
                            tree.append({"id": len(tree) + 1,
                                         "parent_id": parent + 1 if parent else 0,
                                         "level": level, "title": title,
                                         "file_id": fid, "page_no": 0})
                    else:
                        nav_cand = [n for n in names if n.lower().endswith("nav.xhtml")]
                        if nav_cand:
                            from ..epub.parse import parse_nav_tree
                            raw = parse_nav_tree(zf.read(nav_cand[0]))
                            base = posixpath.dirname(nav_cand[0])
                            for href, title, level, parent in raw:
                                fid = 0
                                if href:
                                    rel = posixpath.normpath(posixpath.join(base, href.split("#")[0]))
                                    fid = path_to_fid.get(norm(rel), 0)
                                tree.append({"id": len(tree) + 1,
                                             "parent_id": parent + 1 if parent else 0,
                                             "level": level, "title": title,
                                             "file_id": fid, "page_no": 0})
    except Exception:  # noqa: BLE001 目录解析失败不阻断工作台
        tree = []
    return _ok(toc=tree)


def _tree_parents(items: list[dict]) -> list[dict]:
    """把扁平 level 序列转 parent 索引关系（PDF outline 用，最近祖先栈）。"""
    out = []
    stack = []
    for item in items:
        level = item["level"]
        while stack and out[stack[-1]]["level"] >= level:
            stack.pop()
        item["parent_id"] = out[stack[-1]]["id"] if stack else 0
        out.append(item)
        stack.append(len(out) - 1)
    return out


@router.delete("/{pid}")
def delete_project(pid: str):
    from ..tasks import manager
    if manager.is_running(pid):
        raise HTTPException(400, "翻译任务运行中，请先暂停")
    svc.delete_project(pid)
    return _ok(deleted=pid)


library_router = APIRouter(prefix="/api", tags=["library"])


@library_router.get("/library")
def scan_library(force: bool = False):
    """书库文件列表（多目录 library_dirs，缓存 TTL 内秒回，开机只扫一次）。"""
    from .. import library as libmod
    data = libmod.get_files(force=force)
    return _ok(dirs=[str(d) for d in libmod.library_dirs()], files=data["files"])
