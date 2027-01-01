"""Source geometry tests for standalone math hints. No model or API calls."""
import sys
import unittest
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import display_math as dm


def _box(rect, kind='plain text'):
    return tuple((32, float(v)) for v in rect), .96, kind


class Page:
    rect = fitz.Rect(0, 0, 600, 800)
    rotation = 0

    def __init__(self):
        self.spans = []
        self.paths = []
        self.log = []

    def put(self, text, x, y, font='MathItalic', size=10, flags=0):
        chars = []
        for ch in text:
            chars.append((ord(ch), 1, (x, y), (x, y - .8*size, x + size*.55, y + .2*size)))
            x += size*.55
        self.spans.append(dict(chars=chars, size=size, font=font, flags=flags))
        return self

    def get_texttrace(self):
        return self.spans

    def get_drawings(self):
        return self.paths

    def get_bboxlog(self):
        return self.log


class DisplayMathTests(unittest.TestCase):
    def test_numbered_derivation_split_before_height_check(self):
        p = Page()
        for i in range(5):
            y = 130 + i * 32
            p.put("u=v+wxyz", 110, y).put(f"({i+10})", 470, y, font="Times")
            p.put("abc", 130, y-7).put("xyz", 130, y+7)
        bands = list(dm._tagged_bands(list(dm._glyphs(p)), 10))
        self.assertEqual([len(band) for band in bands], [3] * 5)
        self.assertEqual(len(dm.protect(p, [])), 5)

    def test_missing_display_and_separate_caption(self):
        p = Page().put('By definition', 220, 76, 'Times').put('α=β+γ+δ', 250, 100)
        p.put('(3.1)', 350, 100, 'Times').put('where', 220, 123, 'Times')
        caption = _box((349, 91, 379, 103), 'formula_caption')
        source = [caption]
        result = dm.protect(p, source)
        self.assertEqual([caption], source)
        self.assertEqual([caption], result[:-1])
        self.assertEqual('isolate_formula', result[-1][2])
        self.assertTrue(all(tag == 64 for tag, v in result[-1][0]))
        self.assertLess(dm._rect(result[-1]).x1, 350)
        self.assertEqual(result, dm.protect(p, result))

    def test_nested_hint_consolidated_and_unrelated_hint_kept(self):
        p = Page().put('α=β+γ+δ', 250, 100).put('2', 280, 94, 'Times', 7)
        old = _box((250, 92, 289, 102), 'isolate_formula')
        inside = _box((251, 93, 265, 99), 'formula')
        outside = _box((51, 200, 60, 211), 'formula')
        result = dm.protect(p, [old, inside, outside])
        self.assertEqual(2, len(result))
        self.assertEqual(outside, result[1])
        self.assertTrue(dm._rect(result[0]).contains(dm._rect(old)))
        self.assertIn((282, 89), dm._rect(result[0]))

    def test_mask_or_vector_rule_needs_numerator_and_denominator(self):
        for kind in ('mask', 'vector', 'fill'):
            with self.subTest(kind=kind):
                p = Page().put('α=', 100, 100).put('βγ', 123, 91).put('δθ', 123, 106)
                if kind == 'vector':
                    p.paths.append(dict(type='s', rect=(122, 95, 137, 95)))
                else:
                    p.log.append(('fill-imgmask' if kind == 'mask' else 'fill-path', (122, 95, 137, 95.3)))
                result = dm.protect(p, [])
                self.assertEqual(1, len(result))
                self.assertIn((136, 95), dm._rect(result[0]))
                p.log = [('fill-imgmask', (122, 82, 137, 82.3))]
                p.paths.clear()
                self.assertEqual([], dm.protect(p, []))

    def test_preexisting_caption_edge_overlap_does_not_consume_tag(self):
        p = Page().put('α=β+γ+δ', 250, 100).put('(2)', 289, 110, 'Times')
        display = _box((249, 91, 290, 103), 'isolate_formula')
        tag = _box((288, 102, 306, 112), 'isolate_formula')
        nested = _box((258, 93, 266, 101), 'formula')
        result = dm.protect(p, [display, tag, nested])
        self.assertIn(tag, result)
        self.assertNotIn(nested, result)
        self.assertEqual(len(result), 2)
        self.assertEqual(dm._rect(display) & dm._rect(tag), dm._rect(result[0]) & dm._rect(tag))

    def test_columns_stay_separate(self):
        p = Page()
        for y in (80, 101, 126, 180, 205, 227):
            for x in (50, 320):
                p.put('A paragraph with many ordinary text words', x, y, 'Times')
        p.put('α=β+γ+δ', 143, 150).put('other column', 320, 150, 'Times')
        result = dm.protect(p, [])
        self.assertEqual(1, len(result))
        self.assertLess(dm._rect(result[0]).x1, 300)

    def test_mixed_inline_text_and_short_prose(self):
        for prefix in ('where', 'if', 'then', '當', 'given that'):
            with self.subTest(prefix=prefix):
                p = Page().put(prefix, 50, 100, 'Times').put('α=β+γ+δ', 115, 100)
                self.assertEqual([], dm.protect(p, []))
        p = Page().put('is', 100, 89, 'Times').put('α=β+γ+δ', 100, 106)
        self.assertGreater(dm._rect(dm.protect(p, [])[0]).y0, 92)

    def test_conflicting_regions_left_alone(self):
        for kind in ('table', 'figure', 'title', 'abandon', 'plain text'):
            with self.subTest(kind=kind):
                p = Page().put('α=β+γ+δ', 200, 100)
                boxes = [_box((150, 70, 370, 120), kind)]
                self.assertEqual(boxes, dm.protect(p, boxes))

    def test_negative_code_and_numeric_rows(self):
        for text, font in [('a=b+c+d', 'Courier'), ('1:𝑗←𝑗+1', 'Times'), ('𝑗←𝑗+1;𝑘←2', 'Times'),
                           ('143 + 820 = 963', 'Times'), ('123 333 644 555', 'Times')]:
            with self.subTest(text=text):
                self.assertEqual([], dm.protect(Page().put(text, 200, 100, font), []))

    def test_rotation_and_missing_extraction(self):
        boxes = [_box((10, 10, 20, 20))]
        p = Page().put('α=β+γ+δ', 200, 100)
        p.rotation = 90
        self.assertEqual(boxes, dm.protect(p, boxes))
        self.assertEqual(boxes, dm.protect(object(), boxes))
        self.assertEqual(boxes, dm.protect(Page(), boxes))

    def test_genuine_pdf_trace_does_not_mutate_document(self):
        with fitz.open() as doc:
            p = doc.new_page()
            p.insert_text((100, 89), 'This is an ordinary paragraph with inline math a+b=c.')
            p.insert_text((130, 125), 'a=b+c+d', fontname='symb')
            stream = p.read_contents()
            dm.protect(p, [])
            self.assertEqual(stream, p.read_contents())


if __name__ == '__main__':
    unittest.main()
