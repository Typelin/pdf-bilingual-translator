"""Regression tests for R16 fixes (orphan source glyphs, paren lists, wrapping, captions, empty_goto)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf as fitz

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import batching  # noqa: E402
import layout_fix as lf  # noqa: E402
import pdf_style  # noqa: E402
import prose_bounds as pb  # noqa: E402
import reflow  # noqa: E402

R14 = Path(Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run')


def _box(coords, score=0.9, label="plain text"):
    return (tuple((64, float(v)) for v in coords), float(score), label)


def _rect(item):
    return [c[1] for c in item[0]]


def _as_box(b, name="plain text"):
    return (tuple((64, float(v)) for v in b), lf.TEXT_SCORE, name)


def _find_source(slug: str) -> Path | None:
    for grp in ("run_v5", "blind_holdout_v6"):
        rj = R14 / grp / "docs" / slug / "result.json"
        if rj.is_file():
            did = json.loads(rj.read_text("utf-8"))["doc_id"]
            src = R14 / grp / "library" / did / "original.pdf"
            if src.is_file():
                return src
    return None


class BatchingPunctuationTests(unittest.TestCase):
    def test_cleans_duplicate_citation_punctuation_and_adds_caption_space(self):
        self.assertEqual(
            batching.clean_output_punctuation("", "表\xa01.使用 ResNet-110 [1], 、對所有殘差單元"),
            "表\xa01. 使用 ResNet-110 [1], 對所有殘差單元",
        )
        self.assertEqual(
            batching.clean_output_punctuation("", "<style id='1'>表 1.</style><style id='2'>使用</style> [1], ，測試"),
            "<style id='1'>表 1.</style><style id='2'> 使用</style> [1], 測試",
        )
        self.assertEqual(
            batching.clean_output_punctuation("", "圖 2.說明 [2, 3], 、結果"),
            "圖 2. 說明 [2, 3], 結果",
        )
        self.assertEqual(
            batching.clean_output_punctuation("", "見 {v1} 、，說明"),
            "見 {v1} ，說明",
        )

    def test_leaves_code_urls_decimals_untouched(self):
        s = "數值 1.5 與 https://example.com/a,b 以及 <code>a = [1], 、</code> 維持不變"
        self.assertEqual(batching.clean_output_punctuation("", s), s)
        self.assertEqual(batching.clean_output_punctuation("", "v1.0.1發布"), "v1.0.1發布")


class ProseAndLayoutTests(unittest.TestCase):
    def test_drop_subsumed_absorbs_low_conf_duplicate_edge(self):
        holder = _box([68.12, 441.62, 300.09, 694.32], 0.618, "plain text")
        dup = _box([69.58, 442.51, 303.81, 496.20], 0.328, "plain text")
        out = lf._drop_subsumed([holder, dup], [], _rect)
        self.assertEqual(len(out), 1)
        r = _rect(out[0])
        self.assertAlmostEqual(r[2], 303.81, places=2)
        self.assertAlmostEqual(out[0][1], 0.618, places=3)

    def test_drop_subsumed_does_not_absorb_distant_or_high_conf_box(self):
        a = _box([60, 100, 250, 200], 0.70, "plain text")
        b = _box([62, 102, 248, 150], 0.65, "plain text")
        out = lf._drop_subsumed([a, b], [], _rect)
        self.assertEqual(len(out), 2)

    def test_item_marker_supports_paren_arabic(self):
        self.assertEqual(lf._item_marker("(1) First item"), ("paren_arabic", 1))
        self.assertEqual(lf._item_marker("(2) Second item"), ("paren_arabic", 2))
        self.assertEqual(lf._item_marker("(3) Third item"), ("paren_arabic", 3))
        self.assertIsNone(lf._item_marker("(1)"))

    def test_prose_bounds_recovers_clipped_trailing_ascii_word_and_tall_box(self):
        with fitz.open() as doc:
            pg = doc.new_page(width=612, height=792)
            # Build a tall prose box (>80pt) whose right edge cuts through `Cholesky` and `fruitful`.
            pg.insert_text((70, 200), "CPU direct solvers use native sparse Cholesky", fontsize=9)
            pg.insert_text((70, 260), "Short middle prose line here", fontsize=9)
            pg.insert_text((70, 310), "We are grateful to them for their fruitful", fontsize=9)
            words = pg.get_text("words")
            cholesky = next(w for w in words if w[4] == "Cholesky")
            fruitful = next(w for w in words if w[4] == "fruitful")
            cut_x = max(cholesky[2], fruitful[2]) - 4.0
            tall = [_box([68, 185, cut_x, 320], 0.8, "plain text")]
            out = pb.clean_boxes(pg, tall)
            r = _rect(out[0])
            self.assertGreater(r[2], cholesky[2])
            self.assertGreater(r[2], fruitful[2])

    def test_prose_bounds_does_not_cross_into_adjacent_column_table(self):
        with fitz.open() as doc:
            pg = doc.new_page(width=612, height=792)
            pg.insert_text((70, 200), "Native sparse Cholesky", fontsize=9)
            w = next(x for x in pg.get_text("words") if x[4] == "Cholesky")
            boxes = [
                _box([68, 185, w[2] - 3.0, 215], 0.8, "plain text"),
                _box([w[2] - 2.0, 185, 400, 215], 0.9, "table"),
            ]
            out = pb.clean_boxes(pg, boxes)
            self.assertAlmostEqual(_rect(out[0])[2], w[2] - 3.0, places=2)

    def test_pin_table_values_skips_tight_prose_tail_tokens(self):
        # Simulate `LS [Smith and Schaefer 2015]` where gap between `Schaefer` and `2015]` is only 1.6pt.
        lines = [
            (50, 100, 172, 107, "LS [Smith and Schaefer 2015]"),
            (50, 110, 90, 117, "Slit-Saddle 5K"),
            (200, 100, 230, 107, "2.1296"),
            (240, 100, 270, 107, "215.1"),
            (200, 110, 230, 117, "2.0576"),
            (240, 110, 270, 117, "913.7"),
        ]
        words = [
            (50, 100, 62, 107, "LS"), (64, 100, 88, 107, "[Smith"), (90, 100, 102, 107, "and"),
            (104, 100, 155.5, 107, "Schaefer"), (157.1, 100, 171.6, 107, "2015]"),
            (50, 110, 79.3, 117, "Slit-Saddle"), (80.9, 110, 88.0, 117, "5K"),
        ]
        out = lf._pin_table_values([_as_box((48, 95, 280, 125), "table")], lines, words, _rect, _as_box)
        pins = [_rect(b) for b in out[1:]]
        # The 4 pure-number cells stay pinned, while tight prose tails `2015]` / `5K` are NOT cut out.
        self.assertEqual(len(pins), 4)
        self.assertFalse(any(r[0] < 180 for r in pins))

    def test_pin_table_values_pins_float_sentinels_without_matching_prose(self):
        lines = [
            (50, 100, 100, 107, "Method A"),
            (150, 100, 165, 107, "84.67"),
            (180, 100, 192, 107, "nan"),
            (180, 110, 192, 117, "inf"),
            (180, 120, 196, 127, "-inf"),
            (180, 130, 196, 137, "NaN"),
            (50, 140, 120, 147, "banana infant"),
        ]
        out = lf._pin_table_values([_as_box((48, 95, 210, 152), "table")], lines, [], _rect, _as_box)
        pins = [_rect(b) for b in out[1:]]
        self.assertEqual(len(pins), 5)
        self.assertFalse(any(r[1] >= 139 for r in pins))

    def test_pin_table_values_pins_camelcase_method_identifiers_not_prose(self):
        lines = [
            (50, 100, 110, 107, "Method"),
            (50, 110, 100, 117, "DiagNewton"),
            (50, 120, 100, 127, "NePO-Multi"),
            (50, 130, 100, 137, "ExactGalBPX"),
            (50, 140, 100, 147, "flip_patch"),
            (50, 150, 120, 157, "Training Steps"),
            (50, 160, 120, 167, "Slit-Saddle 5K"),
        ]
        out = lf._pin_table_values([_as_box((48, 95, 140, 175), "table")], lines, [], _rect, _as_box)
        pins = [_rect(b) for b in out[1:]]
        self.assertEqual(len(pins), 4)
        self.assertTrue(all(110 <= r[1] <= 143 and r[3] <= 147 for r in pins))

    def test_pin_table_values_pins_mixed_ident_and_numeric_rows(self):
        self.assertTrue(lf._is_non_prose_table_line("NePO-Multi 0.998"))
        self.assertTrue(lf._is_non_prose_table_line("NePO-Multi 0.430 -0.760 -7.683 0.573 -3.289 -1.845"))
        self.assertTrue(lf._is_non_prose_table_line("ExactGalBPX / DiagN"))
        self.assertFalse(lf._is_non_prose_table_line("SLIM + Barrier-LS [Smith and Schaefer 2015]"))
        self.assertFalse(lf._is_non_prose_table_line("Slit-Saddle 5K"))
        lines = [
            (99.54, 129.09, 167.83, 137.14, "NePO-Multi 0.998"),
            (99.54, 161.89, 167.83, 169.94, "NePO-Multi 0.964"),
            (99.54, 194.69, 167.83, 202.73, "NePO-Multi 0.799"),
            (99.54, 234.75, 294.04, 244.73, "NePO-Multi 0.430 -0.760 -7.683 0.573 -3.289 -1.845"),
            (51.81, 250.0, 171.61, 256.5, "SLIM + Barrier-LS [Smith and Schaefer 2015]"),
        ]
        out = lf._pin_table_values([_as_box((49, 111, 297, 266), "table")], lines, [], _rect, _as_box)
        pins = [_rect(b) for b in out[1:]]
        self.assertEqual(len(pins), 4)
        self.assertTrue(any(r[2] > 293.0 and 236.0 <= r[1] <= 238.0 for r in pins))

    def test_real_corpus_boxes_recover_cholesky_increased_fruitful_and_paren_list(self):
        src_s3 = _find_source("supp03")
        src_e9 = _find_source("ext09")
        src_s1 = _find_source("sealed-01")
        if not (src_s3 and src_e9 and src_s1):
            self.skipTest("local corpus PDFs unavailable")
        with fitz.open(src_s3) as d:
            pg = d[5]
            pl = lf.page_lines(pg)
            raw = [
                _box([68.12, 441.62, 300.09, 694.32], 0.618),
                _box([69.58, 442.51, 303.81, 496.20], 0.328),
                _box([328.76, 290.17, 580.97, 608.52], 0.397),
            ]
            out = pb.clean_boxes(pg, lf._split_numbered_items(lf._drop_subsumed(raw, pl, _rect), pl, _rect, _as_box))
            texts = [pg.get_textbox(fitz.Rect(_rect(b))) for b in out]
            self.assertTrue(any("Native sparse Cholesky" in t.replace("\n", " ") for t in texts))
            self.assertTrue(any(t.lstrip().startswith("(1)") for t in texts))
            self.assertTrue(any(t.lstrip().startswith("(2)") for t in texts))
            self.assertTrue(any(t.lstrip().startswith("(3)") for t in texts))
        with fitz.open(src_e9) as d:
            pg = d[0]
            out = pb.clean_boxes(pg, [
                _box([84.38, 262.56, 532.51, 444.80], 0.417),
                _box([85.63, 377.34, 537.10, 405.97], 0.604),
            ])
            self.assertIn("increased", pg.get_textbox(fitz.Rect(_rect(out[0]))))
        with fitz.open(src_s1) as d:
            pg = d[9]
            out = pb.clean_boxes(pg, [_box([126.98, 556.01, 497.87, 580.43], 0.839)])
            r = _rect(out[0])
            self.assertLess(r[0], 108.0)
            self.assertGreater(r[2], 504.0)
            txt = pg.get_textbox(fitz.Rect(r))
            self.assertIn("Acknowledgements", txt)
            self.assertIn("comments", txt)
            self.assertIn("fruitful", txt)

    def test_sealed01_p10_left_clip_recovers_runin_heading_and_comments(self):
        src_s1 = _find_source("sealed-01")
        if not src_s1:
            self.skipTest("local sealed-01 corpus PDF unavailable")
        with fitz.open(src_s1) as d:
            pg = d[9]
            out = pb.clean_boxes(pg, [_box([126.98, 556.01, 497.87, 580.43], 0.839)])
            r = _rect(out[0])
            self.assertLess(r[0], 108.0)
            self.assertGreater(r[2], 504.0)
            txt = pg.get_textbox(fitz.Rect(r)).replace("\n", " ")
            self.assertIn("Acknowledgements", txt)
            self.assertIn("comments", txt)
            self.assertIn("fruitful", txt)


class ReflowAndLinksTests(unittest.TestCase):
    def test_rejoin_wrapped_tokens_on_real_cases(self):
        s3_src = _find_source("supp03")
        ax2_src = _find_source("ax02")
        s3_tgt = R14 / "r15_live_final" / "docs" / "supp03" / "translated.pdf"
        ax2_tgt = R14 / "replay_r15" / "all27" / "ax02.pdf"
        if not (s3_src and ax2_src and s3_tgt.is_file() and ax2_tgt.is_file()):
            self.skipTest("local R15 artifacts unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            t1 = Path(tmp) / "s3.pdf"
            t1.write_bytes(s3_tgt.read_bytes())
            with fitz.open(s3_src) as sd, fitz.open(t1) as td:
                n = reflow._rejoin_wrapped_tokens(sd[5], td[5])
                self.assertGreater(n, 0)
                txt = td[5].get_text("text")
                self.assertRegex(txt, r"wall[\s\xa0]*\n[\s\xa0]*time")
                # Confirm inline superscript `−1` in `2.4×10^−1` stays shifted consistently with `2.4×10`.
                chars = {
                    chr(c[0]): c[2][0]
                    for sp in td[5].get_texttrace()
                    for c in sp["chars"]
                    if 395 <= c[2][1] <= 406 and 405 <= c[2][0] <= 450
                }
                self.assertIn("0", chars)
                self.assertIn("−", chars)
                self.assertAlmostEqual(chars["−"] - chars["0"], 4.29, delta=0.25)

            t2 = Path(tmp) / "ax2.pdf"
            t2.write_bytes(ax2_tgt.read_bytes())
            with fitz.open(ax2_src) as sd, fitz.open(t2) as td:
                n = reflow._rejoin_wrapped_tokens(sd[7], td[7])
                self.assertGreater(n, 0)
                txt = td[7].get_text("text")
                self.assertIn("(c)", txt)
                self.assertNotIn("(\nc)", txt)

    def test_restore_navigation_eliminates_three_empty_goto_links(self):
        cases = [("ax10", 0, 7, 1, "表 I"), ("supp02", 3, 5, 3, "4請參閱"), ("supp02", 8, 24, 8, "NumPY")]
        for slug, pno, lidx, dest_p, needle in cases:
            src_p = _find_source(slug)
            tgt_p = R14 / "replay_r15" / "all27" / f"{slug}.pdf"
            if not (src_p and tgt_p.is_file()):
                self.skipTest(f"missing {slug} artifact")
            with fitz.open(src_p) as sd, fitz.open(tgt_p) as td:
                pdf_style.restore_navigation(sd, td, columns=1, selected={pno})
                links = td[pno].get_links()
                ln = links[lidx]
                self.assertTrue(td[pno].get_textbox(ln["from"] + (-1, -1, 1, 1)).strip())
                self.assertEqual(ln["page"], dest_p)
                to = ln["to"]
                snip = td[dest_p].get_textbox(fitz.Rect(max(0, to.x - 10), max(0, to.y - 10), to.x + 260, to.y + 60))
                self.assertIn(needle, snip)

    def test_restore_runin_heading_gaps_restores_collapsed_gap_and_respects_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_path = Path(tmp) / "src.pdf"
            tp_path = Path(tmp) / "tgt.pdf"
            with fitz.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((108.0, 560.0), "Acknowledgements", fontsize=10, fontname="hebo")
                sp.insert_text((212.0, 560.0), "We are grateful to collaborators for fruitful comments.", fontsize=10, fontname="helv")
                sp.insert_text((108.0, 590.0), "Note:", fontsize=10, fontname="hebo")
                sp.insert_text((135.0, 590.0), "Colon-ended heading stays untouched.", fontsize=10, fontname="helv")
                sd.save(sp_path)
            with fitz.open() as td:
                probe = td.new_page(width=612, height=792)
                probe.insert_text((108.0, 560.0), "Thanks", fontsize=10, fontname="hebo")
                tail_x = probe.get_text("words")[0][2]
                td.delete_page(0)
                tp2 = td.new_page(width=612, height=792)
                td.xref_set_key(tp2.xref, "Resources", "<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> /F2 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >>")
                stream2 = (
                    f"BT /F1 10 Tf 108 232 TD (Thanks) Tj ET\n"
                    f"BT /F2 10 Tf {tail_x:.3f} 232 TD (We are grateful for feedback.) Tj ET\n"
                    f"BT /F1 10 Tf 108 202 TD (Note:) Tj ET\n"
                    f"BT /F2 10 Tf 134 202 TD (Unchanged colon note.) Tj ET\n"
                ).encode("ascii")
                s_xr = td.get_new_xref()
                td.update_object(s_xr, "<<>>")
                td.update_stream(s_xr, stream2)
                td.xref_set_key(tp2.xref, "Contents", f"{s_xr} 0 R")
                td.save(tp_path)
            with fitz.open(sp_path) as sd, fitz.open(tp_path) as td:
                n = reflow._restore_runin_heading_gaps(sd[0], td[0])
                self.assertEqual(n, 1)
                spans = [
                    (s["text"].strip(), s["bbox"])
                    for b in td[0].get_text("dict")["blocks"]
                    for ln in b.get("lines", [])
                    for s in ln["spans"]
                    if s["text"].strip()
                ]
                thanks = next(bb for tx, bb in spans if tx == "Thanks")
                body = next(bb for tx, bb in spans if tx.startswith("We are grateful"))
                note = next(bb for tx, bb in spans if tx == "Note:")
                note_body = next(bb for tx, bb in spans if tx.startswith("Unchanged colon"))
                self.assertGreaterEqual(body[0] - thanks[2], 6.0)
                self.assertLessEqual(body[2], 504.5)
                self.assertAlmostEqual(note_body[0], 134.0, delta=0.2)
                self.assertGreater(note[2], 108.0)

    def test_restore_runin_heading_gaps_real_sealed01_p10(self):
        src_s1 = _find_source("sealed-01")
        tgt_s1 = R14 / "r16_final_patch_live" / "docs" / "sealed-01" / "translated.pdf"
        if not (src_s1 and tgt_s1.is_file()):
            self.skipTest("local sealed-01 R16 artifact unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "s1.pdf"
            t.write_bytes(tgt_s1.read_bytes())
            with fitz.open(src_s1) as sd, fitz.open(t) as td:
                n = reflow._restore_runin_heading_gaps(sd[9], td[9])
                self.assertGreater(n, 0)
                spans = [
                    (s["text"].strip(), s["bbox"])
                    for b in td[9].get_text("dict", clip=fitz.Rect(98, 545, 515, 592))["blocks"]
                    for ln in b.get("lines", [])
                    for s in ln["spans"]
                    if s["text"].strip()
                ]
                head = next(bb for tx, bb in spans if "致謝" in tx)
                body = next(bb for tx, bb in spans if "我們感謝" in tx)
                self.assertGreaterEqual(body[0] - head[2], 5.5)
                self.assertLessEqual(max(bb[2] for _, bb in spans), 505.0)
                self.assertGreaterEqual(head[0], 107.0)


class BooktabsTableHeaderTests(unittest.TestCase):
    def test_split_merged_header_tokens_handles_spaces_and_parens_conservatively(self):
        import table_cells as tc

        def mk_glyphs(text, start_x=200.0, sz=6.0):
            gs = []
            x = start_x
            for ch in text:
                w = 0.25 * sz if ch.isspace() else (sz if ord(ch) > 127 else 0.55 * sz)
                gs.append({"ch": ch, "x0": x, "x1": x + w, "y0": 10.0, "y1": 16.0, "oy": 15.0, "ox": x, "size": sz})
                x += w
            return gs

        segs = tc._split_merged_header_tokens(mk_glyphs("時間（ms）翻轉\xa0交叉\xa0SG"), 4)
        self.assertIsNotNone(segs)
        self.assertEqual(["".join(g["ch"] for g in s) for s in segs], ["時間（ms）", "翻轉", "交叉", "SG"])

        segs2 = tc._split_merged_header_tokens(mk_glyphs("時間（ms）翻轉（SG）"), 2)
        self.assertIsNotNone(segs2)
        self.assertEqual(["".join(g["ch"] for g in s) for s in segs2], ["時間（ms）", "翻轉（SG）"])

        # Ambiguous token count must abstain (return None) rather than guess.
        self.assertIsNone(tc._split_merged_header_tokens(mk_glyphs("一欄\xa0二欄"), 3))

        compact = mk_glyphs("時間（毫秒）翻轉交叉")
        self.assertEqual(
            ["".join(g["ch"] for g in s) for s in tc._split_merged_header_by_slots(compact, [1, 2, 3], [0, 35, 55, 78, 100])],
            ["時間（毫秒）", "翻轉", "交叉"],
        )

    def test_stacked_booktabs_tables_split_and_headers_align_to_source_columns(self):
        import table_cells as tc

        s3_src = _find_source("supp03")
        s3_tgt = R14 / "r16_live_final" / "docs" / "supp03" / "translated.pdf"
        if not (s3_src and s3_tgt.is_file()):
            self.skipTest("local supp03 R16 artifact unavailable")
        with fitz.open(s3_src) as sd, fitz.open(s3_tgt) as td:
            sp, tp = sd[10], td[10]
            tbls = tc.infer_tables(sp)
            self.assertEqual(len(tbls), 4)
            self.assertTrue(all(not t.has_vrules for t in tbls))
            out_s, edits, _unres = tc.fix_page(tp.read_contents(), sp, tp)
            self.assertGreater(edits, 0)
            with fitz.open(s3_tgt) as td2:
                pg = td2[10]
                xr = pg.get_contents()
                td2.update_stream(xr[0], out_s)
                for x in xr[1:]:
                    td2.update_stream(x, b"")
                buf = td2.tobytes()
            with fitz.open(stream=buf, filetype="pdf") as td3:
                tp3 = td3[10]
                spans = {
                    s["text"].strip(): s["bbox"]
                    for b in tp3.get_text("dict", clip=fitz.Rect(50, 340, 296, 355))["blocks"]
                    for ln in b.get("lines", [])
                    for s in ln["spans"]
                    if s["text"].strip()
                }
                self.assertIn("SG", spans)
                sg_cx = 0.5 * (spans["SG"][0] + spans["SG"][2])
                self.assertAlmostEqual(sg_cx, 290.02, delta=1.5)
                self.assertIn("翻轉", spans)
                self.assertGreater(spans["翻轉"][0], 242.0)
                self.assertLess(spans["翻轉"][2], 259.0)
                self.assertIn("交叉", spans)
                self.assertGreater(spans["交叉"][0], 262.0)
                self.assertLess(spans["交叉"][2], 282.0)

    def test_unruled_booktabs_multi_row_body_band_not_vertically_respaced(self):
        import table_cells as tc

        s3_src = _find_source("supp03")
        s3_tgt = R14 / "replay_r15" / "all27" / "supp03.pdf"
        if not (s3_src and s3_tgt.is_file()):
            self.skipTest("local supp03 R15 artifact unavailable")
        with fitz.open(s3_src) as sd, fitz.open(s3_tgt) as td:
            sp, tp = sd[10], td[10]
            out_s, _edits, _unres = tc.fix_page(tp.read_contents(), sp, tp)
            with fitz.open(s3_tgt) as td2:
                pg = td2[10]
                xr = pg.get_contents()
                td2.update_stream(xr[0], out_s)
                for x in xr[1:]:
                    td2.update_stream(x, b"")
                buf = td2.tobytes()
            with fitz.open(stream=buf, filetype="pdf") as td3:
                tp3 = td3[10]
                # All numeric columns on `SLIM + Scaffold` row (`2.1486`, `196.7`, `0`, `2†`, `0`)
                # must stay horizontally aligned on one row band (~377.7-377.9) without vertical scrambling.
                ys = {}
                for w in tp3.get_text("words", clip=fitz.Rect(180, 372, 296, 386)):
                    if w[4] in ("2.1486", "196.7", "2†"):
                        ys[w[4]] = 0.5 * (w[1] + w[3])
                self.assertEqual(set(ys.keys()), {"2.1486", "196.7", "2†"})
                self.assertLess(max(ys.values()) - min(ys.values()), 1.5)


if __name__ == "__main__":
    unittest.main()
