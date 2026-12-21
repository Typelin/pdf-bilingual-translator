"""Regression tests for the R13 acceptance defects.

Set R13_APP_DIR to run the same tests against another copy of app/ (for
example the pre-fix backup) to show which tests the old code fails.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.environ.get("R13_APP_DIR") or str(Path(__file__).resolve().parents[1] / "app"))

import pymupdf

import layout_fix

_RECT = lambda item: [c[1] for c in item[0]]


def _box(coords, score=0.96, label="plain text"):
    return (tuple((64, float(v)) for v in coords), score, label)


class _FakePage:
    """Minimal page: get_texttrace() and get_text('dict') from one glyph list.

    glyphs: (char, font, size, x, y_baseline, advance)
    """

    def __init__(self, glyphs):
        self.glyphs = glyphs

    def get_texttrace(self):
        spans = []
        for ch, font, size, x, y, adv in self.glyphs:
            spans.append({"type": 0, "dir": (1.0, 0.0), "wmode": 0, "font": font, "size": size, "flags": 4,
                          "chars": [(ord(ch), 0, (x, y), (x, y - 0.8 * size, x + adv, y + 0.2 * size))]})
        return spans

    def get_text(self, kind):
        assert kind == "dict"
        rows = {}
        for g in self.glyphs:
            rows.setdefault(g[4], []).append(g)
        lines = []
        for y, gs in sorted(rows.items()):
            gs.sort(key=lambda g: g[3])
            spans = [{"text": g[0], "font": g[1], "flags": 4, "size": g[2]} for g in gs]
            size = gs[0][2]
            lines.append({"dir": (1.0, 0.0), "spans": spans,
                          "bbox": (gs[0][3], y - 0.8 * size, gs[-1][3] + gs[-1][5], y + 0.2 * size)})
        return {"blocks": [{"lines": lines}]}


def _set(text, font, size, x, y, adv):
    out = []
    for i, ch in enumerate(text):
        if ch != " ":
            out.append((ch, font, size, x + i * adv, y, adv))
    return out


class CodeListingTests(unittest.TestCase):
    """supp02: program listings in TeX Gyre Cursor were re-set as prose."""

    FONT = "QWERTY+TeXGyreCursor-Regular"   # no fixed-pitch flag, no "mono" in the name

    def page(self):
        g = []
        g += _set("fn pointer_to_vec<T: Clone>(", self.FONT, 9.0, 334.0, 100.0, 5.4)
        g += _set("values: *mut T, n: u64", self.FONT, 9.0, 345.0, 111.0, 5.4)
        g += _set(") -> Vec<T> {", self.FONT, 9.0, 334.0, 122.0, 5.4)
        g += _set("}", self.FONT, 9.0, 334.0, 133.0, 5.4)
        # proportional prose on the same page (Times-like advances)
        widths = {"T": 6.1, "h": 5.0, "e": 4.0, "c": 4.0, "o": 4.5, "d": 4.5, "i": 2.5, "s": 3.5, "l": 2.5,
                  "n": 4.5, "w": 6.5, "m": 7.0, "a": 4.0, "r": 3.0, "t": 2.5}
        x = 60.0
        for ch in "The code is shown here with a small note":
            if ch != " ":
                g.append((ch, "ABCDEF+TeXGyreTermes-Regular", 10.0, x, 300.0, widths.get(ch, 4.5)))
            x += widths.get(ch, 2.5)
        return _FakePage(g)

    def test_uniform_advance_font_lines_are_code(self):
        code = layout_fix.code_lines(self.page())
        ys = sorted(round(c[3] - 1.8) for c in code)
        self.assertEqual(ys, [100, 111, 122, 133])   # the lone "}" counts too

    def test_proportional_font_is_not_code(self):
        code = layout_fix.code_lines(self.page())
        self.assertFalse(any(c[1] > 250 for c in code))

    def test_numbered_listing_not_split_into_row_cells(self):
        # A numbered listing (line numbers at x 318-330, code from x 334) inside
        # one plain-text box: every code line must come out kept as printed.
        stmts = ["use statistics as stat;", "// <T: Clone> (generic) parameter:", "//   defines a constant",
                 "//   (type) which specializes the", "// unsafe:", "fn pointer_to_vec<T: Clone>(",
                 "  values: *mut T, n: u64", ") -> Vec<T> {", "  unsafe {", "  }.into()", "}"]
        lines, code = [], []
        for i, s in enumerate(stmts):
            y0 = 50.0 + 10.6 * i
            num = str(i + 1)
            lines.append((330.0 - 5.0 * len(num), y0, 330.0, y0 + 9.0, num))
            x0 = 334.0 + 5.4 * (len(s) - len(s.lstrip()))
            lines.append((x0, y0, 334.0 + 5.4 * len(s), y0 + 9.0, s.strip()))
            code.append(lines[-2][:4])
            code.append(lines[-1][:4])
        out = layout_fix.correct([_box((310.0, 49.0, 558.0, 50.0 + 10.6 * len(stmts)))], [], lines, [], None,
                                 code, [], [], 792.0, {})
        kept = [_RECT(b) for b in out if b[2] == "isolate_formula"]
        for l in lines:
            if l[0] < 333:
                continue
            self.assertTrue(any(k[0] - 1 <= l[0] and l[2] <= k[2] + 1 and k[1] - 1 <= l[1] and l[3] <= k[3] + 1
                                for k in kept), l[4])
        self.assertFalse([b for b in out if b[2] == "plain text"])


SUPP02 = Path(Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/r13_extra_corpus/supp02-code-rust-python.pdf')


@unittest.skipUnless(SUPP02.is_file(), "R13 corpus not present")
class CodeListingCorpusTests(unittest.TestCase):
    def test_supp02_listing_lines_all_code(self):
        page = pymupdf.open(SUPP02)[3]
        code = layout_fix.code_lines(page)
        cursor = [l for b in page.get_text("dict")["blocks"] for l in b.get("lines", ())
                  if l["spans"] and all("Cursor" in s["font"] for s in l["spans"] if s["text"].strip())]
        self.assertGreater(len(cursor), 40)
        missing = [l for l in cursor if tuple(l["bbox"]) not in code]
        self.assertEqual(missing, [])


class AccentTests(unittest.TestCase):
    """ax04/ax05/ax06/supp03: hats printed as separate glyphs left their variable;
    ax02/ax03/ax08: "Bézier" printed as "B´ezier"."""

    def test_hat_over_math_letter_is_one_formula(self):
        import accents
        page = _FakePage([
            ("f", "LMRoman10-Regular", 9.96, 250.0, 546.0, 3.0),
            ("o", "LMRoman10-Regular", 9.96, 253.0, 546.0, 5.0),
            ("r", "LMRoman10-Regular", 9.96, 258.0, 546.0, 3.9),
            ("\u02c6", "LMRoman10-Regular", 9.96, 268.9, 545.8, 5.0),
            ("\u03b2", "LMMathItalic10-Regular", 9.96, 268.3, 548.2, 6.2),
            ("d", "LMMathItalic7-Regular", 6.97, 274.5, 549.7, 3.6),
        ])
        groups = accents.groups(page)
        self.assertEqual(["".join(c["text"] for c in g) for g in groups], ["\u02c6\u03b2"])
        (box, _, label), = accents.formula_boxes(page)
        self.assertEqual(label, "formula")
        self.assertLessEqual(box[0][1], 548.2 - 0.8 * 9.96)
        self.assertGreaterEqual(box[2][1], 273.9)

    def test_accented_word_in_text_font_kept_whole(self):
        import accents
        g = _set("B", "CMR10", 9.96, 317.3, 169.0, 7.0)
        g.append(("\u00b4", "CMR10", 9.96, 324.1, 169.0, 4.9))
        g += _set("ezier", "CMR10", 9.96, 324.3, 169.0, 4.45)
        g += _set("curves", "CMR10", 9.96, 352.0, 169.0, 4.6)
        words = ["".join(c["text"] for c in grp) for grp in accents.groups(_FakePage(g))]
        self.assertEqual(words, ["\u00b4Bezier"])

    def test_standalone_accent_char_ignored(self):
        import accents
        g = _set("a^b", "CMR10", 9.96, 100.0, 200.0, 5.0)
        self.assertEqual(accents.groups(_FakePage(g)), [])

    def test_layout_patch_adds_accent_boxes(self):
        src = Path(layout_fix.__file__).read_text("utf-8")
        self.assertIn("accents.formula_boxes(src)", src)

    def test_detached_hat_cluster_pairs_by_source_count_and_order(self):
        import reflow
        source = _FakePage([
            ("ˆ", "LMRoman10-Regular", 9.96, 100.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 99.0, 202.7, 6.2),
            ("ˆ", "LMRoman10-Regular", 9.96, 120.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 119.0, 202.7, 6.2),
            ("ˆ", "LMRoman10-Regular", 9.96, 140.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 139.0, 202.7, 6.2),
        ])
        def glyph(ch, x, y=260.0, size=9.96, width=5.0):
            return {"ch": ch, "sz": size, "ox": x, "oy": y, "x0": x, "x1": x + width,
                    "y0": y - 7.5, "y1": y + 2.0}
        hats = [glyph("ˆ", 145.0), glyph("ˆ", 155.0), glyph("ˆ", 165.0)]
        vars_ = [glyph("β", 205.0, width=6.2), glyph("β", 215.0, width=6.2), glyph("β", 225.0, width=6.2)]
        pairs = reflow._grouped_hat_pairs(hats + vars_, hats, source)
        self.assertEqual([pairs[id(h)]["ch"] for h in hats], ["β", "β", "β"])
        self.assertEqual([pairs[id(h)]["x0"] for h in hats], [205.0, 215.0, 225.0])

    def test_detached_hat_cluster_rejects_mismatched_count(self):
        import reflow
        source = _FakePage([
            ("ˆ", "LMRoman10-Regular", 9.96, 100.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 99.0, 202.7, 6.2),
            ("ˆ", "LMRoman10-Regular", 9.96, 120.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 119.0, 202.7, 6.2),
            ("ˆ", "LMRoman10-Regular", 9.96, 140.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 139.0, 202.7, 6.2),
        ])
        def glyph(ch, x, width=5.0):
            return {"ch": ch, "sz": 9.96, "ox": x, "oy": 260.0, "x0": x, "x1": x + width,
                    "y0": 252.5, "y1": 262.0}
        hats = [glyph("ˆ", 145.0), glyph("ˆ", 155.0)]
        vars_ = [glyph("β", 205.0, 6.2), glyph("β", 215.0, 6.2), glyph("β", 225.0, 6.2)]
        self.assertEqual(reflow._grouped_hat_pairs(hats + vars_, hats, source), {})

    def test_detached_hat_cluster_supports_latin_source_sequence(self):
        import reflow
        source = _FakePage([
            ("ˆ", "LMRoman10-Regular", 9.96, 100.0, 200.0, 5.0),
            ("X", "LMMathItalic10-Regular", 9.96, 99.0, 202.7, 6.2),
            ("ˆ", "LMRoman10-Regular", 9.96, 120.0, 200.0, 5.0),
            ("x", "LMMathItalic10-Regular", 9.96, 119.0, 202.7, 6.2),
        ])
        def glyph(ch, x, width=5.0):
            return {"ch": ch, "sz": 9.96, "ox": x, "oy": 260.0, "x0": x, "x1": x + width,
                    "y0": 252.5, "y1": 262.0}
        hats = [glyph("ˆ", 145.0), glyph("ˆ", 155.0)]
        vars_ = [glyph("X", 205.0, 6.2), glyph("x", 215.0, 6.2)]
        pairs = reflow._grouped_hat_pairs(hats + vars_, hats, source)
        self.assertEqual([pairs[id(h)]["ch"] for h in hats], ["X", "x"])

    def _greek_replay(self, missing=False, mismatch=False, extra=False, second_y=215,
                      pre=b'', type1=None):
        import reflow
        math = 'LMMathItalic10-Bold'
        def beta(x, y):
            return ('β', math, 10, x, y, 6)
        def hat(x, y):
            return ('ˆ', 'Noto Serif Regular', 10, x, y, 4)
        sigma = [hat(101, 250), ('σ', math, 10, 100, 250, 6), ('σ', math, 10, 125, 250, 6)]
        source = _FakePage([hat(101, 197.5), beta(100, 200), beta(150, 200),
                            beta(120, 215), hat(171, 212.5), beta(170, 215)] + sigma)
        glyphs = [hat(30, 200), beta(140, 200), beta(180, 200),
                  ('文', 'Serif', 10, 30, 213, 10)]
        if not missing:
            glyphs.append(hat(45, second_y))
        glyphs.extend([beta(150, 215), beta(220, 215)] + sigma)
        if mismatch:
            glyphs.append(beta(240, 215))
        if extra:
            glyphs.append(hat(250, 280))
        glyphs.append(('^', 'Courier', 10, 12, 300, 5))
        target = _FakePage(glyphs)
        target.rect = pymupdf.Rect(0, 0, 400, 400)
        target.rotation = 0
        target.get_contents = lambda: [1]
        target.xref = 2
        target.get_fonts = lambda full: [(3, 'ttf', 'Type0', math, 'F', 'Identity-H', 0),
                                         (4, 'cff', 'Type1', 'LMRoman', 'R', 'WinAnsiEncoding', 0)]
        stream = b' '.join(f'q BT /F {sz} Tf {x} {400-y} TD <{ord(ch):04x}>Tj ET Q'.encode()
                           for ch, _, sz, x, y, _ in glyphs)
        if type1:
            stream = stream.replace(b'/F 10 Tf 30 200 TD <02c6>', b'/R 10 Tf 30 200 TD ' + type1, 1)
        stream = stream.replace(b'q BT', b'q ' + pre + b'BT', 1)
        return stream, reflow._fix_detached_hats(stream, source, target)

    def test_wrapped_hat_and_black_ink(self):
        for pre in (b'0 0 0 1 k ', b'0 0 0 rg '):
            _, (result, n) = self._greek_replay(second_y=197.5, pre=pre)
            self.assertEqual(n, 2)
            self.assertIn(b'221 187.5 TD <02c6>', result)
            self.assertEqual(result.count(pre), 1)
        for kwargs in ({'second_y': 194}, {'pre': b'1 0 0 1 0 0 cm '}, {'pre': b'0.5 g '}):
            original, result = self._greek_replay(**kwargs)
            self.assertEqual(result, (original, 0))

    def test_type1_hat_never_moves_an_adjacent_letter(self):
        for show in (b'(^A)', b'<5e41>'):
            original, result = self._greek_replay(type1=show)
            self.assertEqual(result, (original, 0))
        self.assertEqual(self._greek_replay(type1=b'(^)')[1][1], 2)

    def test_wrapped_capital_requires_formula_context_in_library_replay(self):
        import reflow
        for symbol, font, suffix in [('𝐻', 'LibertineMathMI', '𝑖='), ('X', 'CIDFont+F6', '=X')]:
            def run(text, x, y):
                return _set(text, font, 10, x, y, 6)
            src = _FakePage(run('ˆ', 101, 198) + run(symbol + suffix, 100, 200))
            for valid in (True, False):
                tail = suffix if valid else suffix.replace('=', '+')
                dst = _FakePage(run('ˆ', 301, 185) + run('：', 310, 185) + run(symbol + tail, 80, 200))
                dst.rect = pymupdf.Rect(0, 0, 400, 400)
                dst.rotation, dst.xref = 0, 2
                dst.get_contents = lambda: [1]
                dst.get_fonts = lambda full: [(3, 'cff', 'Type1', font, 'F', 'WinAnsiEncoding', 0)]
                stream = (b'q 0 g 0 G BT /F 10 Tf 301 215 TD (^)Tj ET Q '
                          b'q BT /F 10 Tf 80 200 TD <1d>Tj ET Q')
                updated, n = reflow._fix_detached_hats(stream, src, dst, replay=True)
                self.assertEqual(n, int(valid), symbol)
                self.assertEqual(updated.strip(),
                                 stream.replace(b'301 215', b'81 202').strip() if valid else stream.strip())

    def test_prose_hats_follow_first_then_second_beta_and_leave_sigma_intact(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                original, (result, n) = self._greek_replay(missing=missing)
                self.assertEqual(n, 2)
                self.assertIn(b'141 202.5 TD <02c6>', result)
                self.assertIn(b'221 187.5 TD <02c6>', result)
                self.assertEqual(result.count(b'<02c6>'), 3)
                self.assertEqual(result[result.index(b'101 150 TD'):], original[original.index(b'101 150 TD'):])

    def test_ambiguous_math_stream_or_unrelated_hat_is_left_alone(self):
        for kwargs in ({'mismatch': True}, {'extra': True}):
            original, result = self._greek_replay(**kwargs)
            self.assertEqual(result, (original, 0))

    def test_already_raised_hat_is_not_a_detached_cluster(self):
        import reflow
        source = _FakePage([
            ("ˆ", "LMRoman10-Regular", 9.96, 100.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 99.0, 202.7, 6.2),
            ("ˆ", "LMRoman10-Regular", 9.96, 120.0, 200.0, 5.0),
            ("β", "LMMathItalic10-Bold", 9.96, 119.0, 202.7, 6.2),
        ])
        def glyph(ch, x, y, top, bottom, width=5.0):
            return {"ch": ch, "sz": 9.96, "ox": x, "oy": y, "x0": x, "x1": x + width,
                    "y0": top, "y1": bottom}
        h1 = glyph("ˆ", 145.0, 250.0, 242.0, 250.5)
        h2 = glyph("ˆ", 155.0, 250.0, 242.0, 250.5)
        b1 = glyph("β", 145.0, 260.0, 252.0, 262.0, 6.2)
        b2 = glyph("β", 155.0, 260.0, 252.0, 262.0, 6.2)
        self.assertEqual(reflow._grouped_hat_pairs([h1, h2, b1, b2], [h1, h2], source), {})


class StampTests(unittest.TestCase):
    """ax08: each restored figure label stamped the whole source page's text."""

    def test_stamp_carries_only_clip_text(self):
        import text_layer
        src = pymupdf.open()
        p = src.new_page(width=300, height=300)
        p.insert_text((20, 40), "Body text that must not repeat", fontsize=10)
        p.insert_text((20, 200), "Label", fontsize=10)
        p.draw_rect(pymupdf.Rect(15, 185, 80, 210), color=(0, 0, 0))
        clip = pymupdf.Rect(15, 185, 80, 210)
        out = pymupdf.open()
        q = out.new_page(width=300, height=300)
        text_layer._stamp(q, src, 0, clip, {})
        self.assertEqual(q.get_text().split(), ["Label"])
        chars = sum(len(s["chars"]) for s in q.get_texttrace())
        self.assertEqual(chars, len("Label"))
        a = q.get_pixmap(clip=clip, dpi=96).samples
        b = p.get_pixmap(clip=clip, dpi=96).samples
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
