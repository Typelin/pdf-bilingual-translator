"""Regression tests for code, glyph order, captions and table boundaries."""
import ast
import sys
import unittest
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import code_spaces
import layout_fix as lf
import text_order
import text_color


def document(stream):
    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    page.insert_font(fontname="cour")
    ref = doc.get_new_xref()
    doc.update_object(ref, "<<>>")
    doc.update_stream(ref, stream.encode("ascii"))
    page.set_contents(ref)
    return doc


def sample(collapse, change=False):
    stream = ""
    for j, s in enumerate(["class Box:", "    def size(self):", "        return 2"]):
        n = len(s) - len(s.lstrip())
        if change and j == 2:
            s = s.replace("return", "yield ")
        if n:
            i = n - 1 if collapse else 0
            stream += f"BT /cour 10 Tf {12+i*6} {164-j*14} TD <{'20'*(n-i)}>Tj ET\n"
        stream += f"BT /cour 10 Tf {12+n*6} {164-j*14} TD ({s[n:]}) Tj ET\n"
    return document(stream)


class TextFidelity(unittest.TestCase):
    def test_measured_cursor_font_restores_leading_spaces(self):
        # TeXGyreCursor has neither the fixed-pitch flag nor a mono name, but
        # its measured glyph advances are fixed. The same case occurs in the
        # supp02 benchmark listing: one leading space survived, one did not.
        with sample(False) as original, sample(True) as converted:
            source = original[0]
            target = converted[0]
            measured = {source.get_texttrace()[0]["font"]}
            pending = code_spaces._missing_runs(source, target, measured)
            self.assertEqual(len(pending), 2)

    def test_subset_font_name_still_restores_spaces(self):
        # Embedded source fonts commonly add a subset prefix and encoding
        # suffix (for example ABCDEF+TeXGyreCursor-Regular-Identity-H).
        with sample(False) as original, sample(True) as converted:
            source, target = original[0], converted[0]
            measured = {span["font"] for span in source.get_texttrace()}
            subset_name = "ABCDEF+" + next(iter(measured)) + "-Identity-H"
            source.get_fonts = lambda *args, **kwargs: [(1, "cid", "Type0", subset_name, "F0", "Identity-H", 0)]
            self.assertEqual(code_spaces.restore(source, target), 2)
            self.assertEqual(code_spaces.restore(source, target), 0)

    def test_nested_code_recovered_and_idempotent(self):
        with sample(False) as original, sample(True) as converted:
            before = converted[0].get_pixmap().samples
            with self.assertRaises(IndentationError):
                ast.parse(converted[0].get_text())
            self.assertEqual(code_spaces.restore(original[0], converted[0]), 2)
            self.assertEqual(code_spaces.restore(original[0], converted[0]), 0)
            self.assertEqual(converted[0].get_text(), original[0].get_text())
            ast.parse(converted[0].get_text())
            self.assertEqual(before, converted[0].get_pixmap().samples)

    def test_changed_statement_is_not_guessed(self):
        with sample(False) as original, sample(True, True) as converted:
            self.assertEqual(code_spaces.restore(original[0], converted[0]), 1)

    def test_sort_interleaved_runs_across_text_objects(self):
        def state(size, x, y, show):
            return (f"q 1 0 0 1 0 0 cm 0 0 0 rg BT 0 Tr /cour {size} Tf "
                    f"1 0 0 1 {x} {y} Tm [{show}] TJ ET Q\n")
        # Bases at x=40 and 62, subscripts at x=46 and 68.
        data = (state(10, 51, 120, "(+)") + state(5, 46, 118, "(j) -3800 (k)")
                + state(10, 40, 120, "(A) -1600 (D)"))
        with document(data) as doc:
            before = doc[0].get_pixmap().samples
            self.assertGreater(text_order.reorder_page(doc, doc[0]), 0)
            result = "".join(chr(c[0]) for s in doc[0].get_texttrace() for c in s["chars"])
            self.assertEqual(result, "Aj+Dk")
            self.assertEqual(doc[0].get_pixmap().samples, before)
        with document(data.replace("Q\nq", "Q\n0 2 m 10 2 l S\nq")) as doc:
            self.assertEqual(text_order.reorder_page(doc, doc[0]), 0)

    def test_inline_map_reversible(self):
        source = b"3 beginbfchar <00FE> <002C> <0031> <0041> <0071> <4e00> endbfchar"
        intermediate = text_order._map_inline(source, b"00", b"E0")
        self.assertIn(b"<00FE> <E02C> <0031> <E041>", intermediate)
        self.assertEqual(text_order._map_inline(intermediate, b"E0", b"00"), source)

    def test_blue_citation_requires_number_label_and_proximity(self):
        def glyphs(s, y=32, color=False):
            return [dict(char=c, blue=color, size=10, y=y) for c in s]
        src = glyphs("Algorithm 23", color=True)
        for s, y, count in [("演算法\xa023", 40, 2), ("表 23", 40, 0),
                            ("演算法 23", 165, 0), ("演算法 23.4", 40, 0),
                            ("演算法23 和演算法23", 35, 0), ("23", 35, 0)]:
            mask = [False] * len(s)
            text_color._recover_numbered_refs(src, glyphs(s, y), mask)
            self.assertEqual(sum(mask), count, s)
        sec_src = glyphs("Section 8", color=True)
        for s, count in [("第\xa08\xa0節", 1), ("表 8", 0), ("第 8.1 節", 0)]:
            mask = [False] * len(s)
            text_color._recover_numbered_refs(sec_src, glyphs(s, 36), mask)
            self.assertEqual(sum(mask), count, s)
        step_src = glyphs("steps 1 and 2", color=True)
        for s, count in [("步驟\xa01\xa0與\xa02", 2), ("步驟 1 與 3", 0), ("1 與 2", 0)]:
            mask = [False] * len(s)
            text_color._recover_numbered_refs(step_src, glyphs(s, 36), mask)
            self.assertEqual(sum(mask), count, s)
        sec_blk = glyphs("Section 8", color=False)
        mask = [False] * 5
        text_color._recover_numbered_refs(sec_blk, glyphs("第\xa08\xa0節", 36), mask)
        self.assertEqual(sum(mask), 0)

    def test_duplicate_period_only_after_math_period(self):
        import legal_layout as ll
        G = ll.Glyph
        src = [G(0, 'B', 10, 50, 6, 10, 'LatinModernMath-Regular', (0, 0, 0)),
               G(1, '.', 16, 50, 3, 10, 'LatinModernMath-Regular', (0, 0, 0))]
        tgt_dup = [G(0, 'B', 10, 50, 6, 10, 'LatinModernMath-Regular', (0, 0, 0)),
                   G(1, '.', 16, 50, 3, 10, 'LatinModernMath-Regular', (0, 0, 0)),
                   G(2, ' ', 19, 50, 2, 10, 'Times-Roman', (0, 0, 0)),
                   G(3, '。', 21, 50, 10, 10, 'SourceHanSansTW', (0, 0, 0)),
                   G(4, '後', 31, 50, 10, 10, 'SourceHanSansTW', (0, 0, 0))]
        self.assertEqual(ll._duplicate_periods(src, tgt_dup), {3})
        tgt_prose = [G(0, 'x', 10, 50, 6, 10, 'Times-Roman', (0, 0, 0)),
                     G(1, '.', 16, 50, 3, 10, 'Times-Roman', (0, 0, 0)),
                     G(2, '。', 19, 50, 10, 10, 'SourceHanSansTW', (0, 0, 0))]
        self.assertEqual(ll._duplicate_periods(src, tgt_prose), set())
        tgt_ell = [G(0, '.', 13, 50, 3, 10, 'LatinModernMath-Regular', (0, 0, 0)),
                   G(1, '.', 16, 50, 3, 10, 'LatinModernMath-Regular', (0, 0, 0)),
                   G(2, '。', 19, 50, 10, 10, 'SourceHanSansTW', (0, 0, 0))]
        self.assertEqual(ll._duplicate_periods(src, tgt_ell), set())
        self.assertEqual(ll._duplicate_periods(tgt_dup[:4], tgt_dup), set())


