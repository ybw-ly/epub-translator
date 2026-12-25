# -*- coding: utf-8 -*-
"""PDF 重建输出（epub_from_dir）测试。"""
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.builders.epub_from_dir import build_epub_from_dir, _page_xhtml


class TestPageXhtml(unittest.TestCase):
    def test_text_block(self):
        html = _page_xhtml(1, [{"kind": "elem", "text": "Hello", "translation": "你好"}])
        self.assertIn("class=\"trans\"", html)
        self.assertIn("你好</p>", html)
        self.assertNotIn("Hello", html)

    def test_untranstext(self):
        html = _page_xhtml(2, [{"kind": "elem", "text": "Hello"}])
        self.assertIn("Hello</p>", html)

    def test_img_with_translation(self):
        html = _page_xhtml(3, [{"kind": "img", "img_path": "pages/p0002.png", "translation": "图下译文"}])
        self.assertIn('<img src="../pages/p0002.png"', html)
        self.assertIn("<figcaption>图下译文</figcaption>", html)

    def test_img_without_translation(self):
        html = _page_xhtml(4, [{"kind": "img", "img_path": "images/p0002_i0.jpeg"}])
        self.assertIn("<figure", html)
        self.assertNotIn("figcaption", html)

    def test_escape(self):
        html = _page_xhtml(5, [{"kind": "elem", "text": "a<b&c", "translation": "x<y&z"}])
        self.assertIn("x&lt;y&amp;z", html)

    def test_newline_to_br(self):
        """译文 \n 转 <br/>（v2.1 重排）。"""
        html = _page_xhtml(6, [{"kind": "elem", "text": "a\nb", "translation": "甲\n乙"}])
        self.assertIn("甲<br/>乙", html)
        self.assertNotIn("\n乙", html)

    def test_margin_by_pos_y(self):
        """段间距按 pos_y 还原。"""
        html = _page_xhtml(7, [
            {"kind": "elem", "text": "a", "translation": "A", "pos_y": 0.05},
            {"kind": "elem", "text": "b", "translation": "B", "pos_y": 0.15},
        ])
        self.assertIn("margin-top:0.40em", html)   # 首块 0.05*8
        self.assertIn("margin-top:0.80em", html)   # 第二块 (0.15-0.05)*8


class TestBuildFromDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pdir = Path(self.tmp.name)
        # source 素材
        src = self.pdir / "source"
        (src / "images").mkdir(parents=True)
        (src / "thumbs").mkdir()
        self.pic = b"\xff\xd8\xff\xe0" + b"\x00" * 100
        (src / "images" / "p0000_i0.jpeg").write_bytes(self.pic)
        # state.db
        db.init_db(self.pdir / "state.db")
        conn = db.connect(self.pdir / "state.db")
        db.set_meta(conn, "fmt", "pdf")
        db.set_meta(conn, "title", "测试书")
        c1 = conn.execute("INSERT INTO files(path,kind,status,block_count) VALUES('pages/p0001.xhtml','xhtml','ok',2)")
        fid1 = c1.lastrowid
        c2 = conn.execute("INSERT INTO files(path,kind,status,block_count) VALUES('pages/p0002.xhtml','xhtml','ok',1)")
        fid2 = c2.lastrowid
        conn.execute("INSERT INTO blocks(file_id,path,kind,text,seq) VALUES(?,?,?,?,0)", (fid1, "page/p1", "elem", "First page text"))
        conn.execute("INSERT INTO blocks(file_id,path,kind,img_path,text,seq) VALUES(?,?,?,?,?,1)",
                     (fid1, "page/img1", "img", "images/p0000_i0.jpeg", ""))
        conn.execute("INSERT INTO blocks(file_id,path,kind,text,seq) VALUES(?,?,?,?,0)", (fid2, "page/p1", "elem", "Second page"))
        conn.commit()
        conn.close()
        self.fid1, self.fid2 = fid1, fid2

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_and_verify(self):
        out = self.pdir / "output" / "t.epub"
        blocks = {
            self.fid1: [
                {"kind": "elem", "text": "First page text", "translation": "第一页文字"},
                {"kind": "img", "img_path": "images/p0000_i0.jpeg", "translation": "插图说明"},
            ],
            self.fid2: [{"kind": "elem", "text": "Second page"}],
        }
        res = build_epub_from_dir(self.pdir, blocks, "zh-CN", "en", out, "测试书")
        self.assertTrue(res.ok, res.summary)
        self.assertTrue(res.mimetype_ok)
        self.assertEqual(res.xhtml_failed, [])
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            self.assertIn("mimetype", names)
            self.assertIn("text/p0000.xhtml", names)
            self.assertIn("text/p0001.xhtml", names)
            self.assertIn("images/p0000_i0.jpeg", names)
            self.assertIn("content.opf", names)
            self.assertIn("toc.ncx", names)
            self.assertIn("nav.xhtml", names)
            # 图下译文
            p1 = z.read("text/p0000.xhtml").decode("utf-8")
            self.assertIn("第一页文字", p1)
            self.assertIn("插图说明", p1)
            self.assertIn('<img src="../images/p0000_i0.jpeg"', p1)
            # 未译页保留原文
            p2 = z.read("text/p0001.xhtml").decode("utf-8")
            self.assertIn("Second page", p2)
            # 图片字节一致
            self.assertEqual(z.read("images/p0000_i0.jpeg"), self.pic)
            # mimetype 合规
            self.assertEqual(z.read("mimetype"), b"application/epub+zip")

    def test_missing_source_image(self):
        out = self.pdir / "output" / "t2.epub"
        blocks = {self.fid1: [{"kind": "img", "img_path": "images/nonexistent.jpg", "translation": "x"}]}
        res = build_epub_from_dir(self.pdir, blocks, "zh-CN", "en", out, "t")
        # 源缺失 → 记录但整体不崩
        self.assertTrue(any("源缺失" in m for m in res.hash_mismatch))


if __name__ == "__main__":
    unittest.main()
