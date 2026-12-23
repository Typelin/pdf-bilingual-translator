"""Run-in subsection headings, stacked scripts in text fonts, labels in ruled cells."""
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import glyph_keys
import heading_bounds
import layout_fix
import reflow
import script_join
import table_cells
import text_order

BODY = 'FCL has the identical encoder and decoder design as the larger one'


def box(r, tag='plain text', score=.9):
    return tuple((64, float(v)) for v in r), score, tag


def rect(item):
    return [v for _, v in item[0]]


def engine_edge(r, height=792.):
    """The box the engine derives from a layout box (top-down)."""
    return (int(r[0] - 1), height - int(height - r[1] + 1), int(r[2] + 1), height - int(height - r[3] - 1))


class Headings(unittest.TestCase):
    def page(self, heading='3.2.1. Model training', font='tiit', gap=10.6):
        doc = fitz.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=612, height=792)
        page.insert_text((314.7, 594.7), heading, fontname=font, fontsize=9)
        for i in range(3):
            page.insert_text((314.7, 594.7 + gap + 10.6 * i), BODY, fontname='tiro', fontsize=9)
        return page

    def test_heading_box_leaves_the_first_body_row(self):
        page = self.page()
        boxes = [box((314.3, 587.7, 400, 597.1), 'title'), box((314.2, 597.8, 560, 630))]
        out = layout_fix._release_body_row(boxes, layout_fix.page_glyphs(page), rect)
        r = engine_edge(rect(out[0]))
        self.assertGreaterEqual(r[3], 594.7)                  # the heading's own glyphs stay in
        self.assertLess(r[3] - (605.3 - 9), .1 * 9)           # the engine no longer reaches the body row
        self.assertEqual(out[1], boxes[1])

    def test_heading_with_room_or_second_row_is_untouched(self):
        page = self.page(gap=20)
        boxes = [box((314.3, 587.7, 400, 597.1), 'title'), box((314.2, 607, 560, 640))]
        self.assertEqual(layout_fix._release_body_row(boxes, layout_fix.page_glyphs(page), rect), boxes)
        page = self.page()                                    # row below belongs to no paragraph
        self.assertEqual(layout_fix._release_body_row(boxes[:1], layout_fix.page_glyphs(page), rect), boxes[:1])

    def test_undetected_heading_gets_its_own_box(self):
        page = self.page('4.2.2. Impact of proposed strategies')
        body = box((314.2, 596.2, 560, 630), score=.44)
        out = heading_bounds.add_missing(page, [body])
        self.assertEqual([b[2] for b in out], ['plain text', 'title'])
        r = rect(out[1])
        self.assertTrue(r[0] <= 314.7 and r[1] < 588 and 594.7 <= r[3] < 596.3)

    def test_numbered_prose_and_detected_headings_get_none(self):
        body = box((314.2, 596.2, 560, 630))
        for page in (self.page(font='tiro'), self.page('Impact of proposed strategies'),
                     self.page('3. Impact of proposed strategies')):
            self.assertEqual(heading_bounds.add_missing(page, [body]), [body])
        found = [body, box((314.3, 587, 400, 595), 'title')]
        self.assertEqual(heading_bounds.add_missing(self.page(), found), found)


