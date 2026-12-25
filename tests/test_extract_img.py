# -*- coding: utf-8 -*-
"""img 块提取与图下译文回嵌测试（v2）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.epub.extract import collect_img_blocks, rebuild_xhtml

HTML = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body>
<p>Text before.</p>
<p><img src="Images/pic1.jpg" alt="x"/></p>
<div><img src="Images/pic2.jpg"/>caption</div>
<p>Text after <img src="../Art/pic3.png"/> inline.</p>
</body></html>"""


class TestImgBlocks(unittest.TestCase):
    def test_collect(self):
        imgs = collect_img_blocks(HTML)
        self.assertEqual(len(imgs), 3)
        self.assertEqual(imgs[0]["kind"], "img")
        self.assertEqual(imgs[0]["img_path"], "Images/pic1.jpg")
        self.assertEqual(imgs[1]["img_path"], "Images/pic2.jpg")
        self.assertEqual(imgs[2]["img_path"], "../Art/pic3.png")  # 相对路径保留

    def test_base_dir_resolution(self):
        imgs = collect_img_blocks(b'<html><body><p><img src="pic.jpg"/></p></body></html>',
                                  base_dir="OEBPS/Text")
        self.assertEqual(imgs[0]["img_path"], "OEBPS/Text/pic.jpg")

    def test_embed_after_p(self):
        """<p><img/></p>：译文插在 p 之后（防嵌套非法）。"""
        imgs = collect_img_blocks(HTML)
        imgs[0]["translation"] = "图一"
        out = rebuild_xhtml(HTML, [imgs[0]])
        self.assertIsNotNone(out)
        text = out.decode("utf-8")
        self.assertIn("</p><p class=\"trans\">图一</p>", text)

    def test_embed_after_div(self):
        """<div><img/></div>：译文插在 div 之后。"""
        imgs = collect_img_blocks(HTML)
        imgs[1]["translation"] = "图二"
        out = rebuild_xhtml(HTML, [imgs[1]])
        self.assertIsNotNone(out)
        text = out.decode("utf-8")
        self.assertIn("</div><p class=\"trans\">图二</p>", text)

    def test_inline_img(self):
        """段落中间的内联 img（父为块级 p）：译文插在 p 之后（防嵌套非法）。"""
        imgs = collect_img_blocks(HTML)
        imgs[2]["translation"] = "图三"
        out = rebuild_xhtml(HTML, [imgs[2]])
        self.assertIsNotNone(out)
        text = out.decode("utf-8")
        self.assertIn("<img src=\"../Art/pic3.png\"/> inline.</p><p class=\"trans\">图三</p>", text)

    def test_xml_valid(self):
        imgs = collect_img_blocks(HTML)
        for b in imgs:
            b["translation"] = "T"
        out = rebuild_xhtml(HTML, imgs)
        self.assertIsNotNone(out)


if __name__ == "__main__":
    unittest.main()
