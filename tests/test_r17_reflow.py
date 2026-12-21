"""Geometry and extraction regressions for mixed-font, compact table rows."""
import sys
import unittest
from pathlib import Path

import pymupdf as pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import reflow


class ReflowTests(unittest.TestCase):
    def setUp(self):
        self.source = pdf.open()
        self.target = pdf.open()
        self.addCleanup(self.source.close)
        self.addCleanup(self.target.close)
        for d in (self.source, self.target):
            p = d.new_page(width=320, height=240)
            p.insert_font(fontname='helv')
            p.insert_font(fontname='hebo')

    def draw(self, doc, items):
        data = ''.join(f'q 0 g 0 G BT /{font} {size} Tf {x} {240-y} TD ({text}) Tj ET Q\n'
                       for text, x, y, size, font in items)
        ref = doc.get_new_xref()
        doc.update_object(ref, '<<>>')
        doc.update_stream(ref, data.encode())
        doc[0].set_contents(ref)

    def test_table_gutter_is_not_heading_space(self):
        self.draw(self.source, [('Foo + Bar', 32, 80, 9, 'hebo'), ('123.45', 166, 80, 9, 'helv')])
        edge = 32 + pdf.get_text_length('Foo', 'hebo', 9)
        self.draw(self.target, [('Foo', 32, 80, 9, 'hebo'), ('+', edge, 80, 9, 'helv'),
                                ('Bar', edge + 6, 80, 9, 'hebo'), ('123.45', 166, 80, 9, 'helv')])
        before = self.target[0].read_contents()
        self.assertEqual(reflow._restore_runin_heading_gaps(self.source[0], self.target[0]), 0)
        self.assertEqual(before, self.target[0].read_contents())

    def decimal(self, source='7.3', right='3', extra=()):
        self.draw(self.source, [(source, 30, 80, 10, 'helv')])
        self.draw(self.target, [('7', 35, 78, 8, 'helv'), (right, 41.672, 78, 8, 'helv'),
                                ('K', 46.12, 78, 8, 'helv'), ('.', 35.56, 80, 10, 'helv'), *extra])
        return reflow._rejoin_decimal_points(self.source[0], self.target[0])

    def test_detached_point_restores_copy_order_and_baseline(self):
        self.assertEqual(self.decimal(), 1)
        self.assertIn('7.3K', self.target[0].get_text())
        gs = reflow._glyphs(self.target[0])
        self.assertEqual(''.join(g['char'] for g in gs), '7.3K')
        self.assertAlmostEqual(gs[1]['y'], gs[0]['y'], places=3)
        self.assertAlmostEqual(gs[1]['x'], gs[0]['right'], places=2)
        self.assertEqual(reflow._rejoin_decimal_points(self.source[0], self.target[0]), 0)

    def test_no_matching_source_decimal(self):
        self.assertEqual(self.decimal(source='7:3'), 0)

    def test_different_target_digits(self):
        self.assertEqual(self.decimal(right='8'), 0)

    def test_duplicate_point_is_ambiguous(self):
        self.assertEqual(self.decimal(extra=[('.', 35.56, 80, 10, 'helv')]), 0)

    def test_correct_decimal_remains_byte_identical(self):
        self.draw(self.source, [('7.3', 30, 80, 10, 'helv')])
        self.draw(self.target, [('7', 30, 80, 10, 'helv'), ('.', 35.56, 80, 10, 'helv'),
                                ('3', 38.34, 80, 10, 'helv')])
        before = self.target[0].read_contents()
        self.assertEqual(reflow._rejoin_decimal_points(self.source[0], self.target[0]), 0)
        self.assertEqual(self.target[0].read_contents(), before)

    def test_no_point_synthesized_when_missing(self):
        self.draw(self.source, [('7.3', 30, 80, 10, 'helv')])
        self.draw(self.target, [('7', 35, 78, 8, 'helv'), ('3', 41.672, 78, 8, 'helv')])
        self.assertEqual(reflow._rejoin_decimal_points(self.source[0], self.target[0]), 0)

    def test_detached_point_does_not_cross_graphics_state_change(self):
        self.draw(self.source, [('7.3', 30, 80, 10, 'helv')])
        self.draw(self.target, [('7', 35, 78, 8, 'helv'), ('3', 41.672, 78, 8, 'helv'),
                                ('.', 35.56, 80, 10, 'helv')])
        page = self.target[0]
        data = page.read_contents().replace(b'(3) Tj ET Q', b'(3) Tj ET Q q 0 0 1 1 re f Q')
        self.target.update_stream(page.get_contents()[0], data)
        self.assertEqual(reflow._rejoin_decimal_points(self.source[0], page), 0)
        self.assertEqual(page.read_contents(), data)