class FrontMatterAndFigures(unittest.TestCase):
    def page(self, rows, x=None):
        doc = fitz.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=612, height=792)
        for y, text in rows:
            left = 306 - fitz.get_text_length(text, 'tiro', 12) / 2 if x is None else x
            page.insert_text((left, y), text, fontname='tiro', fontsize=12)
        return page

    ROWS = [(153, 'First Author, Second Author, Third Author, Fourth Author,'), (167.2, 'Fifth Author'),
            (181.4, 'Some Laboratory, A University')]

    def test_centered_author_rows_get_a_box_each(self):
        block = box((90, 141, 522, 186))
        out = layout_fix.split_title_block(self.page(self.ROWS), [block])
        self.assertEqual(len(out), 3)
        for item, (y, _) in zip(out, self.ROWS):
            r = engine_edge(rect(item))
            self.assertTrue(r[1] <= y - 11 and y <= r[3] < y + 14.2 - 12 + .2 * 12)

    def test_paragraphs_are_not_split(self):
        block = box((90, 141, 522, 186))
        left = self.page(self.ROWS, x=100)
        self.assertEqual(layout_fix.split_title_block(left, [block]), [block])
        low = self.page([(y + 400, t) for y, t in self.ROWS])
        block = box((90, 541, 522, 586))
        self.assertEqual(layout_fix.split_title_block(low, [block]), [block])

    def shrunk_row(self, text, old_text=None):
        """A row the engine set at 9 pt from the left end of the 12 pt original."""
        src = self.page([(200, old_text or text)])
        src.insert_text((54, 500), 'body text at the left margin', fontname='tiro', fontsize=9)
        x0 = 306 - fitz.get_text_length(old_text or text, 'tiro', 12) / 2
        chars, x = [], x0
        for ch in text:
            chars.append((x, 199, 9, ch))
            x += 9 if ch >= '\u3400' else 1.14 * fitz.get_text_length(ch, 'tiro', 9)
        page, data = engine_page(self, chars)
        return reflow._restore_title_rows(data, src, page)

    def test_untranslated_affiliation_gets_its_size_and_middle_back(self):
        import re
        out, edits = self.shrunk_row('Some Laboratory, A University')
        self.assertGreater(edits, 20)
        found = [(float(a), float(b)) for a, b in re.findall(rb'/\S+ ([\d.]+) Tf ([\d.]+) ', out)]
        self.assertTrue(all(abs(size - 12) < .01 for size, _ in found), found[:3])
        xs = [x for _, x in found]
        self.assertAlmostEqual((min(xs) + max(xs)) / 2, 306, delta=8)

    def test_translated_affiliation_is_not_touched(self):
        self.assertEqual(self.shrunk_row('某大學某某研究實驗室', 'Some Laboratory, A University')[1], 0)

    def test_centering_leaves_the_superscript_of_the_next_line(self):
        import pdf_style
        src = self.page([(200, 'The University of Somewhere, Some City'), (214.4, 'Some Lab')])
        for i in range(12):
            src.insert_text((54, 400 + 11 * i), 'body text of the paper ' * 5, fontname='tiro', fontsize=9.5)
        doc = fitz.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=612, height=792)
        page.insert_text((200, 203), '某地某大學', fontname='china-t', fontsize=12)
        page.insert_text((246, 209.5), '2', fontname='tiro', fontsize=6)
        page.insert_text((250, 213.5), 'Noah\u2019s Lab', fontname='china-t', fontsize=9)
        shifts = pdf_style.centered_shifts(src, page)
        self.assertEqual(len(shifts), 1)
        x0, y0, x1, y1, dx, _ = shifts[0]
        self.assertGreater(dx, 40)
        self.assertTrue(y0 < 792 - 203 < y1)                 # its own baseline
        self.assertFalse(y0 <= 792 - 209.5 <= y1)            # the next line's superscript

    def test_untranslated_bold_heading_is_bold_again(self):
        import pdf_style
        src = fitz.open()
        self.addCleanup(src.close)
        old = src.new_page(width=612, height=792)
        old.insert_text((149, 230), '2. TACOTRON2', fontname='hebo', fontsize=11)
        old.insert_text((54, 260), 'Plain Tacotron2 text', fontname='helv', fontsize=9)
        doc = fitz.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=612, height=792)
        page.insert_text((149, 230), '2. TACOTRON2', fontname='helv', fontsize=11)
        page.insert_text((54, 260), 'Plain Tacotron2 text', fontname='helv', fontsize=9)
        bold, _, _ = pdf_style.emphasis(old, page, {})
        self.assertEqual(len(bold), 1)
        self.assertTrue(bold[0].y0 < 230 < bold[0].y1)

    def test_curly_apostrophe_between_latin_letters(self):
        import batching
        self.assertEqual(batching.clean_output_punctuation('x', 'Noah\u2019s 方舟，\u2018引文\u2019'), "Noah's 方舟，\u2018引文\u2019")

    def test_full_stop_after_a_caption_number(self):
        import batching
        clean = batching.clean_output_punctuation
        self.assertEqual(clean('Table 1. Hyper', '表 1。TTS 模型'), '表 1. TTS 模型')
        self.assertEqual(clean('Fig. 2. Mel', "<style id='1'>圖 2。</style>梅爾"), "<style id='1'>圖 2.</style> 梅爾")
        self.assertEqual(clean('Table 1. Hyper', '表 1.使用'), '表 1. 使用')
        for text in ('結果見表 1。因此', '表 1。', '表 1 說明。結果'):
            self.assertEqual(clean('x', text), text)

    def test_page_label_reads_past_a_bold_number(self):
        import library
        area = fitz.Rect(137, 71, 217, 82)
        span = lambda text, flags: {'text': text, 'flags': flags, 'font': 'Serif'}
        row = [(fitz.Rect(137, 68, 188, 85), [span('7', 16), span('. 參考文獻', 0)])]
        self.assertEqual(library._band_text(row, area, True), '7. 參考文獻')
        run_in = [(fitz.Rect(137, 68, 288, 85), [span('設定。', 16), span('內文從這裡開始', 0)])]
        self.assertEqual(library._band_text(run_in, area, True), '設定。')

    def test_row_of_subfigure_labels_is_kept_above_its_caption(self):
        row = (372.3, 324.9, 502.3, 334.9, '(c)' + ' ' * 40 + '(d)')
        make = lambda b, n='plain text': box(b, n)
        out = layout_fix._keep_subfig_labels([], [row], rect, make)
        self.assertEqual([b[2] for b in out], ['isolate_formula'])
        self.assertLess(engine_edge(rect(out[0]))[3], 336)
        for text in ('(c) and (d)', '(c) (d)', '(1)     2020'):
            self.assertEqual(layout_fix._keep_subfig_labels([], [(*row[:4], text)], rect, make), [])


