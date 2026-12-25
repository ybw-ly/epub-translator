# -*- coding: utf-8 -*-
"""AI 目录导航路由：读取 nav 表 / 触发 AI 生成任务 / 状态轮询。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import db, projects as svc
from ..tasks import manager

router = APIRouter(prefix="/api/projects/{pid}", tags=["nav"])


def _project_conn(pid: str):
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    return db.connect(svc.project_dir(pid) / "state.db")


@router.get("/nav")
def get_nav(pid: str):
    """读取 AI 生成的目录（nav 表，层级树）。"""
    conn = _project_conn(pid)
    rows = conn.execute(
        "SELECT id, parent_id, level, title, block_id, file_id, page_no "
        "FROM nav ORDER BY id"
    ).fetchall()
    n = conn.execute("SELECT COUNT(*) c FROM nav").fetchone()["c"]
    conn.close()
    return {"nav": [dict(r) for r in rows], "count": n}


@router.post("/nav/generate")
async def start_nav_generate(pid: str):
    """启动本地 AI 目录生成任务（与翻译独立，可并行）。"""
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    ok, msg = manager.start(pid, "nav")
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True}


@router.post("/nav/pause")
def pause_nav_generate(pid: str):
    ok = manager.cancel(pid)
    if not ok:
        raise HTTPException(400, "没有运行中的目录生成任务")
    return {"ok": True}


@router.get("/nav/status")
def nav_status(pid: str):
    """任务状态 + 进度。"""
    conn = _project_conn(pid)
    progress = db.get_meta(conn, "nav_progress", "")
    generated = db.get_meta(conn, "nav_generated", "")
    conn.close()
    info = manager.get(pid)
    running = bool(info and info.kind == "nav" and not info.task.done())
    result = info.last_result if info else {}
    return {"running": running, "progress": progress,
            "generated": generated, "result": result}
