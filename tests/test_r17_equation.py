"""Geometry regressions for same-baseline prose around inline mathematics."""
import sys
import unittest
from pathlib import Path

import pymupdf as pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import reflow


class SameLineWrapTests(unittest.TestCase):
    def setUp(self):
        self.src = pdf.open()
        self.tgt = pdf.open()
        self.addCleanup(self.src.close)
        self.addCleanup(self.tgt.close)
        self.src.new_page(width=320, height=240).insert_text(
            (70, 80), "Inline expression followed by prose on one line.", fontsize=10,
        )
        self.page = self.tgt.new_page(width=320, height=240)
        self.page.insert_font(fontname="china-ts")
        self.page.insert_font(fontname="helv")

    def draw(self, *glyphs):
        data = b"".join(
            f"q BT /{font} {size} Tf {x} {240 - y} TD <{encoded}> Tj ET Q\n".encode("ascii")
            for font, size, x, y, encoded in glyphs
        )
        ref = self.tgt.get_new_xref()
        self.tgt.update_object(ref, "<<>>")
        self.tgt.update_stream(ref, data)
        self.page.set_contents(ref)
        return data

    @staticmethod
    def han(ch, x):
        return ("china-ts", 10, x, 80, f"{ord(ch):04x}")

    def test_backward_space_after_inline_script_does_not_reflow_visible_text(self):
        data = self.draw(
            self.han("權", 70), ("helv", 10, 82, 80, "57"),
            ("helv", 7, 92, 76, "4b"),
            self.han("，", 102), self.han("其", 112), self.han("中", 122),
            self.han("\u00a0", 114), ("helv", 10, 135, 80, "4b"), self.han("為", 146),
        )
        self.assertEqual(reflow._fix_same_line_wraps(data, self.src[0], self.page), (data, 0))

    def test_genuine_backward_visible_overlap_still_reflows(self):
        data = self.draw(
            self.han("甲", 70), self.han("乙", 80), self.han("丙", 90),
            self.han("丁", 84), self.han("戊", 94),
        )
        updated, edits = reflow._fix_same_line_wraps(data, self.src[0], self.page)
        self.assertGreater(edits, 0)
        self.tgt.update_stream(self.page.get_contents()[0], updated)
        glyphs = reflow._glyphs(self.page)
        self.assertEqual("".join(g["char"] for g in glyphs), "甲乙丙丁戊")
        self.assertTrue(all(b["x"] >= a["right"] - 0.01 for a, b in zip(glyphs, glyphs[1:])))

    def test_nested_closing_marks_do_not_push_the_following_formula(self):
        self.page.insert_font(fontname='cour')
        data = self.draw(
            ('cour', 10, 30, 80, '53'), ('cour', 10, 36, 80, '5d'),
            self.han('）', 39), self.han('的', 49),
            ('helv', 10, 60, 80, '52'), ('helv', 7, 67.2, 76, '48'),
        )
        self.assertEqual(reflow._fix_inline_math_overlaps(data, self.page), (data, 0))

    def test_push_cannot_separate_a_later_base_from_an_adjacent_band_script(self):
        # An unrelated earlier baseline absorbs the superscript into another band.
        data = self.draw(
            ('helv', 10, 12, 73, '50'), ('helv', 10, 30, 80, '31'),
            ('helv', 7, 36, 79, '32'), self.han('甲', 37), self.han('乙', 47),
            ('helv', 10, 60, 80, '52'), ('helv', 7, 67.2, 76, '48'),
        )
        updated, _ = reflow._fix_inline_math_overlaps(data, self.page)
        self.tgt.update_stream(self.page.get_contents()[0], updated)
        x = {g['char']: g['x'] for g in reflow._glyphs(self.page)}
        self.assertAlmostEqual(x['H'] - x['R'], 7.2, places=3)
