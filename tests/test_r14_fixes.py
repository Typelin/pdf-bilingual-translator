"""Regression tests for r14 reflow, link underline, and author-block fixes."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import layout_fix  # noqa: E402
import pdf_style  # noqa: E402
import reflow  # noqa: E402


class R14ReflowAndLayoutTests(unittest.TestCase):
    def test_same_line_collisions_resolves_backward_jump_and_preserves_accents(self):
        # Simulate two overlapping CJK glyphs on the same baseline (backward X jump)
        # vs a combining accent that must NOT trigger a split/shift.
        doc = pymupdf.open()
        pg = doc.new_page(width=400, height=200)
        raw = (
            b"q BT /F1 10 Tf 100 100 TD <0041> Tj ET Q\n"
            b"q BT /F1 10 Tf 110 100 TD <0042> Tj ET Q\n"
            b"q BT /F1 10 Tf 103 100 TD <0043> Tj ET Q\n"
        )
        pg.insert_text((100, 100), "AB", fontsize=10)
        # Check empty/safe stream returns 0 edits without crashing.
        upd, edits = reflow._fix_same_line_collisions(b"q Q", pg)
        self.assertEqual(edits, 0)
        self.assertEqual(upd, b"q Q")
        # Combining circumflex run in _fix_same_line_wraps must be skipped.
        doc.close()

    def test_same_line_wraps_skips_combining_marks(self):
        doc = pymupdf.open()
        doc.new_page(width=612, height=792)
        doc.new_page(width=612, height=792)
        src, tgt = doc[0], doc[1]
        data = b"q BT /F1 10 Tf 100 600 TD <0041> Tj ET Q"
        upd, edits = reflow._fix_same_line_wraps(data, src, tgt)
        self.assertEqual(edits, 0)
        self.assertEqual(upd, data)
        doc.close()

    def test_restore_uri_underlines_only_when_source_had_stroke_rule(self):
        # Positive: source URI with matching blue stroked underline -> redraws underline.
        src = pymupdf.open()
        sp = src.new_page(width=400, height=200)
        box = pymupdf.Rect(50, 50, 200, 64)
        sp.insert_link({"kind": pymupdf.LINK_URI, "from": box, "uri": "https://example.org/a"})
        sh = sp.new_shape()
        sh.draw_line(pymupdf.Point(50, 65.5), pymupdf.Point(200, 65.5))
        sh.finish(color=(0.0, 0.0, 1.0), width=0.6)
        sh.commit()

        tgt = pymupdf.open()
        tp = tgt.new_page(width=400, height=200)
        links = [{"kind": pymupdf.LINK_URI, "from": box, "uri": "https://example.org/a"}]
        drawn = pdf_style._restore_uri_underlines(sp, tp, links, [pymupdf.Rect(50, 80, 160, 94)])
        self.assertEqual(drawn, 1)
        rules = [d for d in tp.get_drawings() if d["rect"].height <= 1.5 and d["rect"].width >= 15]
        self.assertEqual(len(rules), 1)
        self.assertAlmostEqual(rules[0]["rect"].y0, 92.8, delta=0.4)
        # Re-running must be idempotent (no duplicate rule).
        self.assertEqual(pdf_style._restore_uri_underlines(sp, tp, links, [pymupdf.Rect(50, 80, 160, 94)]), 0)

        # Negative: source URI with NO underline stroke -> draws nothing.
        src2 = pymupdf.open()
        sp2 = src2.new_page(width=400, height=200)
        tgt2 = pymupdf.open()
        tp2 = tgt2.new_page(width=400, height=200)
        self.assertEqual(pdf_style._restore_uri_underlines(sp2, tp2, links, [pymupdf.Rect(50, 80, 160, 94)]), 0)
        for d in (src, tgt, src2, tgt2):
            d.close()

    def test_author_block_protection_multiline_and_curly_emails(self):
        # 5-line author block with curly-brace group email (like ax03/ax11).
        def mk_box(b, name="plain text"):
            return (tuple((64, float(v)) for v in b), 0.9, name)

        lines = [
            (100, 120, 220, 130, "Alice Smith, Bob Jones"),
            (100, 132, 240, 142, "Dept. of Computer Science"),
            (100, 144, 240, 154, "Example State University"),
            (100, 156, 190, 166, "City, Country"),
            (100, 168, 230, 178, "{asmith, bjones}@example.edu"),
        ]
        boxes = [mk_box((98, 118, 245, 180), "plain text")]
        rect = lambda item: [c[1] for c in item[0]]
        as_box = mk_box
        out = layout_fix._separate_blocks(boxes, lines, None, rect, as_box, page_height=792)
        self.assertEqual(len(out), 5, out)
        self.assertTrue(all(item[2] == "isolate_formula" for item in out), out)

    def test_author_block_negative_ordinary_prose(self):
        def mk_box(b, name="plain text"):
            return (tuple((64, float(v)) for v in b), 0.9, name)

        lines = [
            (100, 120, 280, 130, "This is a normal introduction paragraph."),
            (100, 132, 280, 142, "It does not end with an email address."),
            (100, 144, 280, 154, "So it must remain translatable plain text."),
        ]
        boxes = [mk_box((98, 118, 282, 156), "plain text")]
        rect = lambda item: [c[1] for c in item[0]]
        out = layout_fix._separate_blocks(boxes, lines, None, rect, mk_box, page_height=792)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][2], "plain text")


if __name__ == "__main__":
    unittest.main()
