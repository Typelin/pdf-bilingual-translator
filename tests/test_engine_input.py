"""Engine input preparation: per-page fonts and glyph reading order.

Run with runtime/venv/Scripts/python.exe -X utf8 tests/test_engine_input.py.
"""
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import pymupdf

import font_unshare
import text_order


def _shared_font_pdf(path: Path, pages: int = 3) -> None:
    """Pages whose /Resources all point at one font object (PyMuPDF reuses it)."""
    with pymupdf.open() as doc:
        for i in range(pages):
            doc.new_page().insert_text((72, 100), f"Page {i + 1} gyp text", fontname="tiro", fontsize=12)
        doc.save(path)


def _late_glyph_pdf(path: Path) -> None:
    """One line drawn as "a ... c", then the pen jumps back to draw "b" between them."""
    with pymupdf.open() as doc:
        doc.new_page().insert_text((10, 10), "x", fontname="helv", fontsize=12)
        doc.save(path)
    with pymupdf.open(path) as doc:
        page = doc[0]
        name = page.get_fonts()[0][4]
        stream = (f"BT /{name} 12 Tf 1 0 0 1 72 700 Tm (a) Tj 1 0 0 1 140 700 Tm (c) Tj "
                  f"1 0 0 1 100 700 Tm (b) Tj ET\n"
                  f"BT /{name} 12 Tf 1 0 0 1 72 650 Tm (next line) Tj ET").encode()
        doc.update_stream(page.get_contents()[0], stream)
        doc.saveIncr()


def _order_on_line(page, y: float) -> str:
    out = []
    for span in page.get_texttrace():
        for ch in span["chars"]:
            if abs(ch[2][1] - y) < 2 and ch[0] != 32:
                out.append(chr(ch[0]))
    return "".join(out)


