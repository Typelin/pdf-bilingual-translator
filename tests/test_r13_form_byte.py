import os
from pathlib import Path
import sys
import unittest
import pymupdf as pdf
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import legal_layout as layout


@unittest.skipUnless(os.getenv('PDF_TEST_LINK_SRC') and os.getenv('PDF_TEST_LINK_OUT'), 'optional actual Forms')
class FormByte(unittest.TestCase):
    def test_single_byte_at_end_of_form_and_negative_examples(self):
        with pdf.open(os.environ['PDF_TEST_LINK_SRC']) as a, pdf.open(os.environ['PDF_TEST_LINK_OUT']) as b:
            s,t=a[7],b[7]
            shapes=list(layout._note_shapes(s,t))
            self.assertEqual(len(shapes),3)
            _,rect,si,ti=shapes[0]
            old=b.xref_stream(ti)
            self.assertIn(b'<0021>Tj',old)
            for broken in [old.replace(b'<0021>', token) for token in (b'<0022>', b'<2021>')]:
                self.assertIsNone(layout._form_text(s, t, si, ti, broken))
            # A valid single-byte <21> with an uncentered caption preserves <21> and centers the caption.
            recentered = layout._form_text(s, t, si, ti, old.replace(b'<0021>', b'<21>'))
            self.assertIsNotNone(recentered)
            self.assertIn(b'<21>Tj', recentered)
            self.assertNotIn(b'<0021>Tj', recentered)
            # Repaired output must clone the Form (I1 + I2), keep the shared xref untouched,
            # eliminate U+FFFD from both I1 uses, preserve all caption chars, and be idempotent.
            self.assertEqual(layout.repair_note_forms(s, t), 2)
            self.assertEqual(b.xref_stream(ti), old)
            new = b[7]
            self.assertEqual(layout.repair_note_forms(s, new), 0)
            self.assertEqual([g.ch for g in layout._glyphs(new) if g.ch in '!\ufffd' and g.x < 75], ['!', '!'])
            self.assertEqual([g.ch for g in layout._glyphs(new) if g.color == (1., 1., 1.) and layout._inside(g, rect)],
                             [g.ch for g in layout._glyphs(t) if g.color == (1., 1., 1.) and layout._inside(g, rect)])


class FormByteUnit(unittest.TestCase):
    def test_reversed_symbol_order_and_tip_centering_unit(self):
        # Verify source-stream parsers stay independent of caption/symbol paint order.
        caution = (b'0 g 0 3 36 36 re f 1 g 4 11 m 18 35 l 32 11 l f '
                   b'BT /F1 1 Tf 6.2 0 0 6.2 1.7 4.9 Tm (CAUTION)Tj '
                   b'/F2 1 Tf 22 0 0 22 14 13 Tm 0 g (!)Tj ET')
        items = layout._form_source_items(caution)
        self.assertEqual(len(items), 2)
        self.assertEqual((items[0][4], items[0][5]), (1, b'CAUTION'))
        self.assertEqual((items[1][4], items[1][5]), (0, b'!'))
        fills = layout._form_fills(caution)
        self.assertEqual(fills[0][0], 0)
        self.assertEqual(fills[1][0], 1)
        tip = (b'0 g 0 3 36 36 re f 1 g 33 21 m 33 29.28 26.28 36 18 36 c '
               b'9.72 36 3 29.28 3 21 c 3 12.72 9.72 6 18 6 c 26.28 6 33 12.72 33 21 c f '
               b'BT /F1 1 Tf 13 0 0 13 6.2 16.2 Tm 0 g (TIP)Tj ET')
        t_fills = layout._form_fills(tip)
        self.assertTrue(t_fills[1][2])
        self.assertEqual(t_fills[1][1], (3.0, 6.0, 33.0, 36.0))
        self.assertEqual(layout._pdf_literal_bytes(b'(+\\(s\\101)'), b'+(sA')
