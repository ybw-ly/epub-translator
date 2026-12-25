# -*- coding: utf-8 -*-
"""无损合成测试：构造最小 epub → 无翻译合成 → 全绿；有译文 → 正确替换。"""
import hashlib
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.epub.build import build_epub

MIMETYPE = b"application/epub+zip"
XHTML1 = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch1</title></head>
<body><h2>Chapter One</h2><p>Hello world.</p><p><img src="img/pic.jpg"/></p></body></html>"""
XHTML2 = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch2</title></head>
<body><p>Second file.</p></body></html>"""
OPF = b"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">test-001</dc:identifier>
<dc:title>Test Book</dc:title><dc:language>en</dc:language>
</metadata>
<manifest>
<item id="c1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
<item id="c2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>
<item id="img" href="img/pic.jpg" media-type="image/jpeg"/>
<item id="css" href="style.css" media-type="text/css"/>
</manifest>
<spine><itemref idref="c1"/><itemref idref="c2"/></spine>
</package>"""
CONTAINER = b"""<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
PIC = b"\xff\xd8\xff\xe0fakejpegbytes" + b"\x00" * 100
CSS = b"body { font-size: 1em; }"


def make_epub(path: Path):
    with zipfile.ZipFile(path, "w") as z:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        z.writestr(zi, MIMETYPE)
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("content.opf", OPF)
        z.writestr("text/ch1.xhtml", XHTML1)
        z.writestr("text/ch2.xhtml", XHTML2)
        z.writestr("img/pic.jpg", PIC)
        z.writestr("style.css", CSS)


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name) / "test.epub"
        make_epub(self.src)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_translation_lossless(self):
        """无翻译合成：条目一致、mimetype 合规、所有非重写文件哈希一致。"""
        out = Path(self.tmp.name) / "out.epub"
        res = build_epub(self.src, {}, target_lang="zh-CN", current_lang="en", output_path=out)
        self.assertTrue(res.ok, res.summary)
        self.assertTrue(res.entries_match)
        self.assertTrue(res.mimetype_ok)
        self.assertEqual(res.replaced_blocks, 0)
        # 除 OPF（语言更新）外全部哈希一致
        self.assertEqual(res.hash_mismatch, [])
        with zipfile.ZipFile(out) as zo, zipfile.ZipFile(self.src) as zs:
            self.assertEqual(set(zo.namelist()), set(zs.namelist()))
            self.assertEqual(zo.read("mimetype"), MIMETYPE)
            self.assertEqual(zo.read("img/pic.jpg"), PIC)
            self.assertEqual(zo.read("text/ch2.xhtml"), XHTML2)
            opf = zo.read("content.opf").decode("utf-8")
            self.assertIn("<dc:language>zh-CN</dc:language>", opf)

    def test_with_translation(self):
        """有译文：替换正确、img 不动、原文残留检查。"""
        out = Path(self.tmp.name) / "out2.epub"
        blocks = [
            {"path": "body/h2[1]", "kind": "elem", "text": "Chapter One", "translation": "第一章"},
            {"path": "body/p[1]", "kind": "elem", "text": "Hello world.", "translation": "你好世界。"},
        ]
        res = build_epub(self.src, {"text/ch1.xhtml": blocks}, target_lang="zh-CN",
                         current_lang="en", output_path=out)
        self.assertTrue(res.ok, res.summary)
        self.assertEqual(res.replaced_blocks, 2)
        with zipfile.ZipFile(out) as zo:
            ch1 = zo.read("text/ch1.xhtml").decode("utf-8")
            self.assertIn("第一章", ch1)
            self.assertIn("你好世界。", ch1)
            self.assertIn('<img src="img/pic.jpg"/>', ch1)  # img 原样
            self.assertNotIn("Chapter One", ch1)
            # 未翻译文件原字节
            self.assertEqual(zo.read("text/ch2.xhtml"), XHTML2)
            # 图片哈希一致
            self.assertEqual(hashlib.sha256(zo.read("img/pic.jpg")).hexdigest(),
                             hashlib.sha256(PIC).hexdigest())

    def test_bad_path_returns_none(self):
        """路径定位失败 → rebuild 失败 → xhtml_failed 记录，但整体不崩。"""
        out = Path(self.tmp.name) / "out3.epub"
        blocks = [{"path": "body/nonexistent[1]", "kind": "elem", "text": "x", "translation": "y"}]
        res = build_epub(self.src, {"text/ch1.xhtml": blocks}, target_lang="zh-CN",
                         current_lang="en", output_path=out)
        self.assertIn("text/ch1.xhtml", res.xhtml_failed)
        # 其他文件仍然无损
        with zipfile.ZipFile(out) as zo:
            self.assertEqual(zo.read("text/ch2.xhtml"), XHTML2)


if __name__ == "__main__":
    unittest.main()