class FontUnshareTests(unittest.TestCase):
    def test_each_page_gets_its_own_font_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "a.pdf", Path(tmp) / "out" / "a.pdf"
            _shared_font_pdf(src)
            with pymupdf.open(src) as doc:
                self.assertEqual(len({p.get_fonts()[0][0] for p in doc}), 1)
            result = font_unshare.engine_input(src, dst.parent)
            self.assertEqual(result, dst)
            with pymupdf.open(src) as a, pymupdf.open(dst) as b:
                self.assertEqual(len({p.get_fonts()[0][0] for p in b}), 3)
                for i in range(3):
                    self.assertEqual(a[i].get_text(), b[i].get_text())
                    self.assertEqual(a[i].get_pixmap(dpi=50).samples, b[i].get_pixmap(dpi=50).samples)

    def test_engine_parser_reads_descent_on_every_page(self):
        from babeldoc.rust_parser_service import parse_pdf_to_il

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "a.pdf"
            _shared_font_pdf(src)
            dst = font_unshare.engine_input(src, Path(tmp) / "out")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                pages = parse_pdf_to_il(dst, pages="1-3").page
            descents = [f.descent for p in pages for f in p.pdf_font]
            self.assertEqual(len(descents), 3)
            self.assertTrue(all(descents), descents)

    def test_inherited_resources_are_handled(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "a.pdf"
            _shared_font_pdf(src, pages=2)
            with pymupdf.open(src) as doc:
                res = doc.xref_get_key(doc[0].xref, "Resources")[1]
                root = doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0]
                doc.xref_set_key(int(root), "Resources", res)
                for page in doc:
                    doc.xref_set_key(page.xref, "Resources", "null")
                doc.save(Path(tmp) / "inh.pdf")
            dst = font_unshare.engine_input(Path(tmp) / "inh.pdf", Path(tmp) / "out")
            with pymupdf.open(dst) as doc:
                self.assertEqual(len({p.get_fonts()[0][0] for p in doc}), 2)
                self.assertIn("Page 2", doc[1].get_text())

    def test_unreadable_input_falls_back_to_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "broken.pdf"
            src.write_bytes(b"not a pdf")
            self.assertEqual(font_unshare.engine_input(src, Path(tmp) / "out"), src)
            self.assertFalse((Path(tmp) / "out" / "broken.pdf").exists())

    def test_inline_descendant_font_survives_the_copy(self):
        # Word exports Type0 fonts whose DescendantFonts array holds the CIDFont
        # dictionary itself, with references inside (Ordering, FontDescriptor).
        # The copy once took the first of those references for the descendant
        # and broke the font on every page but the first.
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "inline.pdf"
            with pymupdf.open() as doc:
                font = pymupdf.Font("cjk")
                for i in range(3):
                    page = doc.new_page()
                    page.insert_font(fontname="F1", fontbuffer=font.buffer)
                    page.insert_text((72, 100), f"Page {i + 1} 文字", fontname="F1", fontsize=12)
                xref = next(f[0] for f in doc[0].get_fonts() if f[2] == "Type0")
                kind, value = doc.xref_get_key(xref, "DescendantFonts")
                self.assertEqual(kind, "array")
                child = int(value.strip("[] ").split()[0])
                doc.xref_set_key(xref, "DescendantFonts", f"[{doc.xref_object(child, compressed=True)}]")
                doc.save(src)
            dst = font_unshare.engine_input(src, Path(tmp) / "out")
            self.assertNotEqual(dst, src)
            with pymupdf.open(src) as before, pymupdf.open(dst) as after:
                for a, b in zip(before, after):
                    self.assertEqual(a.get_text(), b.get_text())
                    self.assertTrue(all(f[1] != "n/a" for f in b.get_fonts()))

    def test_last_page_is_rewritten_and_prepared_copy_is_returned(self):
        # The preprocessing pass must not fall back to the original when the
        # last page is the one with late glyphs (a retained page handle once
        # made the reload raise and the whole document bypass preparation).
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "late_last.pdf"
            with pymupdf.open() as doc:
                for i in range(3):
                    doc.new_page().insert_text((72, 100), f"page {i}", fontname="helv", fontsize=12)
                doc.save(src)
            with pymupdf.open(src) as doc:
                page = doc[2]
                name = page.get_fonts()[0][4]
                doc.update_stream(page.get_contents()[0], (
                    f"BT /{name} 12 Tf 1 0 0 1 72 700 Tm (a) Tj 1 0 0 1 140 700 Tm (c) Tj "
                    f"1 0 0 1 100 700 Tm (b) Tj ET").encode())
                doc.saveIncr()
            dst = font_unshare.engine_input(src, Path(tmp) / "out")
            self.assertNotEqual(dst, src)
            self.assertEqual(dst, Path(tmp) / "out" / "late_last.pdf")
            with pymupdf.open(dst) as doc:
                self.assertEqual(_order_on_line(doc[2], doc[2].rect.height - 700), "abc")


