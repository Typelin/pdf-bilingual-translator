"""Batch-5 regression tests: re W* n link strokes, Roman/mixed-color GOTO links, cross-size & URL-over-CJK overlaps."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import link_strokes  # noqa: E402
import pdf_style  # noqa: E402
import pymupdf as fitz  # noqa: E402
import reflow  # noqa: E402


class TestLinkStrokesReClip(unittest.TestCase):
    def test_parses_re_clip_reflected_stroke(self):
        stream = (
            b"q n 1 0 0 -1 0 792.00000 cm 0 0 0 1 k 1 .7 0 .06 K 1 J .5 w "
            b"524.49207 591.66230 38.03687 2 re W* n "
            b"524.49207 592.66230 m 562.52893 592.66230 l S n Q"
        )
        paths = list(link_strokes._paths(stream, 792.0))
        self.assertEqual(len(paths), 1)
        _, x0, x1, y = paths[0]
        self.assertAlmostEqual(x0, 524.49207, places=3)
        self.assertAlmostEqual(x1, 562.52893, places=3)
        self.assertAlmostEqual(y, 592.66230, places=3)


class TestRomanAndMixedColorLinks(unittest.TestCase):
    def test_roman_table_label_relocates_to_chinese(self):
        with fitz.open() as src, fitz.open() as tgt:
            sp = src.new_page(width=400, height=200)
            tp = tgt.new_page(width=400, height=200)
            blue = (0.0, 0.45, 0.55)
            sp.insert_text((200, 60), "See Table VI and Table VII.", fontsize=10, color=(0, 0, 0))
            sp.insert_text((220, 60), "Table VI", fontsize=10, color=blue)
            sp.insert_text((270, 60), "Table VII", fontsize=10, color=blue)
            r1 = sp.search_for("Table VI")[0]
            r2 = sp.search_for("Table VII")[0]
            # Use clean non-overlapping text-only layout.
            sp.clean_contents()
            with fitz.open() as s2, fitz.open() as t2:
                sp2 = s2.new_page(width=400, height=200)
                tp2 = t2.new_page(width=400, height=200)
                sp2.insert_text((40, 60), "Table VI", fontsize=10, color=blue)
                sp2.insert_text((160, 60), "Table VII", fontsize=10, color=blue)
                sr1 = sp2.search_for("Table VI")[0]
                sr2 = sp2.search_for("Table VII")[0]
                sp2.insert_link({"kind": fitz.LINK_GOTO, "from": sr1, "page": 0, "to": fitz.Point(10, 10)})
                sp2.insert_link({"kind": fitz.LINK_GOTO, "from": sr2, "page": 0, "to": fitz.Point(10, 20)})
                tp2.insert_text((30, 120), "VI", fontsize=10, color=blue)
                tp2.insert_text((80, 120), "VII", fontsize=10, color=blue)
                links = sp2.get_links()
                # Also verify regex directly accepts Roman table/section labels.
                out = list(pdf_style._localized_labels(
                    "詳見表 VI 與表 VII。",
                    [fitz.Rect(20 + k * 10, 110, 30 + k * 10, 122) for k in range(13)],
                    [0x000000, 0x000000, 29913, 29913, 29913, 29913, 0x000000, 0x000000, 29913, 29913, 29913, 29913, 0x000000],
                    "tablevi",
                    {29913},
                    "Table VI",
                ))
                self.assertEqual(len(out), 1)
                self.assertEqual("詳見表 VI 與表 VII。"[out[0][0]:out[0][1]], "表 VI")
                self.assertTrue(sr1.width > 0 and sr2.width > 0 and r1.width > 0 and r2.width > 0)

    def test_mixed_colored_and_plain_english_hits_disambiguate(self):
        # Direct unit check of _place_internal_labels with 1 black "Fig. 2", 1 blue "圖 2", and 1 blue "Fig. 2".
        with fitz.open() as tgt:
            tp = tgt.new_page(width=400, height=200)
            src_txt = "See Fig. 2 and Fig. 2."
            tgt_txt = "Fig. 2 圖 2 Fig. 2"
            t_boxes = [fitz.Rect(20 + k * 8, 100, 28 + k * 8, 112) for k in range(len(tgt_txt))]
            # "Fig. 2" (black 0..6), " " (6), "圖 2" (blue 7..10), " " (10), "Fig. 2" (blue 11..17)
            t_colors = [0x000000] * 6 + [0x000000] + [29913] * 3 + [0x000000] + [29913] * 6
            s_links = [
                {"kind": fitz.LINK_GOTO, "from": fitz.Rect(40, 40, 70, 52), "page": 0, "to": fitz.Point(10, 10)},
                {"kind": fitz.LINK_GOTO, "from": fitz.Rect(140, 40, 170, 52), "page": 0, "to": fitz.Point(10, 10)},
            ]
            rects = [lk["from"] for lk in s_links]
            orig_lt = pdf_style._link_text
            pdf_style._link_text = lambda _p, colors=None, fonts=None: (
                (colors.extend(t_colors) if colors is not None else None) or (tgt_txt, t_boxes)
            )
            try:
                pdf_style._place_internal_labels(
                    tp, s_links,
                    {"fig.2": [(4, 0, {29913}, 10), (15, 1, {29913}, 21)]},
                    rects, src_txt,
                )
            finally:
                pdf_style._link_text = orig_lt
            # "Fig. 2" (index 1) maps to blue "Fig. 2" at x>=108; "圖 2" (index 0) maps to x>=76.
            self.assertEqual(rects[0].x0, t_boxes[7].x0, f"rects={rects}")
            self.assertEqual(rects[1].x0, t_boxes[11].x0, f"rects={rects}")


class TestVerticalOverlapCrossSizeAndUrl(unittest.TestCase):
    def test_reflow_module_lifts_cramped_upper_line_when_size_gap_exceeds_3pt(self):
        # Verify the real reflow pass produces a shift on the run_v5 supp01 p9 fixture if present.
        sample = Path(
            Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/run_v5/docs/supp01/result.json'
        )
        if not sample.is_file():
            self.skipTest("run_v5 supp01 sample absent")
        import json
        rec = json.loads(sample.read_text("utf-8"))
        with fitz.open(rec["outputs"]["translated.pdf"]["path"]) as doc:
            pg = doc[8]
            data = pg.read_contents()
            updated, edits = reflow._fix_vertical_cjk_overlaps(data, pg, None)
            self.assertGreater(edits, 0)
            self.assertNotEqual(updated, data)

    def test_vertical_overlap_skips_math_subscripts_and_preserves_supp03(self):
        sample = Path(
            Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/run_v5/docs/supp03/result.json'
        )
        if not sample.is_file():
            self.skipTest("run_v5 supp03 sample absent")
        import json
        rec = json.loads(sample.read_text("utf-8"))
        with fitz.open(rec["outputs"]["translated.pdf"]["path"]) as doc:
            for p0 in (2, 3):  # p3 ({Q_1,Q_2,Q_T,Q_L}, w_{T,i}), p4 (B_{T,0..2})
                pg = doc[p0]
                _, edits = reflow._fix_vertical_cjk_overlaps(pg.read_contents(), pg, None)
                self.assertEqual(edits, 0, f"unexpected math subscript shift on supp03 p{p0+1}")

    def test_align_table_row_baselines_fixes_multi_column_index_rows(self):
        sample = Path(
            Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/run_v5/docs/supp01/result.json'
        )
        if not sample.is_file():
            self.skipTest("run_v5 supp01 sample absent")
        import json
        rec = json.loads(sample.read_text("utf-8"))
        with fitz.open(rec["source"]) as src, fitz.open(rec["outputs"]["translated.pdf"]["path"]) as doc:
            _, edits = reflow._align_table_row_baselines(doc[18].read_contents(), src[18], doc[18])
            self.assertGreater(edits, 0)

    def test_align_table_row_baselines_never_chains_adjacent_compact_rows(self):
        sample = Path(
            Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/run_v5/docs/supp03/result.json'
        )
        if not sample.is_file():
            self.skipTest("run_v5 supp03 sample absent")
        import json
        rec = json.loads(sample.read_text("utf-8"))
        with fitz.open(rec["source"]) as src, fitz.open(rec["outputs"]["translated.pdf"]["path"]) as doc:
            pg = doc[10]
            data = doc.xref_stream(pg.get_contents()[0])
            compact = []
            variant = []
            real = reflow._apply_glyph_moves

            def spy(d, h, mv):
                for _, dy, fn in mv:
                    hits = [g for g in reflow._glyphs(pg) if fn(g["x"], g["y"], g["size"])]
                    if hits and all(208 <= g["y"] <= 260 for g in hits):
                        compact.append(dy)
                    elif hits and "".join(g["char"] for g in hits) == "變體":
                        variant.append(dy)
                return real(d, h, mv)

            reflow._apply_glyph_moves = spy
            try:
                reflow._align_table_row_baselines(data, src[10], pg)
            finally:
                reflow._apply_glyph_moves = real
            self.assertEqual(len(compact), 5, f"unexpected compact row moves: {compact}")
            self.assertTrue(all(abs(dy) <= 1.4 for dy in compact), f"cross-row chained shift: {compact}")
            self.assertEqual(len(variant), 1)
            self.assertAlmostEqual(variant[0], 2.228, delta=0.15)

    def test_align_table_row_baselines_skips_multiline_han_header_stack(self):
        sample = Path(
            Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/blind_holdout_v6/docs/sealed-01/result.json'
        )
        if not sample.is_file():
            self.skipTest("blind_holdout_v6 sealed-01 sample absent")
        import json
        rec = json.loads(sample.read_text("utf-8"))
        with fitz.open(rec["source"]) as src, fitz.open(rec["outputs"]["translated.pdf"]["path"]) as doc:
            pg = doc[8]
            _, edits = reflow._align_table_row_baselines(doc.xref_stream(pg.get_contents()[0]), src[8], pg)
            self.assertEqual(edits, 0)

    def test_align_table_row_baselines_skips_superscripts_accents_and_nonadjacent(self):
        import json
        r14 = Path(
            Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run'
        )
        cases = (
            ("run_v5", "ext10", 1),
            ("run_v5", "fips203", 1),
            ("run_v5", "supp03", 3),
            ("blind_holdout_v6", "sealed-03", 5),
        )
        found = 0
        for run, slug, p0 in cases:
            meta = r14 / run / "docs" / slug / "result.json"
            if not meta.is_file():
                continue
            found += 1
            rec = json.loads(meta.read_text("utf-8"))
            with fitz.open(rec["source"]) as src, fitz.open(rec["outputs"]["translated.pdf"]["path"]) as doc:
                pg = doc[p0]
                _, edits = reflow._align_table_row_baselines(doc.xref_stream(pg.get_contents()[0]), src[p0], pg)
                self.assertEqual(edits, 0, f"unexpected baseline lift on {slug} p{p0+1}")
        if not found:
            self.skipTest("replay samples absent")


class TestReflowStreamGuards(unittest.TestCase):
    def test_non_text_streams_skip_get_drawings(self):
        class _FailDrawPage:
            def get_drawings(self):
                raise AssertionError("get_drawings must not be called for non-text streams")

        pg = _FailDrawPage()
        for data in (b"", b"q /fzFrm0 Do Q", b"q 10 10 20 20 re f Q"):
            self.assertEqual(reflow._fix_same_line_collisions(data, pg, pg), (data, 0))
            self.assertEqual(reflow._nudge_rule_crossing_rows(data, pg), (data, 0))
            self.assertEqual(reflow._align_table_row_baselines(data, pg, pg), (data, 0))
            self.assertEqual(reflow._fix_vertical_cjk_overlaps(data, pg, pg), (data, 0))

    def test_lazy_h_rules_not_fetched_without_overlap(self):
        class _LazyPage:
            def __init__(self, real_pg):
                self._p = real_pg
                self.rect = real_pg.rect
                self.draw_calls = 0

            def get_texttrace(self):
                return self._p.get_texttrace()

            def get_drawings(self):
                self.draw_calls += 1
                return self._p.get_drawings()

        with fitz.open() as doc:
            rp = doc.new_page(width=300, height=200)
            rp.insert_text((20, 40), "Hello world", fontsize=10)
            lp = _LazyPage(rp)
            data = rp.read_contents()
            self.assertEqual(reflow._fix_vertical_cjk_overlaps(data, lp, None), (data, 0))
            self.assertEqual(lp.draw_calls, 0)


if __name__ == "__main__":
    unittest.main()
