"""Layout boundaries for mixed prose / display pages and multi-level tables."""
import sys
import unittest
from pathlib import Path
import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import display_math as dm
import layout_fix as lf


def box(rect, label='table'):
    return (tuple((64, float(v)) for v in rect), .97, label)


class PartialPage(unittest.TestCase):
    def test_supp03_real_section_heading_line_split(self):
        source = Path(__file__).resolve().parents[1] / '.qa/ab/runtime/r13_atomic41/library/30c1751b6545/original.pdf'
        # Frozen page_lines() rows also run on clean checkouts without the QA corpus.
        lines = [
            (317.9549865722656, 492.7129211425781, 329.4119567871094, 502.675537109375, '4.1'),
            (339.3745422363281, 492.7129211425781, 556.64892578125, 502.675537109375, 'Why Smoothed Prolongation Fails Near Singularities'),
            (317.9549865722656, 505.4005126953125, 561.7109375, 514.4205322265625, 'Smoothed-aggregation AMG [Vaněk et al. 1996] and intrinsic sur-'),
        ]
        bounds = (317.2039, 490.2204, 562.0204, 604.5082)
        original = [box(bounds, 'plain text')]

        def split(rows, boxes=original):
            return lf._split_leading_section_title(boxes, rows, lambda b: list(dm._rect(b)), box)

        result = split(lines)
        if source.is_file():
            with fitz.open(source) as doc:
                self.assertEqual(result, split(lf.page_lines(doc[2])))
        self.assertEqual(['title', 'plain text'], [item[2] for item in result])
        title, body = [dm._rect(item) for item in result]
        self.assertLessEqual(title.y1, body.y0)
        self.assertGreater(title.y1, max(l[3] for l in lines[:2]))
        self.assertGreater(lines[2][1] - body.y0, .24 * (lines[2][3] - lines[2][1]))
        self.assertTrue(body.contains(fitz.Rect(lines[2][:4])))
        self.assertEqual(result, split(lines, result))
        conflict = original + [box(lines[1][:4], 'table')]
        self.assertEqual(conflict, split(lines, conflict))

    def test_no_body_run_in_cells_and_lists_stay_intact(self):
        region = [box((10, 10, 280, 70), 'plain text')]
        marker = (10, 11, 24, 21, '2.3')
        title = (32, 11, 110, 21, 'Research results')
        body = (10, 24, 210, 33, 'Research continues here.')
        for rows in ([marker, title, (114, 11, 153, 21, 'continued')],
                     [marker, title, (10, 24, 210, 34, 'same size list')],
                     [marker, (90, 11, 180, 21, 'Another cell'), body],
                     [marker, (32, 11, 110, 21, 'Title .... 5'), body],
                     [(10, 11, 24, 21, '1.'), title, body],
                     [(10, 11, 260, 21, '2.3 Heading: Body starts here.'), body]):
            with self.subTest(rows=rows):
                self.assertEqual(region, lf._split_leading_section_title(
                    region, rows, lambda b: list(dm._rect(b)), box))

    def test_descenders_in_gap_above_display(self):
        old = [box((10, 53, 200, 80), 'isolate_formula')]
        expanded = fitz.Rect(10, 48, 200, 80)
        prefix = [dm._Glyph(ch, x, 46, 10, (x, 36, x+5, 46), False, False)
                  for x, ch in enumerate('varying', 12)]
        radical = dm._Glyph('√', 20, 51, 10, (20, 48, 25, 58), True, False)
        result = dm._clear_descenders(expanded, old, [[radical]], prefix+[radical], 10)
        self.assertAlmostEqual(49.8, result.y0)
        self.assertLess(result.y0, 53)
        self.assertEqual(expanded, dm._clear_descenders(expanded, old, [[radical]], prefix[:3], 10))
        self.assertEqual(expanded, dm._clear_descenders(expanded, [], [[radical]], prefix, 10))
        self.assertIsNone(dm._clear_descenders(expanded, old, [[radical._replace(box=(20,48,25,50))]], prefix, 10))

    def setUp(self):
        self.region = (0, 0, 225, 68)
        self.rules = [(0, y, 225) for y in (0, 24, 68)]
        self.words = [(3, 2, 40, 10, 'Method')]
        for x, name, quantity in ((52, 'Bird', '9K'), (110, 'Flower', '5M'), (168, 'Leaf', '3K')):
            self.words.extend([(x, 2, x+25, 10, name), (x+27, 2, x+42, 10, quantity),
                               (x, 13, x+12, 21, 'AV'), (x+32, 13, x+42, 21, 'SD')])
            for y in (26, 39, 52):
                self.words.extend([(x, y, x+24, y+7, '1.25'), (x+32, y, x+42, y+7, '4')])

    def test_preserve_both_header_rows_without_pinning_stub_or_body(self):
        pins = lf._metric_headers(self.region, self.words, self.rules)
        self.assertEqual(6, len(pins))
        self.assertTrue(all(x >= 52 and y2 <= 21 for x, y, x2, y2 in pins))
        lines = [(52, 2, 210, 10, 'Bird 9K Flower 5M Leaf 3K')] + self.words[3:5] + self.words[5:11]
        result = lf._pin_table_values([box(self.region)], lines, self.words, lambda b:list(dm._rect(b)), box, self.rules)
        self.assertEqual('table', result[0][2])
        self.assertEqual(6, sum(dm._rect(b).y1 <= 21 for b in result[1:]))
        self.assertEqual(6, sum(dm._rect(b).y0 >= 26 for b in result[1:]))

    def test_reject_inconsistent_metrics_text_body_or_non_sample_names(self):
        for index, text in [(3, 'N'), (5, 'longer'), (2, 'Rate'), (1, 'of')]:
            ws = list(self.words)
            ws[index] = (*ws[index][:4], text)
            self.assertEqual([], lf._metric_headers(self.region, ws, self.rules))
        self.assertEqual([], lf._metric_headers(self.region, self.words, self.rules[:2]))


if __name__ == '__main__':
    unittest.main()
