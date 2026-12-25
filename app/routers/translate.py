# -*- coding: utf-8 -*-
"""翻译任务路由：开始/暂停/状态。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import projects as svc
from ..schemas import TranslateStart
from ..tasks import manager

router = APIRouter(prefix="/api/projects/{pid}/translate", tags=["translate"])


@router.post("/start")
async def start_translate(pid: str, body: TranslateStart = None):
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    concurrency = body.concurrency if body and body.concurrency else 0
    batch_size = body.batch_size if body and body.batch_size else 0
    ok, msg = manager.start(pid, kind="translate", concurrency=concurrency, batch_size=batch_size)
    if not ok:
        raise HTTPException(409, msg)
    return {"ok": True, "msg": "翻译已启动"}


@router.post("/pause")
def pause_translate(pid: str):
    if manager.cancel(pid):
        return {"ok": True, "msg": "正在暂停…"}
    raise HTTPException(409, "没有运行中的翻译任务")


@router.get("/status")
def translate_status(pid: str):
    info = manager.get(pid)
    if info is None:
        return {"running": False, "last_result": None}
    return {
        "running": not info.task.done(),
        "started_at": info.started_at,
        "last_result": info.last_result if info.task.done() else None,
    }