class StackedScripts(unittest.TestCase):
    def page(self, draw):
        doc = fitz.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=612, height=792)
        for x, y, size, text, font in draw:
            page.insert_text((x, y), text, fontname=font, fontsize=size)
        return page

    def test_variables_in_a_text_font_are_one_formula(self):
        draw = [(300, 200, 9, 'mel,', 'tiro')]
        for x, sub in ((320, 'd'), (337, 'f')):
            draw += [(x, 200, 9, 'L', 'tiit'), (x + 5, 195.6, 4.6, 'GT', 'tiit'),
                     (x + 5, 201.1, 4.6, sub, 'tiit'), (x + 12.2, 200, 9, ',', 'tiro')]
        page = self.page(draw)
        self.assertEqual([(b['text'], ''.join(c['text'] for c in s), ''.join(c['text'] for c in u))
                          for b, s, u in script_join.stacked(page)], [('L', 'GT', 'd'), ('L', 'GT', 'f')])
        boxes = script_join.formula_boxes(page, [])
        self.assertEqual(len(boxes), 2)
        left, top, right, bottom = engine_edge(rect(boxes[0]))
        self.assertTrue(left <= 320 and right >= 330)
        self.assertLessEqual(right, 332.3)                    # the comma stays text
        self.assertLess(bottom - (211 - 9), .2 * 9)           # so does the line below

    def test_words_footnotes_and_single_scripts_are_left_alone(self):
        for draw in ([(300, 200, 9, 'model', 'tiit'), (321.5, 195.6, 4.6, '1', 'tiro'), (321.5, 201.1, 4.6, '2', 'tiro')],
                     [(300, 200, 9, 'L', 'tiit'), (305, 195.6, 4.6, 'GT', 'tiit')],
                     [(300, 200, 9, 'L', 'tiit'), (305, 201.1, 4.6, 'd', 'tiit')],
                     [(300, 200, 9, 'L', 'tiit'), (305, 195.6, 4.6, 'GT', 'tiit'), (315, 201.1, 4.6, 'd', 'tiit')]):
            self.assertEqual(script_join.stacked(self.page(draw)), [])