class TextOrderTests(unittest.TestCase):
    def test_late_glyph_is_moved_into_line_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "late.pdf"
            _late_glyph_pdf(src)
            with pymupdf.open(src) as doc:
                page = doc[0]
                y = page.rect.height - 700
                self.assertEqual(_order_on_line(page, y), "acb")
                before = page.get_pixmap(dpi=72).samples
                self.assertEqual(text_order.reorder_page(doc, page), 1)
                page = doc[0]
                self.assertEqual(_order_on_line(page, y), "abc")
                self.assertEqual(_order_on_line(page, page.rect.height - 650), "nextline")
                self.assertEqual(page.get_pixmap(dpi=72).samples, before)

    def test_superscript_does_not_split_word_on_previous_line(self):
        def piece(word, x, y, size):
            glyphs = [text_order.Glyph(c.encode(), 0, x+i*5, y, size, ord(c),
                                       x+i*5, x+i*5+5) for i, c in enumerate(word)]
            return text_order.Piece(glyphs, (), (1, 0, 0, 1))

        pieces = [piece("algorithms", 80, 100, 12), piece("continue", 140, 100, 12),
                  piece("X", 95, 114, 12), piece("−1", 100, 108.7, 8), piece("()", 110, 114, 12)]
        items, _ = text_order._order(pieces)
        self.assertEqual("".join(chr(i.glyph.char) for i in items), "algorithmscontinueX−1()")

    def test_raised_glyph_drawn_back_keeps_order(self):
        # TeX draws a footnote mark or radical after moving back to a raised position.
        pieces = [text_order.Piece([text_order.Glyph(c.encode(), 0, x, y, s, ord(c), x, x + 5)], (), (1, 0, 0, 1))
                  for c, x, y, s in (("a", 72, 100, 10), ("b", 140, 100, 10), ("1", 80, 96, 7))]
        items, moved = text_order._order(pieces)
        self.assertEqual(moved, 0)
        self.assertEqual("".join(chr(i.glyph.char) for i in items), "ab1")

    def test_glyphs_drawn_before_line_start_are_put_in_line(self):
        # ")k" closing a formula is drawn first, then the sentence from the left margin.
        def piece(text, x, y=100.0, size=12.0):
            gs, pos = [], x
            for c in text:
                gs.append(text_order.Glyph(c.encode(), 0, pos, y, size, ord(c), pos, pos + 5))
                pos += 5
            return text_order.Piece(gs, (), (1, 0, 0, 1))
        pieces = [piece(")k", 181), piece("example, if v in (Z", 77), piece(", then", 192)]
        items, moved = text_order._order(pieces)
        self.assertEqual(moved, 2)
        self.assertEqual("".join(chr(i.glyph.char) for i in items), "example, if v in (Z)k, then")

    def test_ordered_page_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "ok.pdf"
            _shared_font_pdf(src, pages=1)
            with pymupdf.open(src) as doc:
                contents = doc.xref_get_key(doc[0].xref, "Contents")
                self.assertEqual(text_order.reorder_page(doc, doc[0]), 0)
                self.assertEqual(doc.xref_get_key(doc[0].xref, "Contents"), contents)

    def test_accent_follows_its_base_glyph(self):
        items = [text_order.Item(text_order.Glyph(c.encode(), 0, x, 100, 10, ord(c), x, x + 6), (), (1, 0, 0, 1), True)
                 for c, x in (("w", 10), ("=", 20))]
        run = text_order.Run(100, 10, items)
        hat = text_order.Glyph(b"^", 0, 16.5, 100, 10, 0x302, 16.5, 16.5)
        text_order._insert(run, [text_order.Item(hat, (), (1, 0, 0, 1), False)])
        self.assertEqual([chr(i.glyph.char) for i in run.items], ["w", "\u0302", "="])

    def test_script_group_is_not_split(self):
        def g(c, x, y):
            return text_order.Item(text_order.Glyph(c.encode(), 0, x, y, 8, ord(c), x, x + 4), (), (1, 0, 0, 1), True)
        # Z, then superscript 256 drawn first; the subscript q comes later at the same x as "2".
        run = text_order.Run(100, 12, [g("Z", 0, 100), g("2", 8, 95), g("5", 12, 95), g("6", 16, 95), g(")", 21, 100)])
        text_order._insert(run, [g("q", 8, 103)])
        self.assertEqual("".join(chr(i.glyph.char) for i in run.items), "Z256q)")

    def test_spacing_accent_moves_after_overprinted_base(self):
        state = ("R15", 10.0, {}, {})
        def item(ch, x, y, char=None, x1=None):
            g = text_order.Glyph(ch.encode(), 0, x, y, 10, char or ord(ch), x, x1 or x + 5)
            return text_order.Item(g, state, (1, 0, 0, 1), False)
        hat = item("^", 20, 97, 0x02c6, 25)
        beta = item("b", 19, 100, ord("b"), 26)
        comma = item(",", 27, 100)
        run = text_order.Run(100, 10, [hat, beta, comma])
        self.assertEqual(text_order._attach_spacing_accents([run]), 1)
        self.assertEqual(run.items, [beta, hat, comma])

    def test_spacing_accent_moves_from_neighbouring_run(self):
        state = ("R15", 10.0, {}, {})
        def item(ch, x, y, char=None, x1=None):
            g = text_order.Glyph(ch.encode(), 0, x, y, 10, char or ord(ch), x, x1 or x + 5)
            return text_order.Item(g, state, (1, 0, 0, 1), False)
        # A producer may emit the raised circumflex in a separate BT/TJ piece
        # with no whitespace glyph. It must still follow the beta in the
        # engine input sequence.
        accent_run = text_order.Run(97, 10, [item("^", 20, 97, 0x02c6, 25)])
        base_run = text_order.Run(100, 10, [item("b", 19, 100, ord("b"), 26), item(",", 27, 100)])
        self.assertEqual(text_order._attach_cross_run_spacing_accents([accent_run, base_run]), 1)
        self.assertEqual(accent_run.items, [])
        self.assertEqual([chr(i.glyph.char) for i in base_run.items], ["b", "\u02c6", ","])


