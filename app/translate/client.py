# -*- coding: utf-8 -*-
"""DeepSeek OpenAI 兼容客户端：异步批请求、JSON 对齐、退避重试、余额/限流分类。"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field

import httpx

from ..config import get_settings


class BalanceError(Exception):
    """402 余额不足。"""


class TranslateError(Exception):
    """翻译请求最终失败。"""


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class BatchResult:
    translations: list[str] | None = None   # None = 失败
    usage: Usage = field(default_factory=Usage)
    error: str = ""


class DeepSeekClient:
    def __init__(self, api_key: str | None = None, base_url: str | None = None,
                 model: str | None = None, timeout: float | None = None):
        s = get_settings()
        self.api_key = api_key or s.get("api_key", "")
        self.base_url = (base_url or s.get("api_base", "https://api.deepseek.com")).rstrip("/")
        self.model = model or s.get("model", "deepseek-chat")
        self.timeout = timeout or float(s.get("timeout", 120))
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            # trust_env=False：忽略系统 HTTP(S)_PROXY（CherryStudio 代理规则会劫持直连请求）
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout, connect=10.0),
                headers={"Authorization": f"Bearer {self.api_key}"},
                trust_env=False,
            )
        return self._client

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def test_key(self) -> dict:
        """最短请求验证 key。返回 {ok, error, model}。"""
        if not self.api_key:
            return {"ok": False, "error": "未配置 API key"}
        client = await self._get_client()
        try:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 5,
                },
            )
            if resp.status_code == 200:
                return {"ok": True, "model": resp.json().get("model", self.model)}
            return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:200]}

    async def _chat(self, messages: list[dict], temperature: float,
                    max_tokens: int) -> tuple[dict, Usage]:
        """一次 chat 请求，内部退避重试。成功返回 (json, usage)。"""
        s = get_settings()
        client = await self._get_client()
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        # 关闭推理模型的思考链：思考 token 计费但不进译文。
        # 实测 deepseek-v4-flash 单次思考占输出 token 的 92%（203 vs 16）。
        # settings.json 里配 reasoning_effort（如 "none"）才生效；留空则不下发该字段，
        # 对不支持它的后端（Lumina 等）零影响。
        _reasoning_effort = s.get("reasoning_effort") if isinstance(s, dict) else None
        if _reasoning_effort:
            payload["reasoning_effort"] = _reasoning_effort
        delays = [1, 3, 9]
        attempt = 0
        while True:
            try:
                resp = await client.post(f"{self.base_url}/chat/completions", json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                raise TranslateError(f"网络错误：{e}") from e

            if resp.status_code == 200:
                data = resp.json()
                usage = Usage(
                    prompt_tokens=data.get("usage", {}).get("prompt_tokens", 0),
                    completion_tokens=data.get("usage", {}).get("completion_tokens", 0),
                )
                content = data["choices"][0]["message"]["content"]
                try:
                    return json.loads(content), usage
                except json.JSONDecodeError as e:
                    raise TranslateError(f"响应非 JSON：{content[:200]}") from e

            if resp.status_code == 402:
                raise BalanceError("API 余额不足（402）")
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                wait = max(int(retry_after) if retry_after and retry_after.isdigit() else delays[min(attempt, 2)], 1)
                if attempt < 3:
                    await asyncio.sleep(wait)
                    attempt += 1
                    continue
                raise TranslateError(f"限流（429），已重试 3 次")
            if 500 <= resp.status_code < 600:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                raise TranslateError(f"服务端错误（{resp.status_code}）")
            raise TranslateError(f"HTTP {resp.status_code}: {resp.text[:300]}")

    async def chat_text(self, messages: list[dict], max_tokens: int = 2000) -> str:
        """通用对话（AI 目录判定等），返回响应文本（JSON 对象序列化）。"""
        data, _usage = await self._chat(messages, 0.0, max_tokens)
        return json.dumps(data, ensure_ascii=False)

    async def translate_batch(
        self,
        messages: list[dict],
        texts: list[str],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> BatchResult:
        """翻译一批段落，带对齐校验（数量必须一致，不校验内容）。"""
        s = get_settings()
        temp = temperature if temperature is not None else float(s.get("temperature", 1.3))
        mt = max_tokens if max_tokens is not None else int(s.get("max_tokens", 4096))
        try:
            data, usage = await self._chat(messages, temp, mt)
        except BalanceError as e:
            return BatchResult(translations=None, error=f"BALANCE:{e}")
        except TranslateError as e:
            return BatchResult(translations=None, error=f"FAIL:{e}")
        except Exception as e:  # noqa: BLE001
            return BatchResult(translations=None, error=f"FAIL:{e}")

        tr = data.get("translations") if isinstance(data, dict) else None
        if not isinstance(tr, list) or len(tr) != len(texts):
            return BatchResult(translations=None, error=f"ALIGN: 期望 {len(texts)} 段，得到 {len(tr) if isinstance(tr, list) else '非数组'}")
        for t in tr:
            if not isinstance(t, str):
                return BatchResult(translations=None, error=f"ALIGN: 含非字符串元素")
        return BatchResult(translations=tr, usage=usage)


def split_batch(texts: list[str]) -> tuple[list[str], list[str]]:
    """拆半。返回 (左半, 右半)。"""
    mid = (len(texts) + 1) // 2
    return texts[:mid], texts[mid:]


class GoogleTranslateClient:
    """Google Cloud Translation API v2 客户端（官方 REST 接口）。

    与 DeepSeekClient 接口对齐（translate_batch/test_key/close），
    供 runner 按 provider 切换。translate_batch 忽略 messages（无 prompt）。
    """

    BASE = "https://translation.googleapis.com/language/translate/v2"

    def __init__(self, api_key: str | None = None, proxy: str | None = None,
                 timeout: float | None = None):
        s = get_settings()
        self.api_key = (api_key or s.get("google_api_key", "")).strip()
        self.proxy = (proxy if proxy is not None else s.get("google_proxy", "") or None)
        self.timeout = timeout or float(s.get("timeout", 120))
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            kwargs = {
                "timeout": httpx.Timeout(self.timeout, connect=15.0),
            }
            if self.proxy:
                # 显式代理（用户指定 http://ip:port）
                kwargs["proxy"] = self.proxy
                kwargs["trust_env"] = False
            else:
                # 默认信任系统代理（墙内访问 googleapis 必需）；trust_env 不显式置 False
                kwargs["trust_env"] = True
            self._client = httpx.AsyncClient(**kwargs)
        return self._client

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def test_key(self) -> dict:
        """最短翻译请求验证 key。返回 {ok, error}。"""
        if not self.api_key:
            return {"ok": False, "error": "未配置 Google API key"}
        client = await self._get_client()
        try:
            resp = await client.post(
                f"{self.BASE}?key=<REDACTED>",
                json={"q": ["hello"], "target": "zh-CN", "format": "text"},
            )
            if resp.status_code == 200:
                return {"ok": True, "model": "google-translate-v2"}
            return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:200]}

    async def translate_batch(
        self,
        messages: list[dict],   # 兼容接口：Google 无 prompt，忽略
        texts: list[str],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> BatchResult:
        """批量翻译纯文本。同批内所有段落到同一目标语言。"""
        if not self.api_key:
            return BatchResult(translations=None, error="FAIL:未配置 Google API key")
        if not texts:
            return BatchResult(translations=[])
        s = get_settings()
        tgt = s.get("default_target", "zh-CN")
        client = await self._get_client()
        payload = {"q": texts, "target": tgt, "format": "text"}
        # 超过 128 段的请求 Google 会拒绝，超长拆两次仍失败交给上层逐段单发
        if len(texts) > 128:
            return BatchResult(translations=None, error="ALIGN: 批过大")
        delays = [1, 3, 9]
        attempt = 0
        while True:
            try:
                resp = await client.post(f"{self.BASE}?key=<REDACTED>", json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                return BatchResult(translations=None, error=f"FAIL:网络错误：{e}")

            if resp.status_code == 200:
                data = resp.json()
                try:
                    items = data["data"]["translations"]
                except (KeyError, TypeError):
                    return BatchResult(translations=None, error=f"FAIL:响应格式异常：{resp.text[:200]}")
                tr = [i.get("translatedText", "") for i in items]
                if len(tr) != len(texts):
                    return BatchResult(translations=None,
                                       error=f"ALIGN: 期望 {len(texts)} 段，得到 {len(tr)}")
                return BatchResult(translations=tr, usage=Usage())

            if resp.status_code == 429:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                return BatchResult(translations=None, error="FAIL:限流（429），已重试 3 次")
            if 500 <= resp.status_code < 600:
                if attempt < 3:
                    await asyncio.sleep(delays[min(attempt, 2)])
                    attempt += 1
                    continue
                return BatchResult(translations=None, error=f"FAIL:服务端错误（{resp.status_code}）")
            return BatchResult(translations=None,
                               error=f"FAIL:HTTP {resp.status_code}: {resp.text[:300]}")
