"""A tall left bracket belongs to the diagram, not to the adjacent prose."""
import os
from pathlib import Path
import sys
import unittest

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import layout_fix as lf


def pins(lines):
    boxes = [((0, 0, 650, 790), .98, 'table')]
    data = lf._pin_table_values(boxes, lines, [], lambda b: b[0], lambda b, typ: (b, .99, typ))
    return [box for box, _, kind in data if kind == 'isolate_formula']


class TableCallouts(unittest.TestCase):
    def test_only_adjacent_stacked_prose_uses_bracket_center(self):
        mark = (104, 60, 113, 100, '[')
        nums = [(20, y, 34, y + 9, '123') for y in (110, 120, 130)]
        text = [(114, 68, 230, 81, 'A few examples of'), (114, 80, 232, 93, 'possible choices.')]
        def check(marker, rows):
            selected = pins([marker] + rows + nums)
            self.assertEqual(selected[-3:], [lf._pin(l) for l in nums])
            return selected[0]
        x0, y0, x1, y1 = check(mark, text)
        self.assertLess(x0, 108.5)
        self.assertGreater(x1, 108.5)
        self.assertLess(x1, 112)
        self.assertEqual((y0, y1), (68, 92))
        for marker, rows in [(mark, text[:1]), (mark, [(x+20,y,r,b,t) for x,y,r,b,t in text]),
                             (mark, text[:1]*2), (mark, [(*l[:4], '123') for l in text]),
                             ((*mark[:4], '1'), text), ((*mark[:4], '[1]'), text),
                             ((104, 69, 113, 82, '['), text), ((*mark[:4], ']'), text)]:
            self.assertEqual(check(marker, rows), lf._pin(marker))

    @unittest.skipUnless(os.getenv('PDF_TEST_CALLOUT'), 'optional source document')
    def test_two_row_callouts_do_not_claim_initials(self):
        with pymupdf.open(os.environ['PDF_TEST_CALLOUT']) as src:
            lines = lf.page_lines(src[3])
            selected = pins(lines)
            marks = [l for l in lines if l[4] == '[']
            self.assertEqual(len(marks), 4)
            for a, b, c, d, _ in marks:
                x, y = (a+c)/2, (b+d)/2
                owned = [box for box in selected if box[0] < x < box[2] and box[1] < y < box[3]]
                self.assertEqual(len(owned), 1)
                self.assertLess(owned[0][2], c - .15*(c-a))
