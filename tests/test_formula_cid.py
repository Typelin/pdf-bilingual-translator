"""Source-independent regression tests for Word-style horizontal CID text."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import cid_hints
import formula_cid as cid
import formula_groups as fg
import formula_restore as restore
import text_order as order


def _font():
    # Ensure the marker really needs both bytes, even for a Latin letter.
    fb = FontBuilder(1000, isTTF=True)
    names = ['.notdef'] + [f'pad{i}' for i in range(256)] + ['Z', 'k']
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord('Z'): 'Z', ord('k'): 'k'})
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((350, 0))
    pen.lineTo((450, 650))
    pen.closePath()
    ink = pen.glyph()
    fb.setupGlyf({name: ink if name in ('Z', 'k') else TTGlyphPen(None).glyph()
                  for name in names})
    fb.setupHorizontalMetrics({name: (500, 50) for name in names})
    fb.setupHorizontalHeader(ascent=750, descent=-250)
    fb.setupNameTable({'familyName': 'Fixture', 'styleName': 'Italic',
                       'fullName': 'Fixture Italic', 'psName': 'Fixture-Italic'})
    fb.setupOS2(sTypoAscender=750, sTypoDescender=-250, usWinAscent=750,
                usWinDescent=250, fsSelection=1)
    fb.setupPost(italicAngle=-10)
    fb.font['head'].macStyle = 2
    data = BytesIO()
    fb.save(data)
    return data.getvalue()


def _fixture(*, inline=True, slope=0, identity=True, anonymous=True):
    doc = fitz.open()
    page = doc.new_page(width=140, height=100)
    font = page.insert_font(fontname='Arbitrary', fontbuffer=_font())
    child = int(re.search(r'\d+', doc.xref_get_key(font, 'DescendantFonts')[1])[0])
    if anonymous:
        for ref in (font, child):
            doc.xref_set_key(ref, 'BaseFont', '/CIDFont+Fixture')
    if identity:
        doc.xref_set_key(child, 'CIDToGIDMap', '/Identity')
    if inline:
        doc.xref_set_key(font, 'DescendantFonts', '['+doc.xref_object(child)+']')
    content = ('q .5 0 0 -.5 0 100 cm '
               'q 0 0 0 rg BT 0 Tr /Arbitrary 12 Tf 1 0 0 -1 50 103 Tm [<0102>] TJ ET Q '
               f'q 0 0 0 rg BT 0 Tr /Arbitrary 20 Tf 1 0 {slope} -1 40 100 Tm [<0101>] TJ ET Q Q')
    stream = doc.get_new_xref()
    doc.update_object(stream, '<<>>')
    doc.update_stream(stream, content.encode())
    page.set_contents(stream)
    return fitz.open(stream=doc.tobytes(), filetype='pdf')


class CIDGroups(unittest.TestCase):
    def test_identity_font_width_is_private_and_restores_original_code(self):
        for inline in (True, False):
            with self.subTest(inline=inline), _fixture(inline=inline) as doc:
                page = doc[0]
                font = page.get_fonts()[0][0]
                old = doc.xref_object(font)
                group, = fg.prepare(page)
                self.assertEqual(doc.xref_object(font), old)
                self.assertEqual([r.text for r in group.runs], ['Z', 'k'])
                self.assertEqual(group.anchor.raw, b'\x01\x01')
                self.assertAlmostEqual(group.width, 8, places=3)
                mark, = fg.read_runs(page, order.parse_ops(page.read_contents()))
                self.assertEqual((mark.font, mark.raw), (group.key, group.anchor.raw))
                ref = next(f[0] for f in page.get_fonts() if f[4] == group.key)
                child = int(re.search(r'\d+', doc.xref_get_key(ref, 'DescendantFonts')[1])[0])
                self.assertEqual(doc.xref_get_key(child, 'W')[1].replace(' ', ''), '[257[800]]')
                expanded = restore._expand(group, replace(mark, em=5, x=10, y=25), 100, 0)
                self.assertIn(b'10.000000 75.000000 Tm <0101> Tj', expanded)
                self.assertIn(b'12.500000 74.250000 Tm <0102> Tj', expanded)
                self.assertEqual(cid.prepare(page), [])

    def test_declines_slanted_unknown_and_non_identity_fonts(self):
        for kwargs in [dict(slope=.34), dict(identity=False), dict(anonymous=False)]:
            with self.subTest(kwargs=kwargs), _fixture(**kwargs) as doc:
                page = doc[0]
                # The ordinary render-guarded text-order pass may reorder two
                # independent shows even when packing is declined.
                before = page.get_pixmap().samples
                self.assertEqual(cid.prepare(page), [])
                self.assertEqual(page.get_pixmap().samples, before)
                self.assertFalse(any(f[4].startswith(fg.PREFIX) for f in page.get_fonts()))

    def test_nested_scripts_are_geometric_not_paint_order(self):
        def glyph(pos, text, x, y, em):
            return fg.Run(pos, 'Fi', em, b'\x01\x01', text, 'CIDFont+Fixture', x, y,
                          x+.5*em, em, (0, 0, 0), True, ((0, 0, 257),))
        runs = [glyph(0, ',', 19, 12, 5), glyph(1, 'z', 17, 13, 4),
                glyph(2, 'u', 24, 13, 4), glyph(3, 'A', 15, 12, 5),
                glyph(4, 'B', 21, 12, 5), glyph(5, 'q', 10, 10, 10)]
        group, = cid.groups(runs, {1, 2, 3, 4, 5})
        self.assertEqual(''.join(r.text for r in group.runs), 'qAz,Bu')
        self.assertEqual(group.anchor.pos, 5)

    def test_no_pair_for_ordinary_prose_or_unrelated_script(self):
        base = fg.Run(1, 'F', 10, b'\x00\x41', 'A', 'CIDFont+Test', 8, 40, 13,
                      10, (0, 0, 0), True)
        part = replace(base, pos=2, text='5', x=13, right=16, y=42, em=6)
        self.assertFalse(list(cid.groups([base, part], set())))
        for other in [replace(part, y=40), replace(part, x=17), replace(part, safe=False),
                      replace(part, em=10), replace(part, text='of')]:
            self.assertFalse(list(cid.groups([base, other], {1})))


class CIDHints(unittest.TestCase):
    @staticmethod
    def box(kind, x0, y0, x1, y1):
        return (tuple((64, float(v)) for v in (x0, y0, x1, y1)), .93, kind)

    @staticmethod
    def span(text, x, y=45, font='CIDFont+Fixture'):
        chars = []
        for ch in text:
            chars.append((ord(ch), 1, (x, y), (x, y-8, x+5, y+2)))
            x += 13 if ch == ' ' else 5
        return dict(font=font, size=10, type=0, dir=(1., 0.), chars=chars)

    @staticmethod
    def clean(boxes, *spans, rotation=0):
        page = SimpleNamespace(rotation=rotation, get_texttrace=lambda: spans)
        return cid_hints.clean_boxes(page, boxes)

    def test_justified_inline_reference_is_not_a_subfigure(self):
        prose = self.box('plain text', 2, 22, 180, 85)
        pin = self.box('isolate_formula', 37.5, 36, 58.5, 48)
        before = [prose, pin]
        citation = self.span('see (32) for', 10)
        self.assertEqual(self.clean(before, citation), [prose])
        self.assertEqual(before, [prose, pin])
        self.assertEqual(self.clean([pin], citation), [pin])
        self.assertEqual(self.clean(before, citation, rotation=90), before)
        self.assertEqual(self.clean(before, self.span('(32)', 38)), before)
        self.assertEqual(self.clean(before, self.span('see (32) for', 10, font='Serif')), before)
        self.assertEqual(self.clean(before, self.span('see (32)', 10), self.span(' for', 58)), before)
        self.assertEqual(self.clean(before, self.span('see (32) for', 10, y=55)), before)
        wide = self.box('isolate_formula', 20, 36, 84, 48)
        self.assertEqual(self.clean([prose, wide], citation), [prose, wide])

    def test_tagged_condition_never_absorbs_a_caption_or_prose(self):
        display = self.box('isolate_formula', 4, 33, 105, 49)
        tag = self.box('formula_caption', 150, 36, 168, 48)
        body = self.span(',', 100)
        condition = self.span('v\uf03c8,', 115)
        before = [display, tag]
        after = self.clean(before, body, condition)
        self.assertEqual(after, [self.box('isolate_formula', 4, 33, 138, 49), tag])
        self.assertEqual(self.clean(after, body, condition), after)
        self.assertEqual(self.clean([display], body, condition), [display])
        self.assertEqual(self.clean(before, condition), before)
        self.assertEqual(self.clean(before, body, self.span('note', 115)), before)
        self.assertEqual(self.clean(before, body, self.span('v>8,', 115, y=51)), before)
        other = self.box('plain text', 115, 35, 134, 48)
        self.assertEqual(self.clean(before+[other], body, condition), before+[other])


if __name__ == '__main__':
    unittest.main()
