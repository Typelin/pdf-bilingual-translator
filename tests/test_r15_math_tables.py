"""Regression tests for r15 blocking fixes: inline math integrity, table cell constraints,
prose vs underscore identifier masking, math-font numeric punctuation demotion, and
protection of verified display math / algorithms / dark headers.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import batching  # noqa: E402
import font_unshare  # noqa: E402
import formula_groups  # noqa: E402
import table_cells  # noqa: E402
import word_boundaries  # noqa: E402

R14 = Path(Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run')
REPLAY_5E = R14 / "replay_fixes5e" / "all27"


def _corpus_pair(slug: str) -> tuple[Path, Path] | None:
    for grp in ("run_v5", "blind_holdout_v6"):
        rj = R14 / grp / "docs" / slug / "result.json"
        if rj.is_file():
            doc_id = json.loads(rj.read_text("utf-8"))["doc_id"]
            src = R14 / grp / "library" / doc_id / "original.pdf"
            tgt = REPLAY_5E / f"{slug}.pdf"
            if src.is_file() and tgt.is_file():
                return src, tgt
    return None


def _single_page_engine_input(src: Path, pno: int) -> tuple[list, pymupdf.Document]:
    with tempfile.TemporaryDirectory() as td:
        sub = Path(td) / "one.pdf"
        dst = Path(td) / "one_in.pdf"
        with pymupdf.open(src) as doc:
            out = pymupdf.open()
            out.insert_pdf(doc, from_page=pno - 1, to_page=pno - 1)
            out.save(sub)
        plans: dict = {}
        font_unshare.unshare_fonts(sub, dst, groups=plans)
        raw = dst.read_bytes()
    return plans.get(0, []), pymupdf.open(stream=raw, filetype="pdf")


class R15MaskingTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop(word_boundaries.ENV_UNDERSCORES, None)

    def test_prose_with_placeholders_not_masked_when_source_has_no_pair(self):
        os.environ[word_boundaries.ENV_UNDERSCORES] = json.dumps(["slim_solve", "flip_patch", "2d_simple"])
        prose = "the residual{v23}still grows; Newton{v15}moves{v16}adjacent; general{v10}data; J-shaped{v20}curves"
        masked, mapping = batching.mask_identifiers(prose)
        self.assertEqual(masked, prose)
        self.assertEqual(mapping, {})

        code = "call igl.slim{v9}precompute, slim{v10}solve, flip{v11}patch, 2d{v13}simple"
        masked_c, map_c = batching.mask_identifiers(code)
        self.assertEqual(masked_c, "call [[ID0]], [[ID1]], [[ID2]], [[ID3]]")
        self.assertEqual(batching.restore_identifiers(masked_c, map_c), (code, True))

    def test_empty_source_evidence_disables_nondotted_ph_join_masking(self):
        os.environ[word_boundaries.ENV_UNDERSCORES] = "[]"
        text = "alpha{v1}beta and pkg.mod{v2}fn"
        masked, mapping = batching.mask_identifiers(text)
        self.assertIn("alpha{v1}beta", masked)
        self.assertIn("[[ID0]]", masked)
        self.assertEqual(batching.restore_identifiers(masked, mapping), (text, True))


class R15CorpusRegressionTests(unittest.TestCase):
    def test_case_a_ax02_p2_transpose_and_eq1(self):
        pair = _corpus_pair("ax02")
        if not pair:
            self.skipTest("optional r14 corpus not present")
        src, tgt = pair
        groups, eng_doc = _single_page_engine_input(src, 2)
        eng_doc.close()
        texts = ["".join(r.text for r in g.runs) for g in groups]
        self.assertTrue(any("p0=(x0,y0)T" in t for t in texts), texts)
        self.assertTrue(any("p1=(x1,y1)T" in t for t in texts), texts)
        # Protect Eq (1) display box pixel fidelity on Batch-5e baseline.
        with pymupdf.open(src) as sd, pymupdf.open(tgt) as td:
            eq_word = next(w for w in sd[1].get_text("words") if w[4] == "(1)" and w[0] > 400)
            eq_rect = pymupdf.Rect(50, eq_word[1] - 18, eq_word[2] + 2, eq_word[3] + 18)
            sp = sd[1].get_pixmap(clip=eq_rect, dpi=216, colorspace=pymupdf.csGRAY)
            tp = td[1].get_pixmap(clip=eq_rect, dpi=216, colorspace=pymupdf.csGRAY)
            self.assertEqual(sp.samples, tp.samples, "ax02 p2 Eq (1) drifted from source")

    def test_case_b_supp03_p6_numeric_punct_and_wrapped_relation(self):
        pair = _corpus_pair("supp03")
        if not pair:
            self.skipTest("optional r14 corpus not present")
        src, _ = pair
        groups, eng_doc = _single_page_engine_input(src, 6)
        try:
            ops = formula_groups.order.parse_ops(eng_doc[0].read_contents())
            runs = formula_groups.read_runs(eng_doc[0], ops)
            leftover = sum(
                1 for i in range(1, len(runs) - 1)
                if runs[i].math and runs[i].text in (".", ",")
                and runs[i - 1].text[-1:].isdigit() and runs[i + 1].text[:1].isdigit()
            )
            self.assertEqual(leftover, 0, "math-font numeric decimal/comma still present")
        finally:
            eng_doc.close()
        texts = ["".join(r.text for r in g.runs) for g in groups]
        self.assertTrue(any("0.021→0.610" in t for t in texts), texts)
        self.assertTrue(any("cg" in t and len(t) <= 4 for t in texts), texts)

    def test_case_c_sealed01_p9_table3_and_header_symbols(self):
        pair = _corpus_pair("sealed-01")
        if not pair:
            self.skipTest("optional r14 corpus not present")
        src, tgt = pair
        groups, eng_doc = _single_page_engine_input(src, 9)
        eng_doc.close()
        texts = ["".join(r.text for r in g.runs) for g in groups]
        for sym in ("dmodel", "dff", "dk", "dv", "Pdrop"):
            self.assertTrue(any(sym == t for t in texts), f"missing atomic header symbol {sym}: {texts}")

        with pymupdf.open(src) as sd, pymupdf.open(tgt) as td:
            p = td[8]
            ref, = p.get_contents()
            new_data, edits, unres = table_cells.fix_page(td.xref_stream(ref), sd[8], p)
            self.assertGreater(edits, 0)
            self.assertEqual(unres, [])
            td.update_stream(ref, new_data)
            out_bytes = td.tobytes()
        with pymupdf.open(stream=out_bytes, filetype="pdf") as fixed:
            spans = fixed[8].get_texttrace()
            def box_of(substr: str, xmin: float, xmax: float, ymin: float, ymax: float):
                pts = [
                    (c[3], sp["size"])
                    for sp in spans
                    for c in sp["chars"]
                    if chr(c[0]) in substr and xmin <= c[3][0] <= xmax and ymin <= c[3][1] <= ymax
                ]
                if not pts:
                    return None
                return (
                    min(p[0][0] for p in pts), min(p[0][1] for p in pts),
                    max(p[0][2] for p in pts), max(p[0][3] for p in pts),
                    min(p[1] for p in pts),
                )
            b_params = box_of("參數", 468, 510, 128, 145)
            b_pow = box_of("×10", 468, 510, 140, 154)
            b_big = box_of("大型", 108, 145, 368, 386)
            b_steps = box_of("步數", 363, 398, 140, 154)
            self.assertIsNotNone(b_params)
            self.assertIsNotNone(b_pow)
            self.assertIsNotNone(b_big)
            self.assertIsNotNone(b_steps)
            self.assertLessEqual(b_params[3], b_pow[1], "參數 overlaps ×10⁶")
            self.assertLessEqual(b_steps[3], 153.89, "步數 crosses divider rule")
            self.assertLessEqual(b_big[3], 384.17, "大型 overflows bottom border")
            # Params and ×10^6 horizontally centered together
            self.assertAlmostEqual(0.5 * (b_params[0] + b_params[2]), 488.3, delta=2.0)

    def test_sealed02_p6_multiline_cell_regroup(self):
        pair = _corpus_pair("sealed-02")
        if not pair:
            self.skipTest("optional r14 corpus not present")
        with pymupdf.open(pair[0]) as sd, pymupdf.open(pair[1]) as td:
            p = td[5]
            ref, = p.get_contents()
            _, edits, unres = table_cells.fix_page(td.xref_stream(ref), sd[5], p)
            self.assertGreater(edits, 0)
            self.assertEqual(unres, [], f"sealed-02 p6 still unresolved: {unres}")

    def test_negative_controls_ext03_form_and_supp03_plots(self):
        pair_e = _corpus_pair("ext03")
        pair_s = _corpus_pair("supp03")
        if not pair_e or not pair_s:
            self.skipTest("optional r14 corpus not present")
        with pymupdf.open(pair_e[0]) as sd, pymupdf.open(pair_e[1]) as td:
            p = td[0]
            ref, = p.get_contents()
            _, edits, unres = table_cells.fix_page(td.xref_stream(ref), sd[0], p)
            self.assertEqual(edits, 0, "left-aligned W-9 form must not be shifted by Repair 4")
            self.assertEqual(unres, [])
        with pymupdf.open(pair_s[0]) as sd:
            tbls = table_cells.infer_tables(sd[6])
            self.assertEqual(len(tbls), 1, f"matplotlib plots must not be detected as tables: {tbls}")

    def test_protected_baseline_ax02_taylor_and_algorithms(self):
        pair = _corpus_pair("ax02")
        if not pair:
            self.skipTest("optional r14 corpus not present")
        with pymupdf.open(pair[0]) as sd, pymupdf.open(pair[1]) as td:
            # p4 Taylor expansion (sinc/cosc) region pixel-identical check
            tay = pymupdf.Rect(150, 328, 430, 396)
            self.assertEqual(
                sd[3].get_pixmap(clip=tay, dpi=216, colorspace=pymupdf.csGRAY).samples,
                td[3].get_pixmap(clip=tay, dpi=216, colorspace=pymupdf.csGRAY).samples,
            )
            # p10 4 algorithm boxes preserve all 1,072 non-blank chars within 0.2pt
            def pts_in(pg, clip):
                out: dict[str, list[tuple[float, float]]] = {}
                for sp in pg.get_texttrace():
                    for code, _gid, (ox, oy), _bb in sp["chars"]:
                        ch = chr(code)
                        if ch.strip() and clip.contains(pymupdf.Point(ox, oy)):
                            out.setdefault(ch, []).append((ox, oy))
                return out
            alg_region = pymupdf.Rect(40, 305, 560, 735)
            sc = pts_in(sd[9], alg_region)
            tc_map = pts_in(td[9], alg_region)
            total = sum(len(v) for v in sc.values())
            self.assertGreaterEqual(total, 1000)
            matched = 0
            for ch, coords in sc.items():
                pool = list(tc_map.get(ch, ()))
                for sx, sy in coords:
                    if not pool:
                        continue
                    bi = min(range(len(pool)), key=lambda i: (pool[i][0] - sx) ** 2 + (pool[i][1] - sy) ** 2)
                    tx, ty = pool[bi]
                    if ((tx - sx) ** 2 + (ty - sy) ** 2) ** 0.5 <= 0.2:
                        matched += 1
                        pool.pop(bi)
            self.assertEqual(matched, total, f"algorithm box chars drifted: {matched}/{total}")


if __name__ == "__main__":
    unittest.main()
