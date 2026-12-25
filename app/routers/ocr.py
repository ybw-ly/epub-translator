# -*- coding: utf-8 -*-
"""图片识别（OCR）任务路由。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import projects as svc
from ..tasks import manager
from ..vision.client import OllamaClient, OllamaDownError

router = APIRouter(prefix="/api/projects/{pid}/ocr", tags=["ocr"])


@router.post("/start")
async def start_ocr(pid: str):
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    # 前置健康检查
    client = OllamaClient()
    try:
        health = await client.health()
    except OllamaDownError as e:
        raise HTTPException(400, str(e))
    finally:
        await client.close()
    if not health.get("ok"):
        raise HTTPException(400, f"Ollama 异常：{health.get('error')}")
    if not health.get("model_ready"):
        model = client.model
        raise HTTPException(400, f"模型 {model} 未安装（可用：{', '.join(health.get('models', [])[:10]) or '无'}）")

    ok, msg = manager.start(pid, kind="ocr")
    if not ok:
        raise HTTPException(409, msg)
    return {"ok": True, "msg": "识别已启动"}


@router.post("/pause")
def pause_ocr(pid: str):
    if manager.cancel(pid):
        return {"ok": True, "msg": "正在暂停…"}
    raise HTTPException(409, "没有运行中的识别任务")


@router.get("/status")
def ocr_status(pid: str):
    info = manager.get(pid)
    if info is None:
        return {"running": False, "last_result": None}
    return {
        "running": not info.task.done(),
        "kind": info.kind,
        "started_at": info.started_at,
        "last_result": info.last_result if info.task.done() else None,
    }
