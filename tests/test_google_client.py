# -*- coding: utf-8 -*-
"""GoogleTranslateClient 测试：mock 传输层，验证批量/对齐/重试/认证失败。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from app.translate.client import GoogleTranslateClient


def make_client(handler, api_key="test-key"):
    c = GoogleTranslateClient(api_key=api_key)
    c._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)
    return c


class TestGoogleClient(unittest.TestCase):
    def test_translate_batch(self):
        def handler(request):
            body = json.loads(request.content)
            self.assertEqual(body["q"], ["Hello", "World"])
            self.assertEqual(body["target"], "zh-CN")
            self.assertIn("key=test-key", str(request.url))
            return httpx.Response(200, json={"data": {
                "translations": [{"translatedText": "你好"}, {"translatedText": "世界"}],
            }})

        async def run():
            c = make_client(handler)
            res = await c.translate_batch([], ["Hello", "World"])
            await c.close()
            return res

        res = self._async(run())
        self.assertEqual(res.translations, ["你好", "世界"])
        self.assertEqual(res.error, "")

    def test_align_mismatch(self):
        """返回数量与输入不一致 → ALIGN 错误（触发上层拆半降级）。"""
        def handler(request):
            return httpx.Response(200, json={"data": {
                "translations": [{"translatedText": "只有一个"}],
            }})

        async def run():
            c = make_client(handler)
            res = await c.translate_batch([], ["a", "b"])
            await c.close()
            return res

        res = self._async(run())
        self.assertIsNone(res.translations)
        self.assertTrue(res.error.startswith("ALIGN"))

    def test_429_retry_then_ok(self):
        """429 限流后重试成功。"""
        calls = []

        def handler(request):
            calls.append(1)
            if len(calls) == 1:
                return httpx.Response(429, json={})
            return httpx.Response(200, json={"data": {
                "translations": [{"translatedText": "你好"}],
            }})

        async def run():
            c = make_client(handler)
            res = await c.translate_batch([], ["Hello"])
            await c.close()
            return res

        res = self._async(run())
        self.assertEqual(res.translations, ["你好"])
        self.assertEqual(len(calls), 2)

    def test_401_key_invalid(self):
        def handler(request):
            return httpx.Response(401, json={"error": {"message": "API key not valid"}})

        async def run():
            c = make_client(handler)
            res = await c.translate_batch([], ["Hello"])
            await c.close()
            return res

        res = self._async(run())
        self.assertIsNone(res.translations)
        self.assertIn("HTTP 401", res.error)

    def test_no_key(self):
        async def run():
            c = make_client(lambda r: httpx.Response(200, json={}), api_key="")
            res = await c.translate_batch([], ["Hello"])
            await c.close()
            return res

        res = self._async(run())
        self.assertIsNone(res.translations)
        self.assertIn("未配置", res.error)

    def test_test_key_ok(self):
        def handler(request):
            return httpx.Response(200, json={"data": {"translations": [{"translatedText": "你好"}]}})

        async def run():
            c = make_client(handler)
            res = await c.test_key()
            await c.close()
            return res

        res = self._async(run())
        self.assertTrue(res["ok"])

    def test_test_key_no_key(self):
        async def run():
            c = make_client(lambda r: httpx.Response(200, json={}), api_key="")
            res = await c.test_key()
            await c.close()
            return res

        res = self._async(run())
        self.assertFalse(res["ok"])

    def test_batch_too_large(self):
        """>128 段 → ALIGN 错误（Google 上限，交给上层拆批）。"""
        async def run():
            c = make_client(lambda r: httpx.Response(200, json={}))
            res = await c.translate_batch([], ["x"] * 200)
            await c.close()
            return res

        res = self._async(run())
        self.assertIsNone(res.translations)
        self.assertTrue(res.error.startswith("ALIGN"))

    @staticmethod
    def _async(coro):
        import asyncio
        return asyncio.new_event_loop().run_until_complete(coro)


if __name__ == "__main__":
    unittest.main()
