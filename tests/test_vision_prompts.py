# -*- coding: utf-8 -*-
"""OCR prompt 测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.vision.prompts import build_ocr_prompt


class TestOcrPrompts(unittest.TestCase):
    def test_default_prompt(self):
        p = build_ocr_prompt("default")
        self.assertIn("逐条输出", p)
        self.assertIn("竖排", p)
        self.assertIn("气泡", p)
        self.assertIn("禁止编造", p)

    def test_plain_prompt(self):
        p = build_ocr_prompt("plain")
        self.assertIn("图注", p)
        self.assertIn("逐行输出", p)

    def test_unknown_kind_defaults(self):
        p = build_ocr_prompt("whatever")
        self.assertIn("逐条输出", p)
