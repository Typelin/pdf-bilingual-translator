from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import layout_fix  # noqa: E402
import reflow  # noqa: E402


class R14Fixes3Tests(unittest.TestCase):
    def test_glyphs_ignore_rotated_watermark(self):
        doc = pymupdf.open()
        pg = doc.new_page(width=612, height=792)
        pg.insert_text((60, 470), "Left column body text.", fontsize=10)
        pg.insert_text((32, 520), "arXiv:2612.99999v1 [cs.LG]", fontsize=20, rotate=90)
        gs = reflow._glyphs(pg)
        self.assertTrue(any(g["char"] == "L" for g in gs))
        self.assertFalse(any(g["size"] >= 18 for g in gs))
        doc.close()

    def test_shifts_do_not_cross_narrow_two_column_gutter_with_watermark(self):
        # Reproduce ax03 p1: 20pt vertical arXiv watermark + 12pt two-column gutter (300 -> 312).
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((32, 560), "arXiv:2612.18528v1 [q-bio.GN]", fontsize=20, rotate=90)
        for i in range(4):
            y = 460 + i * 12
            sp.insert_text((49, y), "left column context words " * 2, fontsize=9)
            sp.insert_text((312, y), "right column body words here", fontsize=9)
        tgt = pymupdf.open()
        tp = tgt.new_page(width=612, height=792)
        font = pymupdf.Font("china-t")
        tp.insert_font(fontname="F0", fontbuffer=font.buffer)
        for i in range(4):
            y = 460 + i * 12
            tp.insert_text((49, y), "左欄內容測試資料甲乙", fontname="F0", fontsize=9.5)
            tp.insert_text((312, y), "右欄內容既有的計算工具", fontname="F0", fontsize=9.5)
        self.assertEqual(reflow._shifts(sp, tp), [])
        src.close()
        tgt.close()

    def test_same_line_collisions_skip_math_and_source_parity(self):
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((330, 580), "x", fontsize=10, fontname="tiit")
        sp.insert_text((365, 580), "L", fontsize=10, fontname="tiit")
        sp.insert_text((390, 580), "= x1", fontsize=10, fontname="tiro")
        tgt = pymupdf.open()
        tp = tgt.new_page(width=612, height=792)
        tp.insert_text((330, 580), "x", fontsize=10, fontname="tiit")
        tp.insert_text((365, 580), "L", fontsize=10, fontname="tiit")
        tp.insert_text((390, 580), "= x1", fontsize=10, fontname="tiro")
        data = tp.read_contents()
        updated, edits = reflow._fix_same_line_collisions(data, tp, sp)
        self.assertEqual(edits, 0)
        self.assertEqual(updated, data)
        # Also verify standalone ASCII math gap without source_page is untouched for 1-letter left.
        tp2 = tgt.new_page(width=612, height=792)
        tp2.insert_text((100, 100), "b", fontsize=10)
        tp2.insert_text((125, 100), "s", fontsize=10)
        _, edits2 = reflow._fix_same_line_collisions(tp2.read_contents(), tp2)
        self.assertEqual(edits2, 0)
        src.close()
        tgt.close()

    def test_protect_inverted_badges_splits_merged_heading(self):
        doc = pymupdf.open()
        pg = doc.new_page(width=612, height=792)
        pg.draw_rect(pymupdf.Rect(36, 444, 72, 456), fill=(0, 0, 0), color=None)
        pg.insert_text((40, 453), "Part II", fontsize=10, color=(1, 1, 1))
        pg.insert_text((86, 453), "Certification", fontsize=10, color=(0, 0, 0))
        merged = (
            ((64, 36.0), (64, 442.0), (64, 150.0), (64, 457.0)),
            0.99,
            "plain text",
        )
        plines = layout_fix.page_lines(pg)
        out = layout_fix._protect_inverted_badges(pg, [merged], plines)
        labels = [b[2] for b in out]
        self.assertIn("isolate_formula", labels)
        self.assertIn("plain text", labels)
        iso = [b for b in out if b[2] == "isolate_formula"][0]
        txt = [b for b in out if b[2] == "plain text"][0]
        self.assertLessEqual(iso[0][2][1], 73.0)
        self.assertGreaterEqual(txt[0][0][1], 74.0)
        doc.close()


if __name__ == "__main__":
    unittest.main()