def engine_page(test, glyphs, rules=()):
    """A page drawn like the engine does: one BT/ET block per glyph."""
    doc = fitz.open()
    test.addCleanup(doc.close)
    page = doc.new_page(width=612, height=792)
    page.insert_font(fontname='tiit')
    page.insert_font(fontname='china-t')
    body = b''
    for x, y, size, ch in glyphs:
        if ord(ch) < 256:
            body += b'q BT /tiit %g Tf %.5f %.5f TD <%02x> Tj ET Q\n' % (size, x, 792 - y, ord(ch))
        else:
            body += b'q BT /china-t %g Tf %.5f %.5f TD <%s> Tj ET Q\n' % (size, x, 792 - y, ch.encode('utf-16-be').hex().encode())
    ref = doc.get_new_xref()
    doc.update_object(ref, '<<>>')
    doc.update_stream(ref, body)
    doc.xref_set_key(page.xref, 'Contents', f'{ref} 0 R')
    page = doc.reload_page(page)
    for r in rules:
        page.draw_rect(fitz.Rect(r), color=None, fill=(0, 0, 0))
    return doc[0], body


def origins(page):
    return {(chr(c[0]), round(c[2][1], 1), round(c[2][0], 1)) for s in page.get_texttrace() for c in s['chars']}


class GlyphMoves(unittest.TestCase):
    def test_keys_on_either_side_of_a_rounding_step(self):
        for v in (350.95, 350.95001, 350.949, 100.05, 667.00338, 12.25):
            for shown in (v - 2e-4, v, v + 2e-4):
                self.assertTrue(glyph_keys.among(v, 125., {(round(shown, 1), 125.0)}), (v, shown))
        self.assertFalse(glyph_keys.among(350.95, 125., {(351.4, 125.0)}))
        self.assertEqual(glyph_keys.near(350.95, 125.)[0][1], 125.0)

    def test_every_glyph_of_a_cell_moves(self):
        page, data = engine_page(self, [(342.91, 125, 8, 'a'), (350.95, 125, 8, 'b')])
        keys = {ch: (x, 125.0) for ch, x in (('a', 342.9), ('b', 351.0))}
        plan = [{'per_glyph': {keys['a']: (347.9, 123.3, 8.), keys['b']: (355.9, 123.3, 8.)}}]
        out, edits = table_cells._apply_per_glyph_transforms(data, 792, plan)
        self.assertEqual(edits, 2)
        self.assertNotIn(b' 350.95', out)

    def test_superscripts_stay_with_their_letters(self):
        glyphs = []
        for x, sub in ((360, 'd'), (388, 'f'), (418, 'e')):
            glyphs += [(x, 200, 9, 'L'), (x + 5, 195.6, 4.6, 'G'), (x + 8.3, 195.6, 4.6, 'T'),
                       (x + 5, 201.1, 4.6, sub), (x + 13, 200, 9, '與')]
        page, data = engine_page(self, glyphs)
        out, edits = reflow._fix_same_line_collisions(data, page)
        self.assertEqual((out, edits), (data, 0))

    def test_doubled_comma_after_a_citation(self):
        page, data = engine_page(self, [(100, 200, 9, ']'), (103, 200, 9, ','), (107.6, 200, 9, '，'), (116.6, 200, 9, '而')])
        out, edits = reflow._fix_citation_commas(data, page)
        self.assertEqual(edits, 3)
        self.assertNotIn(b'<2c>', out)
        self.assertIn(b' 103', out)
        for glyphs in ([(100, 200, 9, 'a'), (103, 200, 9, ','), (107.6, 200, 9, '，')],
                       [(100, 200, 9, ']'), (103, 200, 9, ','), (107.6, 200, 9, '而')],
                       [(100, 200, 9, ']'), (103, 200, 9, ','), (40, 214, 9, '，')]):
            page, data = engine_page(self, glyphs)
            self.assertEqual(reflow._fix_citation_commas(data, page), (data, 0))

    def test_ascii_comma_after_a_citation(self):
        import re
        head = [(20, 200, 9, ']'), (23, 200, 9, ',')]
        line = [(27.6 + 9 * i, 200, 9, ch) for i, ch in enumerate('取得進展')]
        below = [(20 + 9 * i, 214, 9, ch) for i, ch in enumerate('文字，內容更長')]
        page, data = engine_page(self, head + line + below)
        out, edits = reflow._fix_citation_commas(data, page)
        self.assertEqual(edits, 5)
        self.assertNotIn(b'<2c>', out)
        xs = [float(m) for m in re.findall(rb'Tf ([\d.]+) ', out)]
        self.assertTrue(any(abs(x - 32) < .05 for x in xs), xs)      # the text starts one em after the mark
        # No room on the line: the printed comma stays.
        page, data = engine_page(self, head + line + below[:4])
        self.assertEqual(reflow._fix_citation_commas(data, page), (data, 0))

    def test_unsupported_page_does_not_drop_the_later_repairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / 'a.pdf', Path(tmp) / 'b.pdf'
            for path in (src, dst):
                with fitz.open() as doc:
                    doc.new_page().insert_text((72, 72), 'Some text on a page')
                    doc.save(path)
            with patch.object(reflow, '_rejoin_wrapped_tokens', side_effect=text_order.Unsupported('x')), \
                    patch.object(reflow, '_restore_runin_heading_gaps', return_value=0) as later:
                reflow.fix_file(dst, src)
            later.assert_called_once()


