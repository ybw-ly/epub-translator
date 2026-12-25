# -*- coding: utf-8 -*-
"""PDF 导入器单元测试：行→段合并、页分类、垃圾字符检测。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.importers import pdf_importer as P


def _line(y0, y1, x0, text, size=12.0, width=100.0):
    box = (x0, y0, x0 + width, y1)
    return {"bbox": box, "spans": [{"size": size, "text": text, "bbox": box}]}


class TestMerge(unittest.TestCase):
    def test_simple_paragraph(self):
        lines = [
            _line(0, 14, 50, "First line"),
            _line(15, 29, 50, "second line"),      # 间隙 1 < 0.8*12=9.6 → 同段
        ]
        paras = P._merge_lines_to_paragraphs(lines)
        # 段内各行接成**一整行**（不再有 \n —— 那是源文印刷行，会在 epub 里变成 <br/>）
        self.assertEqual(paras, ["First line second line"])

    def test_gap_splits_paragraph(self):
        # 行距中位数靠前两行标定（1pt），第三行的 31pt 间隙远超阈值 → 新段
        lines = [
            _line(0, 14, 50, "Para one."),
            _line(15, 29, 50, "Stays together"),    # 行距 1 → 同段
            _line(30, 44, 50, "still same"),        # 行距 1 → 同段
            _line(90, 104, 50, "Para two."),        # 间隙 46 ≫ 1.6×中位行距(1) → 新段
        ]
        paras = P._merge_lines_to_paragraphs(lines)
        self.assertEqual(paras, ["Para one. Stays together still same", "Para two."])

    def test_indent_splits(self):
        lines = [
            _line(0, 14, 50, "Normal."),
            _line(15, 29, 90, "Indented"),          # x0 差 40 > 24 → 新段
        ]
        paras = P._merge_lines_to_paragraphs(lines)
        self.assertEqual(paras, ["Normal.", "Indented"])

    def test_size_change_splits(self):
        lines = [
            _line(0, 14, 50, "Body text.", size=12),
            _line(15, 29, 50, "Heading", size=18),  # 字号 +50% → 新段
        ]
        paras = P._merge_lines_to_paragraphs(lines)
        self.assertEqual(paras, ["Body text.", "Heading"])

    def test_sort_and_filter_empty(self):
        lines = [
            _line(15, 29, 50, "Second"),
            _line(0, 14, 50, "First"),
            {"bbox": (0, 0, 0, 0), "spans": [{"size": 12, "text": "   ", "bbox": (0, 0, 0, 0)}]},
        ]
        paras = P._merge_lines_to_paragraphs(lines)
        self.assertEqual(paras, ["First Second"])

    # ===== 2026-10-09 修的三个真实缺陷 =====

    def test_jittered_full_width_lines_not_fused(self):
        """扫描 PDF 行 y 抖动 ±4pt、行高 10pt：竖直重叠 60% 但两行都满宽。

        旧逻辑把它们当成「同一视觉行的两个框」并按 x 排序 → 文字被打乱。
        正确行为：各自成行，且保持原顺序。
        """
        lines = [
            _line(150.3, 160.3, 19.0, "Most of the chapten as sepa-", width=264),
            _line(146.3, 156.3, 18.0, "rate essays; but I offer", width=264),
        ]
        rows = P._rows(lines)
        self.assertEqual(len(rows), 2)          # 不得并成 1 行
        self.assertEqual([P._row_text(r) for r in rows],
                         ["Most of the chapten as sepa-", "rate essays; but I offer"])

    def test_same_row_side_by_side_still_merged(self):
        """真正的同排框（正文 + 页边页码）水平分开 → 仍应并成一行。"""
        lines = [
            _line(0, 14, 50, "Body line", width=120),
            _line(2, 16, 220, "52", width=20),
        ]
        rows = P._rows(lines)
        self.assertEqual(len(rows), 1)
        self.assertEqual(P._row_text(rows[0]), "Body line 52")

    def test_continuation_merged(self):
        """上一行没写完（无句末标点）且满行 + 下一段小写开头 → 并回同一段。"""
        lines = [
            _line(0, 14, 50, "the approach is really a common", width=264),
            _line(30, 44, 50, "approach, and whether the", width=264),
        ]
        paras = P._merge_lines_to_paragraphs(lines, page_h=500)
        self.assertEqual(len(paras), 1)
        self.assertIn("a common approach, and", paras[0])

    def test_continuation_not_merged_when_prev_short(self):
        """上一行不满行（页眉/居中标题）→ 不并进下一段。"""
        lines = [
            _line(10, 22, 100, "52 The Well Wrought Urn", width=120),
            _line(40, 54, 50, "same deity who presided over", width=264),
        ]
        paras = P._merge_lines_to_paragraphs(lines, page_h=500)
        self.assertEqual(len(paras), 2)

    def test_soft_hyphen_rejoined(self):
        """软连字符断词（sepa-\\xad / rate）应接回一个词。"""
        lines = [
            _line(0, 14, 50, "published as sepa­", width=264),
            _line(15, 29, 50, "rate essays; but I", width=264),
        ]
        paras = P._merge_lines_to_paragraphs(lines)
        self.assertIn("separate essays", paras[0])

    def test_header_zone_isolated(self):
        """页眉区（页高 6% 以内）的行自成一段，不并进正文。"""
        lines = [
            _line(10, 22, 50, "Ciaphas Cain", width=100),
            _line(40, 54, 50, "body text starts here", width=264),
        ]
        paras = P._merge_lines_to_paragraphs(lines, page_h=600)   # 页眉区 = 36
        self.assertEqual(len(paras), 2)
        self.assertEqual(paras[0], "Ciaphas Cain")

    def test_oversize_split_at_sentence_end(self):
        """超长段应在句末断开，而不是硬切在第 10 行（腰斩句子）。"""
        lines = []
        for i in range(12):
            t = "Line %d ends here." % i if i in (7, 11) else "Line %d continues" % i
            lines.append(_line(i * 15, i * 15 + 14, 50, t, width=264))
        paras = P._merge_lines_to_paragraphs(lines)
        self.assertTrue(paras[0].endswith("ends here."),
                        "首段应止于句末，实际: %r" % paras[0][-30:])


class TestPageClass(unittest.TestCase):
    def test_garbage_ratio(self):
        self.assertAlmostEqual(P._garbage_ratio("abc"), 0.0)
        # U+FFFD 替换符
        self.assertAlmostEqual(P._garbage_ratio("���abc"), 0.5)

    def test_page_number_re(self):
        import re
        self.assertTrue(P.PAGE_NO_RE.match("12"))
        self.assertTrue(P.PAGE_NO_RE.match("  7  "))
        self.assertFalse(P.PAGE_NO_RE.match("12a"))


class TestStripZakh(unittest.TestCase):
    def test_zakh_strip(self):
        from app.importers.azw3_importer import _strip_zakh
        head = b"CR!ZAKHCJ56QH3CK866B"  # 20 字节 ZAKH 标识
        zakh = head + b"\x00" * (60 - len(head)) + b"BOOKMOBI" + b"\x00\x00data"
        stripped = _strip_zakh(zakh)
        self.assertEqual(stripped[60:68], b"BOOKMOBI")
        self.assertEqual(stripped[:4], b"\x00\x00\x00\x00")

    def test_non_zakh_passthrough(self):
        from app.importers.azw3_importer import _strip_zakh
        normal = b"\x00" * 60 + b"BOOKMOBI" + b"rest"
        self.assertIs(_strip_zakh(normal), normal)


if __name__ == "__main__":
    unittest.main()