def _overbar_pdf(path: Path, text: str = "dk", extra: float = 0.0) -> None:
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=200)
        page.insert_text((72, 100), text, fontname="helv", fontsize=12)
        chars = [c for s in page.get_texttrace() for c in s["chars"] if c[0] != 32]
        left = chars[0][2][0]
        right = max(c[3][2] for c in chars)
        y = 100 - 0.58 * 12
        page.draw_line(pymupdf.Point(left, y), pymupdf.Point(right + extra, y), color=(0, 0, 0), width=0.5)
        doc.save(path)


class OverbarTests(unittest.TestCase):
    def test_overbar_is_detected_and_nudged(self):
        import overbars
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "bar.pdf"
            _overbar_pdf(src)
            with pymupdf.open(src) as doc:
                bars = overbars.overbars(doc[0])
                self.assertEqual([("".join(c[0] for c in under)) for _, under in bars], ["dk"])
                boxes = overbars.formula_boxes(doc[0])
                self.assertEqual(len(boxes), 1)
                self.assertEqual(boxes[0][2], "formula")
                before = text_order._render(doc[0])
                self.assertEqual(overbars.nudge_overbars(doc), 1)
                self.assertEqual(len(overbars.overbars(doc[0])), 1)
                self.assertLessEqual(text_order._differs(before, text_order._render(doc[0])), 12)

    def test_numeric_underline_and_longer_line_are_not_overbars(self):
        import overbars
        with tempfile.TemporaryDirectory() as tmp:
            numbers, wide = Path(tmp) / "numbers.pdf", Path(tmp) / "wide.pdf"
            _overbar_pdf(numbers, "20.0084")
            _overbar_pdf(wide, "dk", extra=5.0)
            with pymupdf.open(numbers) as doc:
                self.assertEqual(overbars.overbars(doc[0]), [])
            with pymupdf.open(wide) as doc:
                self.assertEqual(overbars.overbars(doc[0]), [])


class ScriptJoinTests(unittest.TestCase):
    @staticmethod
    def _chars(text_parts):
        out = []
        for text, x, y, size, math, width in text_parts:
            out.append({"text": text, "x": x, "y": y, "left": x, "top": y - size, "right": x + width,
                        "bottom": y + 2, "size": size, "math": math, "cid_italic": False})
        return out

    def test_anonymous_italic_subscripts_follow_only_their_own_variables(self):
        import script_join
        from unittest.mock import patch
        chars = self._chars([("Y", 10, 30, 10, False, 6), ("i", 16, 32, 5, False, 2),
                             ("+", 21, 30, 10, False, 6), ("Z", 31, 30, 10, False, 6),
                             ("j", 37, 32, 5, False, 2)])
        for c in chars:
            c["cid_italic"] = c["text"] != "+"
        with patch.object(script_join, "_chars", return_value=chars):
            self.assertEqual(["".join(c["text"] for c in g) for g in script_join.groups(None)],
                             ["Yi", "Zj"])

    def test_plain_base_and_adjacent_math_script_form_one_unit(self):
        import script_join
        from unittest.mock import patch
        fake = self._chars([("N", 100, 100, 12, False, 7.3), ("T", 107.3, 100, 12, False, 7.3),
                            ("T", 114.6, 100, 12, False, 7.3), ("−", 121.9, 94.7, 8.4, True, 5.5),
                            ("1", 127.4, 94.7, 8.4, True, 5.5), ("(", 132.9, 100, 12, True, 4.0)])
        with patch.object(script_join, "_chars", return_value=fake):
            groups = script_join.groups(None)
            self.assertEqual(["".join(c["text"] for c in g) for g in groups], ["NTT−1"])
            self.assertEqual(len(script_join.formula_boxes(None)), 1)

    def test_footnote_marker_math_base_and_detached_script_are_left_alone(self):
        import script_join
        from unittest.mock import patch
        cases = [
            self._chars([("p", 100, 100, 12, False, 6.0), ("1", 106, 94.7, 8.4, False, 4.0)]),
            self._chars([("x", 100, 100, 12, True, 6.0), ("2", 106, 94.7, 8.4, True, 4.0)]),
            self._chars([("N", 100, 100, 12, False, 7.0), ("−", 112.0, 94.7, 8.4, True, 5.0)]),
        ]
        for fake in cases:
            with patch.object(script_join, "_chars", return_value=fake):
                self.assertEqual(script_join.groups(None), [], fake)


