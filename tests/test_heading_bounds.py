"""Exercise section-prefix recovery using in-memory PDFs, without ONNX or translation."""
import sys
import unittest
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import heading_bounds as hb
import layout_fix as lf


def _box(left=81, kind='title', top=89, bottom=103, right=190):
    return tuple((32, float(v)) for v in (left, top, right, bottom)), .41, kind


class HeadingBoundsTests(unittest.TestCase):
    def page(self, number='2.3', gap=10, offset=0, size=10, font='helv', body='Clinical Results',
             hidden=False, text_font='helv'):
        doc = fitz.open()
        self.addCleanup(doc.close)
        p = doc.new_page()
        p.insert_text((70, 100+offset), number, fontsize=size, fontname=font, render_mode=3 if hidden else 0)
        end = 70 + fitz.get_text_length(number, fontname=font, fontsize=size)
        p.insert_text((end + gap, 100), body, fontsize=10, fontname=text_font)
        return p

    def test_separate_number_survives_existing_correct_then_recovers(self):
        p = self.page()
        self.assertEqual(['2.3', 'Clinical Results'], [l[4] for l in lf.page_lines(p)])
        initial = [_box()]
        corrected = lf.correct(initial, p.get_text('blocks'), lf.page_lines(p), glyphs=lf.page_glyphs(p))
        self.assertEqual(81, corrected[0][0][0][1])
        self.assertLess(hb.clean_boxes(p, corrected)[0][0][0][1], 70)

    def test_preserves_metadata_order_and_input(self):
        p = self.page()
        p.insert_text((14, 100), 'Elsewhere', fontsize=8)
        other = _box(12, 'plain text', right=60)
        original = [_box(), other]
        fixed = hb.clean_boxes(p, original)
        self.assertEqual([_box(), other], original)
        self.assertIs(other, fixed[1])
        self.assertEqual(_box()[1:], fixed[0][1:])
        self.assertEqual(_box()[0][1:], fixed[0][0][1:])
        self.assertEqual(32, fixed[0][0][0][0])
        self.assertTrue(69 <= fixed[0][0][0][1] <= 70)
        self.assertEqual(fixed, hb.clean_boxes(p, fixed))

    def test_other_sections_and_inline_runs(self):
        for num, gap, left in [('12', 6, 75), ('10.8.12', 9, 96), ('A.7', 10, 78),
                               ('3.1.', 3, 80), ('2.3', 10, 90)]:
            with self.subTest(num=num, left=left):
                p = self.page(num, gap)
                fixed = hb.clean_boxes(p, [_box(left)])
                self.assertLessEqual(fixed[0][0][0][1], 70)

    def test_alphanumeric_heading_not_a_numeric_cell_or_toc(self):
        self.assertLess(hb.clean_boxes(self.page(body='3D Models'), [_box()])[0][0][0][1], 70)
        for body in ('12 Results', 'Appendix . . . . 9'):
            self.assertEqual([_box()], hb.clean_boxes(self.page(body=body), [_box()]))

    def test_other_labels_clipped_body_and_rounding_are_not_repaired(self):
        p = self.page()
        for box in ([_box(kind=k) for k in ('plain text', 'table', 'figure_caption', 'isolate_formula')]
                    + [_box(69), _box(70.3), _box(98), _box(top=70), _box(bottom=96), _box(right=95)]):
            with self.subTest(box=box):
                self.assertEqual([box], hb.clean_boxes(p, [box]))
        p.set_rotation(90)
        self.assertEqual([_box()], hb.clean_boxes(p, [_box()]))

    def test_unrelated_prefixes(self):
        for num in ('(3.2)', '[18]', '1995', '1:2', 'v3.1', 'III', 'A.', '9', '3. 2', '4%', '3..5'):
            with self.subTest(num=num):
                self.assertEqual([_box()], hb.clean_boxes(self.page(num), [_box()]))

    def test_gutter_superscript_hidden_code_and_short_label(self):
        for args in [dict(gap=19), dict(gap=0), dict(offset=2), dict(size=9), dict(hidden=True),
                     dict(font='hebo'), dict(font='cour', text_font='cour'), dict(body='A')]:
            with self.subTest(args=args):
                self.assertEqual([_box()], hb.clean_boxes(self.page(**args), [_box()]))

    def test_conflicting_boxes_even_if_they_already_overlap_title(self):
        p = self.page()
        for kind in ('abandon', 'table', 'plain text', 'formula_caption', 'isolate_formula', 'title'):
            with self.subTest(kind=kind):
                boxes = [_box(), _box(66, kind, right=83)]
                self.assertEqual(boxes, hb.clean_boxes(p, boxes))

    def test_vertical_rule_or_extra_glyph_in_strip(self):
        p = self.page()
        p.draw_line((86, 85), (86, 109))
        self.assertEqual([_box()], hb.clean_boxes(p, [_box()]))
        p = self.page()
        p.insert_text((74, 113), 'X', fontsize=10)
        boxes = [_box(bottom=116)]
        self.assertEqual(boxes, hb.clean_boxes(p, boxes))


if __name__ == '__main__':
    unittest.main()
