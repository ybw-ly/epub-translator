# -*- coding: utf-8 -*-
"""缓存清理路由：报告占位、按项目清、全量清。

规则见 app/cleanup.py（source/ 与源书副本属于"翻译进行中"，成品与译文永久保留）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import cleanup
from .. import projects as svc

router = APIRouter(prefix="/api", tags=["cleanup"])


class CleanAllReq(BaseModel):
    dry_run: bool = True          # 默认只统计，不删
    drop_book: bool = True        # 连源书副本一起清（原件不在书库且无成品时自动保留）


def _all(**kwargs):
    try:
        return cleanup.clean_all(**kwargs)
    except cleanup.ActivityUnknown as exc:
        raise HTTPException(503, "无法确认任务状态，本批已中止") from exc


def _project(pid):
    try:
        cleanup.project_dir(pid)
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(400, "无效项目标识") from exc
    if not svc.project_exists(pid):
        raise HTTPException(404, "项目不存在")


@router.get("/cleanup/report")
def report():
    """各占位统计（只读，用于 UI 展示"能省多少"）。"""
    r = _all(dry_run=True)
    return {
        "projects": r["projects"],
        "source_gb": round(r["source_freed"] / 1e9, 2),
        "book_gb": round(r["book_freed"] / 1e9, 2),
        "book_kept": r["book_kept"][:50],
        "book_kept_count": len(r["book_kept"]),
        "skipped_busy": r["skipped_busy"],
        "errors": r["errors"][:20],
    }


@router.post("/cleanup/all")
def clean_all(body: CleanAllReq = None):
    req = body or CleanAllReq()
    r = _all(dry_run=req.dry_run, drop_book=req.drop_book)
    r["source_gb"] = round(r["source_freed"] / 1e9, 2)
    r["book_gb"] = round(r["book_freed"] / 1e9, 2)
    return r


@router.post("/projects/{pid}/cleanup")
def clean_one(pid: str, drop_book: bool = True, drop_state: bool = False):
    _project(pid)
    try:
        r = cleanup.clean_project(pid, drop_book=drop_book, drop_state=drop_state)
    except cleanup.ProjectBusy as exc:
        raise HTTPException(409, "项目正在使用，先暂停再清理") from exc
    except cleanup.ActivityUnknown as exc:
        raise HTTPException(503, "任务状态未知，未执行清理") from exc
    r["freed_mb"] = round(r["freed"] / 1e6, 1)
    return r


@router.get("/projects/{pid}/image")
def project_image(pid: str, path: str, page: int = 0):
    """按需取图：source/ 被清掉也能用（页图现渲染、嵌入图现重提）。

    前端 block 列表的缩略图改走这里，替代原来的 /static/projects/<pid>/source/…。
    """
    _project(pid)
    rel = (path or "").strip()
    try:
        cleanup.image_path(cleanup.project_dir(pid), rel)
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(400, "非法图片路径") from exc
    from fastapi.responses import Response
    from ..vision.runner import _ensure_image_bytes
    try:
        data = _ensure_image_bytes(svc.project_dir(pid), rel, page)
    except FileNotFoundError:
        raise HTTPException(404, f"素材不可用：{rel}")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"取图失败：{type(e).__name__}: {e}")
    mime = "image/png" if rel.lower().endswith(".png") else \
        "image/jpeg" if rel.lower().endswith((".jpg", ".jpeg")) else "application/octet-stream"
    return Response(content=data, media_type=mime)
