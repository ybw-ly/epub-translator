# -*- coding: utf-8 -*-
"""Prompt 模板测试：术语表注入、方向、JSON 格式。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.translate.prompts import build_messages, lang_name


class TestPrompts(unittest.TestCase):
    def test_basic(self):
        msgs = build_messages("en", "zh-CN", ["Hello", "World"])
        self.assertEqual(len(msgs), 2)
        self.assertIn("英语", msgs[0]["content"])
        self.assertIn("简体中文", msgs[0]["content"])
        # user 内容含待译段落 JSON
        user = msgs[1]["content"]
        self.assertIn("Hello", user)
        self.assertIn("术语表", user)

    def test_glossary_injection(self):
        gl = [("Xeelee", "奇利"), ("Ghost Pit", "幽灵坑")]
        msgs = build_messages("en", "zh-CN", ["Xeelee"], glossary=gl)
        user = msgs[1]["content"]
        self.assertIn("Xeelee → 奇利", user)
        self.assertIn("Ghost Pit → 幽灵坑", user)

    def test_json_parseable(self):
        """user 中嵌入的 JSON 数组可被 json.loads 还原。"""
        texts = ["Line one", "Line two\nwith break", "含中文的段落：测试"]
        msgs = build_messages("zh", "en", texts)
        user = msgs[1]["content"]
        # 提取待译 JSON 数组部分（第一个 [ 到其匹配的 ]）
        start = user.find("[")
        end = user.find("]", start) + 1
        arr = json.loads(user[start:end])
        self.assertEqual(arr, texts)

    def test_lang_name(self):
        self.assertIn("英语", lang_name("en"))
        self.assertIn("中文", lang_name("zh-CN"))
        self.assertEqual(lang_name("xx"), "xx")


if __name__ == "__main__":
    unittest.main()