class RuledCells(unittest.TestCase):
    def test_values_after_a_label_that_ends_in_a_code(self):
        rows = [('Kirin 980 (2xA76@2.6GHz+4xA55@1.8GHz)', 320.3, 495.5, 121.8),
                ('Kirin 970 (4xA73@2.3GHz)', 342.5, 473.4, 132.4), ('Kirin 955 (4xA72@2.5GHz)', 344, 471.9, 142.9),
                ('Exynos 8890 (4xM1@2.3GHz)', 341.1, 479.4, 153.4)]
        lines, words = [], []
        for text, x0, x1, y in rows:
            t, b = y - 5, y + 5
            name, chip, code = text.split()
            words += [(x0, t, x0 + 19, b, name), (x0 + 21.4, t, x0 + 35, b, chip), (x0 + 37.4, t, x1, b, code),
                      (503.7, t, 524.2, b, '0.067'), (532.4, t, 552.9, b, '0.043')]
            if y < 125:
                lines.append((x0, t, 552.9, b, text + ' 0.067 0.043'))
            else:
                lines += [(x0, t, x1, b, text), (503.7, t, 552.9, b, '0.067 0.043')]
        lines.append((507.9, 105.8, 549, 115.7, '1.0 2.0'))
        table = box((315.3, 92.3, 557.5, 160.5), 'table')
        out = layout_fix._pin_table_values([table], lines, words, rect, lambda b, n='plain text': box(b, n))
        first = [rect(b) for b in out if b[2] == 'isolate_formula' and rect(b)[1] < 125 < rect(b)[3] + 5 and rect(b)[1] > 116]
        self.assertEqual(len(first), 1)
        self.assertTrue(500 < first[0][0] < 505 and first[0][2] > 550)

    RULES = [(316.6, 92.8, 499.3, 94.2), (500.7, 92.8, 556.8, 94.2), (316.6, 115.9, 499.3, 116.4),
             (499.8, 104.9, 528.2, 105.4), (528.7, 104.9, 556.8, 105.4), (499.3, 94.3, 499.7, 104.9)]

    def label(self, x, chars, source=('Inference speed', 499.9)):
        doc = fitz.open()
        self.addCleanup(doc.close)
        src = doc.new_page(width=612, height=792)
        size = 9 * 56.5 / fitz.get_text_length(source[0], 'tiro', 9)
        src.insert_text((source[1], 102.7), source[0], fontname='tiro', fontsize=size)
        for r in self.RULES:
            src.draw_rect(fitz.Rect(r), color=None, fill=(0, 0, 0))
        page, data = engine_page(self, [(x + 9 * i, 104.7, 9, ch) for i, ch in enumerate(chars)])
        return table_cells.center_ruled_labels(data, src, page)

    def test_short_translation_is_centered_as_a_whole(self):
        out, edits = self.label(499.9, '推論速度')
        self.assertEqual(edits, 4)
        import re
        xs = [float(m) for m in re.findall(rb'Tf ([\d.]+) ', out)]
        self.assertTrue(math.isclose((xs[0] + xs[-1] + 9) / 2, 528.2, abs_tol=1.0), xs)
        self.assertTrue(all(abs(b - a - 9) < .01 for a, b in zip(xs, xs[1:])))

    def test_left_aligned_or_untranslated_labels_stay(self):
        self.assertEqual(self.label(499.9, 'abcd')[1], 0)          # nothing was translated
        self.assertEqual(self.label(510.0, '推論速度')[1], 0)       # already moved
        self.assertEqual(self.label(480.0, '推論速度', ('Inference speed', 470.0))[1], 0)


