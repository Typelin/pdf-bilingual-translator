"""Independent CID shows and their single stroked fraction rule."""
from dataclasses import replace
import os
from pathlib import Path
import sys
import unittest

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import formula_groups as fg


def fixture():
    # Translated source geometry with different operands.
    row = [('1', 0, -1.44, 7, 3.5), ('6', 3.5, -1.44, 7, 3.5),
           ('5', 7, -3.981, 5, 3.4), ('4', 1, 5.95, 7, 3.98), ('𝑥', 4.98, 3.927, 5, 4.4)]
    runs = tuple(fg.Run(i, 'F', em, bytes((0, i)), c, 'XMath', 70+x, 80+y, 70+x+w,
                        em, (0., 0., 0.), False, ((0., 0., i),))
                 for i, (c, x, y, em, w) in enumerate(row, 1))
    left = replace(runs[0], font='Body', name='Serif', text='words (', x=35, right=69,
                   y=82.5, em=10, size=10)
    right = replace(left, x=81.8, right=118, text=') after')
    return left, runs, right


class InlineFraction(unittest.TestCase):
    def test_numerator_and_denominator_own_the_stroke(self):
        from formula_cid_fraction import aligned
        left, row, right = fixture()
        self.assertTrue(aligned(left, row, right, 70, 80, 10.8))
        for i, change in [(0, dict(font='Body')), (1, dict(raw=b'1')),
                          (2, dict(x=73)), (3, dict(y=79.2)), (4, dict(text='。')),
                          (4, dict(x=87)), (2, dict(color=(1., 0., 0.)))]:
            with self.subTest(i=i, change=change):
                new = list(row)
                new[i] = replace(new[i], **change)
                self.assertFalse(aligned(left, new, right, 70, 80, 10.8))
        self.assertFalse(aligned(left, row, replace(right, text='more'), 70, 80, 10.8))
        self.assertFalse(aligned(left, row, right, 70, 75, 10.8))
        self.assertFalse(aligned(left, row, right, 70, 80, 24))

    def test_generated_cid_stack_and_interfering_stroke(self):
        from unittest.mock import patch
        import re
        for extra in ('', '0.3 w 68 79 m 76 79 l S', '0.3 w 70 80 m 74.1 80 l S'):
            with self.subTest(extra=extra), fitz.open() as doc:
                p = doc.new_page(width=210, height=150)
                sans, roman = fitz.Font('helv'), fitz.Font('tiro')
                p.insert_font(fontname='Formula', fontbuffer=sans.buffer)
                p.insert_font(fontname='Body', fontbuffer=roman.buffer)
                data = f"""1 0 0 -1 0 150 cm
                    0 0 0 rg /Body 10 Tf BT 1 0 0 -1 66 82.5 Tm [<{roman.has_glyph(40):04x}>] TJ ET
                    q 1 0 0 1 70 80 cm
                    /Formula 7 Tf BT 1 0 0 -1 0 -1.44 Tm [<{sans.has_glyph(50):04x}>] TJ ET
                    BT 1 0 0 -1 0 5.94 Tm [<{sans.has_glyph(52):04x}>] TJ ET
                    /DeviceGray CS 0 SCN .48 w 0 J 0 j [] 0 d 4 M 0 0 m 4.1 0 l S Q
                    BT 1 0 0 -1 75 82.5 Tm [<{roman.has_glyph(41):04x}>] TJ ET {extra}""".encode()
                ref = doc.get_new_xref()
                doc.update_object(ref, '<<>>')
                doc.update_stream(ref, data)
                p.set_contents(ref)
                # Use built-in CFF for deterministic offline runs; only the
                # test's math font classifier changes, not geometry or glyphs.
                with patch.object(fg, '_MATH', re.compile('Nimbus ?Sans')):
                    groups = fg.prepare(p)
                if extra:
                    self.assertFalse(groups)
                    self.assertEqual(p.read_contents(), data)
                else:
                    group, = groups
                    self.assertEqual(''.join(r.text for r in group.runs), '24')
                    self.assertEqual(len(group.rules), 1)
                    self.assertFalse(p.get_drawings())
                    self.assertEqual(len([c for s in p.get_texttrace() for c in s['chars']]), 3)

    @unittest.skipUnless(os.environ.get('PDF_TEST_CID_FRACTION'), 'optional original PDF')
    def test_isolated_source_and_display_control(self):
        src = Path(os.environ['PDF_TEST_CID_FRACTION']).read_bytes()
        with fitz.open(stream=src, filetype='pdf') as doc:
            p = doc[7]
            data = p.read_contents()
            gs = fg.prepare(p)
            self.assertEqual(len(gs), 1)
            g, = gs
            self.assertEqual(''.join(r.text for r in g.runs), '1092𝑛')
            self.assertEqual(len(g.rules), 1)
            self.assertAlmostEqual(g.rules[0].length, 10.797, places=3)
            self.assertFalse(any(abs(d['rect'].width-10.797)<.01 for d in p.get_drawings()))
            self.assertEqual(sum(t[4] == g.key for t in p.get_fonts()), 1)
            self.assertEqual(fg.prepare(p), [])
            self.assertFalse(fg.prepare(doc[2]))
        for old, new in [(b'11.797 4.33 l', b'11.797 4.8 l'),
                         (b'0.48 w\n0 J', b'0.48 w\n1 J'),
                         (b'1 0 0 -1 8 0.349 Tm', b'1 0 0 -0.95 8 0.349 Tm'),
                         (b'1 4.33 m', b'1 3.1 m 11.797 3.1 l S 1 4.33 m'),
                         (b'1 4.33 m', b'1 4.33 m 11.797 4.33 l S 1 4.33 m')]:
            with self.subTest(change=new), fitz.open(stream=src, filetype='pdf') as doc:
                p = doc[7]
                self.assertIn(old, data)
                changed = data.replace(old, new)
                doc.update_stream(p.get_contents()[0], changed)
                self.assertFalse(fg.prepare(p))
                self.assertEqual(p.read_contents(), changed)