class NumberedListSplitTests(unittest.TestCase):
    def test_lower_roman_sublist_splits_into_individually_positioned_items(self):
        import layout_fix
        box = (116.2, 241.7, 447.7, 320.0)
        boxes = [(tuple((64, v) for v in box), 0.522, "plain text")]
        lines = [
            (412.0, 239.6, 416.1, 247.6, "$"),
            (121.8, 240.6, 444.8, 258.1, "i. Generate an array of 32 random bytes"),
            (119.1, 261.2, 383.0, 278.7, "ii. Perform"),
            (116.4, 282.4, 364.1, 299.9, "iii. Perform"),
            (117.4, 304.3, 252.6, 320.8, "iv. Reject unless"),
        ]
        rect = lambda item: [c[1] for c in item[0]]
        as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), 1.0, name)
        out = layout_fix._split_numbered_items(boxes, lines, rect, as_box)
        self.assertEqual(len(out), 4)
        rects = [rect(b) for b in out]
        self.assertEqual({r[0] for r in rects}, {116.4})
        self.assertLessEqual(rects[0][1], 239.6)      # raised accent stays with item i
        self.assertTrue(all(a[3] < b[1] for a, b in zip(rects, rects[1:])))
        self.assertEqual([r[2] for r in rects], [447.7] * 4)

    def test_arabic_items_with_wrapped_lines_and_nested_duplicate(self):
        import layout_fix
        big = (90.8, 433.9, 537.9, 513.2)
        small = (91.1, 433.8, 536.6, 462.8)
        boxes = [(tuple((64, v) for v in b), 0.5, "plain text") for b in (small, big)]
        lines = [
            (92.2, 432.2, 539.1, 449.4, "1. (Ciphertext type check) If ..."),
            (107.3, 446.3, 501.2, 463.4, "continued line"),
            (92.2, 466.3, 537.5, 483.8, "2. (Decapsulation key type check) If ..."),
            (107.3, 481.5, 462.9, 497.4, "continued line two"),
        ]
        rect = lambda item: [c[1] for c in item[0]]
        as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), 1.0, name)
        out = layout_fix._split_numbered_items(boxes, lines, rect, as_box)
        self.assertEqual(len(out), 2)
        rects = [rect(b) for b in out]
        self.assertEqual(rects[0][1], 431.4)
        self.assertGreater(rects[0][3], 463.4)
        self.assertEqual(rects[1][1], 465.5)
        self.assertLess(rects[0][3], rects[1][1])

    def test_ordinary_paragraph_is_not_a_list(self):
        import layout_fix
        boxes = [(tuple((64, v) for v in (72, 100, 530, 140)), 0.9, "plain text")]
        lines = [(77, 101, 520, 116, "A normal paragraph whose first line starts with a word."),
                 (77, 121, 520, 136, "i.e. this is an example, not a roman item.")]
        rect = lambda item: [c[1] for c in item[0]]
        out = layout_fix._split_numbered_items(boxes, lines, rect, lambda b, n="plain text": b)
        self.assertEqual(len(out), 1)
        self.assertIs(out[0], boxes[0])