class BlockFidelity(unittest.TestCase):
    def test_note_below_rule(self):
        box = (tuple((64, v) for v in [50, 119, 290, 134]), .9, "table_footnote")
        out = lf.correct([box], [], [(50, 120, 260, 133, "Caption")], [(50, 120, 300)])
        self.assertEqual(out[0][2], "plain text")
        self.assertGreater(out[0][0][1][1], 120)

    def test_multiline_cells_split_only_with_matching_row_anchors(self):
        rules = [(10, y, 240) for y in (20, 34, 123)]
        ws = [(x, 23, x+18, 30, "Title") for x in (12, 64, 99, 170)]
        box = (10, 20, 240, 123)
        for y in (37, 66, 95):
            ws.extend([(12, y, 38, y+8, "Label"), (64, y, 69, y+8, "2")])
            for x in (99, 170):
                ws += [(x, y + i*9, x+48, y+8+i*9, "Long text") for i in range(3)]
        cells = lf._ruled_cells(box, ws, rules, lambda *args: args)
        self.assertEqual(len(cells), 16)
        self.assertFalse(lf._ruled_cells(box, ws, rules[:-1], lambda *args: args))
        self.assertFalse(lf._ruled_cells(box, ws[:4]+ws[5:], rules, lambda *args: args))
