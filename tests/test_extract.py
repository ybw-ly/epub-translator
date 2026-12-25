# -*- coding: utf-8 -*-
"""块提取 → 译文回嵌 roundtrip 一致性测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.epub.extract import extract_blocks, rebuild_xhtml

SIMPLE_HTML = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Test</title><link href="style.css" rel="stylesheet"/></head>
<body>
  <div class="wrap">
    <h2>Chapter One</h2>
    <p class="para">The quick <em>brown</em> fox jumps.</p>
    <p>Second paragraph<br/>with a line break.</p>
    <blockquote>Quoted text</blockquote>
    <div>Direct text in div</div>
    <ul><li>Item one</li><li>Item two</li></ul>
    <p>Mixed <span>inline</span> <img src="pic.jpg" alt="pic"/> text here</p>
  </div>
</body>
</html>
"""


class TestExtract(unittest.TestCase):
    def test_block_count_and_text(self):
        blocks = extract_blocks(SIMPLE_HTML.encode("utf-8"))
        texts = [b["text"] for b in blocks]
        self.assertIn("Chapter One", texts)
        self.assertIn("The quick brown fox jumps.", texts)  # em 内联合并
        self.assertIn("Second paragraph\nwith a line break.", texts)  # br → \n
        self.assertIn("Quoted text", texts)
        self.assertIn("Direct text in div", texts)
        self.assertIn("Item one", texts)
        # 混合内容（内嵌 img）：整段一个块，图写成 {{IMG}} 占位符（2026-09-27 起）
        mixed = [b for b in blocks if b["kind"] == "mixed"]
        self.assertEqual(len(mixed), 1, "含 img 段落应成一个 mixed 块")
        self.assertEqual(mixed[0]["text"], "Mixed inline {{IMG}} text here")
        self.assertEqual(mixed[0]["text"].count("{{IMG}}"), 1)
        # div 包裹层不应被误提为块（它含块级后代）
        div_blocks = [b for b in blocks if b["tag"] == "div"]
        self.assertEqual(len(div_blocks), 1, "只有直接含文本的 div 成块")

    def test_roundtrip_embed(self):
        raw = SIMPLE_HTML.encode("utf-8")
        blocks = extract_blocks(raw)
        # 给全部块塞译文（占位块必须保持 {{IMG}} 个数，否则会被跳过而保留原文）
        for i, b in enumerate(blocks):
            b["translation"] = f"译文{i}" + "{{IMG}}" * b["text"].count("{{IMG}}")
        out = rebuild_xhtml(raw, blocks)
        self.assertIsNotNone(out, "回嵌应成功且 XML 良构")
        text = out.decode("utf-8")
        for i in range(len(blocks)):
            self.assertIn(f"译文{i}", text)
        # 原文不应残留
        self.assertNotIn("The quick", text)
        # 标签与属性保留（属性顺序不保证，分开断言）
        self.assertIn('class="para"', text)
        self.assertIn('src="pic.jpg"', text)
        self.assertIn("alt=\"pic\"", text)

    def test_partial_embed(self):
        """只回嵌部分块（文件级混合策略场景）：已译的替换、未译的保留原文。"""
        raw = SIMPLE_HTML.encode("utf-8")
        blocks = extract_blocks(raw)
        blocks[0]["translation"] = "只翻第一个"
        out = rebuild_xhtml(raw, blocks[:1])
        self.assertIsNotNone(out)
        text = out.decode("utf-8")
        self.assertIn("只翻第一个", text)
        self.assertNotIn("Chapter One", text)   # 第一个块已被替换
        self.assertIn("The quick", text)        # 其余块保留原文

    def test_br_and_xml_valid(self):
        raw = SIMPLE_HTML.encode("utf-8")
        blocks = extract_blocks(raw)
        for b in blocks:
            b["translation"] = "T"
        out = rebuild_xhtml(raw, blocks)
        self.assertIsNotNone(out)

    def test_newline_to_br(self):
        """译文 \n 转 <br/>（原版行结构保留，v2.1）。"""
        html = b"<html><body><p>a<br/>b</p></body></html>"
        blocks = extract_blocks(html)
        self.assertEqual(blocks[0]["text"], "a\nb")
        blocks[0]["translation"] = "甲\n乙"
        out = rebuild_xhtml(html, blocks)
        self.assertIsNotNone(out)
        self.assertIn("甲<br/>乙", out.decode("utf-8"))

    def test_zh_css_injection(self):
        """目标语言中文时注入排版样式。"""
        html = b"<html><body><p>Hi</p></body></html>"
        blocks = extract_blocks(html)
        blocks[0]["translation"] = "你好"
        out_zh = rebuild_xhtml(html, blocks, inject_zh_css=True)
        self.assertIsNotNone(out_zh)
        self.assertIn("text-indent", out_zh.decode("utf-8"))
        out_no = rebuild_xhtml(html, blocks, inject_zh_css=False)
        self.assertNotIn("text-indent", out_no.decode("utf-8"))

    def test_single_inline_wrap(self):
        """<p><em>text</em></p> 形态应保留 em 包裹。"""
        html = b'<html><body><p class="x"><em>italic</em></p></body></html>'
        blocks = extract_blocks(html)
        self.assertEqual(len(blocks), 1)
        blocks[0]["translation"] = "斜体"
        out = rebuild_xhtml(html, blocks)
        self.assertIsNotNone(out)
        self.assertIn("<em>斜体</em>", out.decode("utf-8"))

    def test_mixed_embed(self):
        """占位块回嵌：整段译文按 {{IMG}} 切分，原 img 元素插回原位。"""
        html = b'<html><body><p>Left <img src="a.jpg"/> Right</p></body></html>'
        blocks = extract_blocks(html)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["kind"], "mixed")
        self.assertEqual(blocks[0]["text"], "Left {{IMG}} Right")
        blocks[0]["translation"] = "左{{IMG}}右"
        out = rebuild_xhtml(html, blocks)
        self.assertIsNotNone(out)
        text = out.decode("utf-8")
        self.assertIn("左<img src=\"a.jpg\"/>右", text)
        self.assertNotIn("Left", text)

    def test_mixed_embed_interleaves_multiple_images(self):
        """多张内嵌图：顺序不能错，图一个都不能丢。"""
        html = (b'<html><body><p>Let f: <img src="a.jpg"/> be '
                b'<img src="b.jpg"/> done</p></body></html>')
        blocks = extract_blocks(html)
        self.assertEqual(len(blocks), 1)
        b = blocks[0]
        self.assertEqual(b["kind"], "mixed")
        self.assertEqual(b["text"].count("{{IMG}}"), 2)
        b["translation"] = "令 f：{{IMG}} 为 {{IMG}} 完成"
        out = rebuild_xhtml(html, blocks)
        self.assertIsNotNone(out)
        text = out.decode("utf-8")
        self.assertIn('令 f：<img src="a.jpg"/> 为 <img src="b.jpg"/> 完成', text)
        self.assertNotIn("Let f", text)

    def test_mixed_placeholder_mismatch_keeps_original(self):
        """占位符数不符：该块保留原文并告警，**不连累同文件其它块**。"""
        html = (b'<html><body><p>Left <img src="a.jpg"/> right '
                b'<img src="b.jpg"/> end</p><p>Plain</p></body></html>')
        blocks = extract_blocks(html)
        mixed = [b for b in blocks if b["kind"] == "mixed"]
        self.assertEqual(len(mixed), 1)
        mixed[0]["translation"] = "左{{IMG}}右"          # 少了一个占位符
        [b for b in blocks if b["kind"] == "elem"][0]["translation"] = "普通"
        warn: list = []
        out = rebuild_xhtml(html, blocks, warn=warn)
        self.assertIsNotNone(out, "非致命问题不应让整篇回退成原文")
        text = out.decode("utf-8")
        self.assertIn("Left", text)          # 该块保留原文
        self.assertNotIn("左{{IMG}}右", text)
        self.assertIn("普通", text)          # 同文件其它块照常替换
        self.assertEqual(len(warn), 1)
        self.assertIn("数不符", warn[0])

    def test_ruby_still_fragments(self):
        """ruby 等其它混合内容仍走 tn 分段（不套用占位符方案）。"""
        html = "<html><body><p><ruby>漢<rt>kan</rt></ruby>字 tail</p></body></html>"
        blocks = extract_blocks(html.encode("utf-8"))
        self.assertTrue(blocks and all(b["kind"] == "tn" for b in blocks),
                        f"ruby 应仍为 tn，实得 {[b['kind'] for b in blocks]}")

    def test_img_only_element_makes_no_block(self):
        """纯图元素不产块（那些图由 collect_img_blocks 收）。"""
        html = b'<html><body><p><img src="a.jpg"/></p><p>Real text</p></body></html>'
        blocks = extract_blocks(html)
        self.assertEqual([b["kind"] for b in blocks], ["elem"])
        self.assertEqual(blocks[0]["text"], "Real text")


if __name__ == "__main__":
    unittest.main()
