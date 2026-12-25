# -*- coding: utf-8 -*-
"""Ollama 视觉客户端（qwen3-vl）：健康检查 / 模型列表 / 图片文字识别。"""
from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path

import httpx

from ..config import get_settings


class OllamaDownError(Exception):
    """Ollama 未运行或不可达。"""


class OllamaClient:
    def __init__(self, base_url: str | None = None, model: str | None = None,
                 timeout: float | None = None):
        s = get_settings()
        self.base_url = (base_url or s.get("ollama_url", "http://127.0.0.1:11434")).rstrip("/")
        self.model = model or s.get("ollama_model", "qwen3-vl:8b")
        self.timeout = timeout or float(s.get("ocr_timeout", 600))
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=5.0),
                                             trust_env=False)
        return self._client

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def health(self) -> dict:
        """Ollama 可达性 + 模型列表。"""
        client = await self._get_client()
        try:
            v = await client.get(f"{self.base_url}/api/version", timeout=10.0)
            if v.status_code != 200:
                return {"ok": False, "error": f"HTTP {v.status_code}"}
        except Exception as e:  # noqa: BLE001
            raise OllamaDownError(f"Ollama 不可达（{self.base_url}）：{e}") from e
        try:
            tags = await client.get(f"{self.base_url}/api/tags", timeout=10.0)
            models = [m.get("name", "") for m in tags.json().get("models", [])] if tags.status_code == 200 else []
        except Exception:
            models = []
        return {"ok": True, "version": v.json().get("version", "?"), "models": models,
                "model_ready": self.model in models}

    async def ocr(self, image: bytes | Path, prompt: str, max_tokens: int = 2000) -> str:
        """识别图片文字。返回识别文本（无包装）。失败抛异常。"""
        if isinstance(image, Path):
            image = image.read_bytes()
        b64 = base64.b64encode(image).decode()
        client = await self._get_client()
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
            "stream": False,
            "keep_alive": "1m",
            "options": {"temperature": 0, "num_ctx": 8192, "think": False},
            "max_tokens": max_tokens,
        }
        delays = [2, 5, 12]
        attempt = 0
        while True:
            try:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            except (httpx.TimeoutException, httpx.TransportError, httpx.ConnectError) as e:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                raise OllamaDownError(f"OCR 请求失败：{e}") from e
            if resp.status_code == 200:
                data = resp.json()
                content = (data.get("message") or {}).get("content", "")
                if data.get("error"):
                    raise RuntimeError(f"Ollama 错误：{data['error']}")
                return content.strip()
            if resp.status_code in (404, 400):
                raise RuntimeError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")
            if attempt < 3:
                await asyncio.sleep(delays[min(attempt, 2)])
                attempt += 1
                continue
            raise RuntimeError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")


    async def chat_text(self, messages: list[dict], max_tokens: int = 2000) -> str:
        """纯文本对话（AI 目录判定等，无图片）。返回响应文本。"""
        client = await self._get_client()
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": "1m",
            # qwen3 的 think 是顶层参数（放 options 不生效，会输出超长思考链）
            "think": False,
            "options": {"temperature": 0, "num_ctx": 8192},
            "max_tokens": max_tokens,
        }
        delays = [2, 5, 12]
        attempt = 0
        while True:
            try:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            except (httpx.TimeoutException, httpx.TransportError, httpx.ConnectError) as e:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                raise OllamaDownError(f"AI 请求失败：{e}") from e
            if resp.status_code == 200:
                data = resp.json()
                if data.get("error"):
                    raise RuntimeError(f"Ollama 错误：{data['error']}")
                return (data.get("message") or {}).get("content", "").strip()
            if resp.status_code in (404, 400):
                raise RuntimeError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")
            if attempt < 3:
                await asyncio.sleep(delays[min(attempt, 2)])
                attempt += 1
                continue
            raise RuntimeError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")


def jpeg_for_ocr(image_bytes: bytes, max_side: int = 2048) -> bytes:
    """OCR 输入统一缩放为 ≤max_side JPEG（减少 base64 膨胀与显存占用）。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(image_bytes))
        w, h = im.size
        if max(w, h) > max_side:
            ratio = max_side / max(w, h)
            im = im.resize((int(w * ratio), int(h * ratio)), Image.LANCZOS)
        if im.mode in ("RGBA", "P", "LA"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        return buf.getvalue()
    except Exception:
        return image_bytes
