"""Recovery must follow the source grid, not a preferred coding style."""
import ast
import sys
import unittest
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import code_spaces


def sample(survivors, *, witness=True, changed=False, extra='', spread=6, multiline=False):
    doc = fitz.open()
    page = doc.new_page(width=240, height=180)
    page.insert_font(fontname='cour')
    # One text object per glyph, as produced by the translation engine.
    def op(x, y, c):
        return f'BT/cour 10 Tf {x} {y} TD <{ord(c):02x}>Tj ET\n'
    first = 'if x:' if witness else 'def:'
    tail = 'y = 1' if changed else 'x+=1'
    if multiline:
        first, tail = 's = """', '#include "a.h"\n"""'
    stream = ''.join(op(10 + 6*i, 150, c) for i, c in enumerate(first))
    stream += ''.join(op(10 + spread*i, 136, ' ') for i in survivors)
    stream += extra
    stream += ''.join(op(46 + 6*i, 136, c) for i, c in enumerate(tail.splitlines()[0]))
    if multiline:
        stream += ''.join(op(10 + 6*i, 122, c) for i, c in enumerate(tail.splitlines()[1]))
    ref = doc.get_new_xref()
    doc.update_object(ref, '<<>>')
    doc.update_stream(ref, stream.encode('ascii'))
    page.set_contents(ref)
    return doc


class PartialGridTests(unittest.TestCase):
    def test_partial_and_empty_runs(self):
        for surviving in ((1, 2, 3, 4, 5), (0, 1, 3, 4, 5), (3, 4, 5), (), (0, 2, 4)):
            with self.subTest(surviving=surviving), sample(range(6)) as src, sample(surviving) as dst:
                before = dst[0].get_pixmap().samples
                self.assertNotEqual(src[0].get_text(), dst[0].get_text())
                self.assertGreater(code_spaces.restore(src[0], dst[0]), 0)
                self.assertEqual(dst[0].get_text(), src[0].get_text())
                self.assertEqual(dst[0].get_pixmap().samples, before)
                self.assertEqual(code_spaces.restore(src[0], dst[0]), 0)

    def test_no_guess_on_missing_evidence(self):
        for kw in [{'witness': False}, {'changed': True},
                   {'extra': 'BT/cour 10 Tf 16 136 TD <71>Tj ET\n'},
                   {'extra': 'BT/cour 10 Tf 46 136 TD <78>Tj ET\n'}]:
            with self.subTest(kw=kw), sample(range(6)) as src, sample((), **kw) as dst:
                before = dst[0].read_contents()
                self.assertEqual(code_spaces.restore(src[0], dst[0]), 0)
                self.assertEqual(dst[0].read_contents(), before)

    def test_non_grid_spaces_are_not_indentation(self):
        with sample(range(6), spread=5.5) as src, sample(()) as dst:
            self.assertEqual(code_spaces.restore(src[0], dst[0]), 0)

    def test_missing_space_can_change_a_valid_string_literal(self):
        with sample(range(6), multiline=True) as src, sample(range(1, 6), multiline=True) as dst:
            original = ast.dump(ast.parse(src[0].get_text()))
            self.assertNotEqual(ast.dump(ast.parse(dst[0].get_text())), original)
            self.assertEqual(code_spaces.restore(src[0], dst[0]), 1)
            self.assertEqual(ast.dump(ast.parse(dst[0].get_text())), original)


if __name__ == '__main__':
    unittest.main()
