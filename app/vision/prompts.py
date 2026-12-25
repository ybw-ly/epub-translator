# -*- coding: utf-8 -*-
"""OCR prompt：qwen3-vl 图片文字识别。"""
from __future__ import annotations

OCR_DEFAULT = """请识别图片中的全部文字并输出。规则：
1. 按阅读顺序逐条输出，一条一行，用换行分隔。
2. 若为竖排文字，从上到下、从右到左。
3. 漫画气泡内的文字按气泡阅读顺序；同一气泡内多行合并为一段。
4. 只输出图片中真实存在的文字，禁止编造；识别不清的用 ?? 标注。
5. 不要翻译，不要描述画面，不要输出任何解释。"""

OCR_PLAIN = """识别图中的文字内容（图注、图表文字、水印、印章等），逐行输出。
只输出真实存在的文字，识别不清的用 ?? 标注。不要翻译，不要解释。"""


def build_ocr_prompt(kind: str = "default") -> str:
    return OCR_PLAIN if kind == "plain" else OCR_DEFAULT
