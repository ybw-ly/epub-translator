# -*- coding: utf-8 -*-
"""设置路由：读写全局设置 + API key 测试。"""
from __future__ import annotations

from fastapi import APIRouter

from ..config import (get_api_key, get_settings, key_source, mask_key,
                      update_settings)

router = APIRouter(prefix="/api", tags=["settings"])

MASKABLE = {"api_key", "google_api_key"}


@router.get("/settings")
def read_settings():
    s = get_settings()
    out = dict(s)
    if out.get("api_key"):
        out["api_key"] = mask_key(out["api_key"])
        out["api_key_masked"] = True
    out["key_source"] = key_source()
    return out


@router.put("/settings")
def write_settings(body: dict):
    patch = {k: v for k, v in body.items() if k in get_settings() or k == "api_key"}
    s = update_settings(patch)
    # 书库目录等变更 → 清扫描缓存，下次 /api/library 重扫
    if any(k in patch for k in ("library_dir", "library_dirs")):
        from .. import library as libmod
        libmod.invalidate()
    out = dict(s)
    if out.get("api_key"):
        out["api_key"] = mask_key(out["api_key"])
    out["key_source"] = key_source()
    return out


@router.post("/settings/test-key")
async def test_key(body: dict = None):
    s = get_settings()
    provider = (body or {}).get("provider") or s.get("provider", "google")
    if str(provider).strip().lower() == "google":
        from ..translate.client import GoogleTranslateClient
        key = (body or {}).get("google_api_key") or s.get("google_api_key", "")
        client = GoogleTranslateClient(api_key=key)
    else:
        from ..translate.client import DeepSeekClient
        key = (body or {}).get("api_key") or get_api_key()
        client = DeepSeekClient(api_key=key)
    try:
        res = await client.test_key()
    finally:
        await client.close()
    return res


@router.post("/settings/test-ollama")
async def test_ollama():
    from ..vision.client import OllamaClient, OllamaDownError
    client = OllamaClient()
    try:
        res = await client.health()
    except OllamaDownError as e:
        return {"ok": False, "error": str(e)}
    finally:
        await client.close()
    res["model_configured"] = client.model
    return res


@router.post("/lumina/unload")
async def lumina_unload():
    """转发到 Lumina 卸载本地翻译模型，释放显存（下次翻译自动重新加载）。"""
    import httpx
    s = get_settings()
    api_base = (s.get("api_base") or "").rstrip("/")
    host = api_base[:-3] if api_base.endswith("/v1") else api_base
    if not host:
        return {"ok": False, "error": "未配置 api_base"}
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as c:
            r = await c.post(f"{host}/api/llm/unload")
    except Exception as e:
        return {"ok": False, "error": f"Lumina 不可达（{host}）：{e}"}
    if r.status_code != 200:
        return {"ok": False, "error": f"Lumina HTTP {r.status_code}: {r.text[:200]}"}
    data = r.json()
    return {"ok": True, "unloaded": bool(data.get("unloaded")),
            "llm_loaded": bool(data.get("llm_loaded"))}