class FinishPassTests(unittest.TestCase):
    def test_paint_toggles_only_selected_glyph_blocks(self):
        import text_color
        block = b"q %s BT/C0_0 12 Tf %.1f 100 TD <0041>Tj ET Q "
        data = (block % (b"0 g", 100.0)) + (block % (b"0 0 1 rg", 120.0))
        out, edits = text_color._paint(data, [True, False])
        self.assertEqual(edits, 2)
        first, second = out.split(b"ET Q ", 1)
        self.assertIn(b"q 0 0 1 rg BT", first)
        self.assertNotIn(b"rg", second)
        self.assertIn(b"0 g BT", second)
        self.assertFalse(text_color._should_add("1"))
        self.assertFalse(text_color._should_add("_"))
        self.assertTrue(text_color._should_add("7.2"))
        self.assertTrue(text_color._should_add("ML-KEM.Decaps_internal"))

    def test_reflow_moves_only_right_run_text_and_vector_matrix(self):
        import reflow
        draw = b"q n 1 0 0 1 303.0 662.0 cm .478 w 0 0 m 10 0 l S n Q "
        text = b"q 0 g BT/T1_0 12 Tf %.1f 660 TD (x)Tj ET Q "
        height = 792.0
        data = draw + (text % 100.0) + (text % 310.0)
        shifts = [{"anchor": 300.0, "dy0": 120.0, "dy1": 145.0, "dx": -30.0}]
        out, edits = reflow._rewrite(data, height, shifts)
        self.assertEqual(edits, 2)
        self.assertIn(b"1 0 0 1 273 662 cm", out)
        self.assertIn(b"100.0 660 TD", out)
        self.assertIn(b"280 660 TD", out)
        # The vector lies on another baseline: neither its matrix nor its text move.
        draw2 = b"q n 1 0 0 1 303.0 100.0 cm .478 w 0 0 m 10 0 l S n Q "
        out2, edits2 = reflow._rewrite(draw2 + (text % 100.0), height, shifts)
        self.assertEqual(edits2, 0)
        self.assertEqual(out2, draw2 + (text % 100.0))

    def test_reflow_does_not_pull_english_refs_or_numbers_across_gutter(self):
        import pymupdf
        import reflow
        # Simulate a 2-column page: left column prose (CJK), right column English ref / table number.
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((50, 200), "left col prose end", fontsize=9)
        sp.insert_text((312, 200), "[17] IEEE Standard 2019", fontsize=9)
        sp.insert_text((312, 240), "280.00um2", fontsize=9)
        sp.insert_text((50, 280), "continuous lead-in line followed by more text on the same row", fontsize=9)
        out = pymupdf.open()
        op = out.new_page(width=612, height=792)
        op.insert_text((50, 200), "左欄正文結尾", fontname="china-t", fontsize=9)
        op.insert_text((312, 200), "[17]", fontsize=9)
        op.insert_text((330, 200), "IEEE Standard 2019", fontsize=9)
        op.insert_text((50, 240), "電流緩衝器", fontname="china-t", fontsize=9)
        op.insert_text((312, 240), "2", fontsize=9)
        op.insert_text((335, 240), "80.00um2", fontsize=9)
        op.insert_text((50, 280), "前段中文", fontname="china-t", fontsize=9)
        op.insert_text((170, 280), "後段中文內容", fontname="china-t", fontsize=9)
        shifts = reflow._shifts(sp, op)
        # Only the continuous Chinese-to-Chinese line at y=280 may shift; neither y=200 nor y=240 may move.
        self.assertEqual(len(shifts), 1)
        self.assertTrue(270 <= (shifts[0]["dy0"] + shifts[0]["dy1"]) / 2 <= 290)
        src.close()
        out.close()

    def test_reflow_does_not_pull_chinese_right_column_across_gutter(self):
        import pymupdf
        import reflow
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((50, 200), "left column words end", fontsize=9)
        sp.insert_text((312, 200), "right column starts here", fontsize=9)
        out = pymupdf.open()
        op = out.new_page(width=612, height=792)
        op.insert_text((50, 200), "左欄中文內容", fontname="china-t", fontsize=9)
        op.insert_text((312, 200), "右欄中文內容", fontname="china-t", fontsize=9)
        self.assertEqual(reflow._shifts(sp, op), [])
        src.close()
        out.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