class WordTables(unittest.TestCase):
    """Word draws a border as one short piece per cell."""

    def table(self, cells, size=9):
        doc = fitz.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=612, height=792)
        ys, xs = [100, 121.5, 133, 144.5], [55, 105, 160, 232]
        for y in (ys[0], ys[1], ys[3]):
            for a, b in zip(xs, xs[1:]):
                page.draw_rect(fitz.Rect(a + .5, y, b, y + .5), color=None, fill=(0, 0, 0))
        for x in xs[1:3]:
            for a, b in zip([100, 111, 121.5, 133], [110.5, 121, 132.5, 144]):
                page.draw_rect(fitz.Rect(x, a, x + .5, b), color=None, fill=(0, 0, 0))
        for mid, y, text in cells:
            page.insert_text((mid - fitz.get_text_length(text, 'tiro', size) / 2, y), text, fontname='tiro', fontsize=size)
        return page

    HEAD = [(80, 113, 'Models'), (133, 108, 'Number of'), (133, 118.5, 'parameters'), (196, 113, 'Speed')]
    BODY = [(80, 130, 'Tacotron2'), (133, 130, '26.1M'), (80, 141.5, 'Post-net'), (133, 141.5, '1,234')]

    def test_rule_pieces_are_joined(self):
        flat, upright = table_cells.ruled_lines(self.table(self.HEAD))
        self.assertEqual([(round(a), round(b)) for a, b, _ in flat], [(56, 232)] * 3)
        self.assertEqual([(round(a), round(b)) for _, a, b in upright], [(100, 144)] * 2)

    def test_two_row_header_is_one_label(self):
        page = self.table(self.HEAD + self.BODY)
        table = box((54, 99, 233, 146), 'table')
        out = layout_fix.stacked_headers(page, [table], layout_fix.page_lines(page))
        self.assertEqual(len(out), 2)
        r = rect(out[1])
        self.assertTrue(105 < r[0] < r[2] < 160 and r[1] < 102 and r[3] > 118, r)

    def test_separate_labels_stay_apart(self):
        head = [(80, 113, 'Models'), (133, 108, 'Precision'), (133, 118.5, 'Recall')]
        page = self.table(head + self.BODY)
        table = box((54, 99, 233, 146), 'table')
        self.assertEqual(layout_fix.stacked_headers(page, [table], layout_fix.page_lines(page)), [table])

    def echoed(self, text, mid, y, old=6.3):
        src = self.table(self.HEAD + self.BODY)
        x0 = mid - fitz.get_text_length(text, 'tiro', 9) / 2
        line = {'txt': text.replace('-', '\u2011'), 'x0': x0, 'x1': x0 + 32, 'y0': y - 7, 'y1': y + 2, 'oy': y - .8, 'sz': old}
        return reflow._echoed_label_specs(src, [line])[0]

    def test_untranslated_name_gets_its_printed_size_back(self):
        for text, y in (('Tacotron2', 130), ('Post-net', 141.5)):
            spec, = self.echoed(text, 80, y)
            self.assertAlmostEqual(spec['new_sz'], 9, 2)
            self.assertAlmostEqual(spec['new_x0'] + 16 * 9 / 6.3, 80, delta=.6)
            self.assertAlmostEqual(spec['new_oy'], y, delta=.1)

    def test_values_and_fitting_names_keep_their_size(self):
        self.assertEqual(self.echoed('1,234', 133, 141.5), [])
        self.assertEqual(self.echoed('Tacotron2', 80, 130, old=8.8), [])
        self.assertEqual(self.echoed('Tacotron3', 80, 130), [])


if __name__ == '__main__':
    unittest.main()
