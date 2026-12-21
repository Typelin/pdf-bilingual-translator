"""Regression tests for generic v3 layout, reflow, batching, and zh-policy fixes."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import pymupdf

import batching
import layout_fix
import reflow
import zh_policy

_RECT = lambda item: [c[1] for c in item[0]]
_AS_BOX = lambda b, name="plain text": (tuple((64, float(v)) for v in b), layout_fix.TEXT_SCORE, name)


def _box(coords, score=0.9, label="plain text"):
    return (tuple((64, float(v)) for v in coords), score, label)


class LayoutV3Tests(unittest.TestCase):
    def test_footnote_run_splits_marker_lines_and_keeps_note_tail(self):
        box = _box((50, 300, 550, 410))
        lines = [
            (54, 346, 180, 355, "¹Deaths per 100,000 population"),
            (54, 353, 270, 362, "²Not adjusted for misclassification"),
            (54, 360, 547, 369, "³Adjusted data may differ between reports"),
            (54, 367, 190, 376, "⁴Includes races not shown separately"),
            (54, 378, 270, 387, "NOTE: Race groups are single race"),
            (54, 388, 315, 397, "SOURCE: National Vital Statistics System"),
        ]
        out = layout_fix._split_footnote_runs([box], lines, _RECT, _AS_BOX)
        self.assertEqual(len(out), 6)
        self.assertEqual([b[2] for b in out], ["plain text"] * 6)
        self.assertEqual([round(_RECT(b)[1]) for b in out], [346, 352, 360, 366, 378, 388])

    def test_footnote_split_rejects_ordinary_numbered_list(self):
        box = _box((50, 300, 550, 410))
        lines = [
            (54, 346, 250, 356, "1. First procedure step"),
            (54, 360, 260, 370, "2. Second procedure step"),
            (54, 374, 270, 384, "3. Third procedure step"),
        ]
        out = layout_fix._split_footnote_runs([box], lines, _RECT, _AS_BOX)
        self.assertEqual(out, [box])

    def test_footnote_split_rejects_numbered_steps_with_note(self):
        box = _box((50, 300, 550, 410))
        lines = [
            (54, 346, 250, 356, "1. First procedure step"),
            (54, 360, 260, 370, "2. Second procedure step"),
            (54, 374, 270, 384, "NOTE: Steps are illustrative"),
        ]
        out = layout_fix._split_footnote_runs([box], lines, _RECT, _AS_BOX)
        self.assertEqual(out, [box])

    def test_caption_merge_and_expand_covers_prefix_and_tail(self):
        boxes = [
            _box((133.9, 671.9, 527.8, 691.4), 0.60, "figure_caption"),
            _box((147.1, 672.0, 540.9, 691.5), 0.45, "figure_caption"),
        ]
        lines = [
            (54.0, 673.6, 74.8, 681.6, "Fig. 6."),
            (81.2, 673.6, 541.3, 681.6, "System level simulation depending on memristor"),
            (54.0, 682.6, 355.0, 690.5, "variability, and memristor variabilities of (c) 10%."),
        ]
        merged = layout_fix._merge_line_fragments(boxes, _RECT)
        self.assertEqual(len(merged), 1)
        expanded = layout_fix._expand_cut_captions(merged, lines, _RECT, _AS_BOX)
        r = _RECT(expanded[0])
        self.assertLessEqual(r[0], 54.0)
        self.assertGreaterEqual(r[2], 541.3)

    def test_drop_subsumed_removes_low_score_container_table_and_dup(self):
        boxes = [
            _box((72.0, 157.1, 343.2, 216.0), 0.84, "table"),
            _box((74.4, 220.2, 339.6, 258.0), 0.68, "table_footnote"),
            _box((70.7, 156.7, 343.1, 259.8), 0.56, "table"),
            _box((61.9, 305.2, 532.5, 728.4), 0.56, "figure"),
            _box((61.9, 305.2, 532.5, 728.4), 0.28, "table"),
        ]
        lines = [
            (77.0, 170.0, 300.0, 180.0, "Year Births Rate"),
            (77.0, 230.0, 300.0, 240.0, "* Significant decrease"),
        ]
        kept = layout_fix._drop_subsumed(boxes, lines, _RECT)
        labels = sorted((b[2], round(b[1], 2)) for b in kept)
        self.assertEqual(labels, [("figure", 0.56), ("table", 0.84), ("table_footnote", 0.68)])

    def test_figure_code_box_kept_as_isolate_formula(self):
        boxes = [_box((312.0, 50.0, 562.0, 180.0), 0.93, "figure")]
        lines = [
            (317.0, 56.0, 510.0, 64.0, "// comment"),
            (317.0, 65.0, 510.0, 73.0, "fn sample(x: f32) -> bool"),
            (317.0, 74.0, 480.0, 82.0, "ensures x > 0.0"),
            (317.0, 83.0, 322.0, 91.0, "}"),
        ]
        code = [(317.0, 56.0, 510.0, 64.0), (317.0, 65.0, 510.0, 73.0), (317.0, 74.0, 480.0, 82.0)]
        out = layout_fix._split_code(boxes, lines, code, _RECT, _AS_BOX)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][2], "isolate_formula")

    def test_mono_name_matches_nimbusmonl(self):
        self.assertTrue(layout_fix.MONO_NAME.search("JSAXJW+NimbusMonL-Bold"))
        self.assertTrue(layout_fix.MONO_NAME.search("LPNHLA+NimbusMonL-Regu"))

    def test_keep_references_catches_abandon_and_continuation_tail(self):
        boxes = [
            _box((57.6, 629.7, 300.5, 713.5), 0.5, "abandon"),
            _box((312.0, 50.4, 564.5, 99.3), 0.99, "plain text"),
            _box((312.0, 100.6, 564.5, 137.0), 0.99, "plain text"),
        ]
        lines = [
            (58.0, 631.0, 299.0, 640.0, "[1] A. Author, Title, Phys. Rev. 1, 2 (2020)."),
            (312.5, 52.0, 560.0, 61.0, "Proc. Conf., pp. 10-20, 2020."),
            (312.5, 64.0, 560.0, 73.0, "[11] B. Author, Paper Title, IEEE 2021."),
            (312.5, 102.0, 560.0, 111.0, "[12] C. Author, Another Title, ACM 2022."),
        ]
        out = layout_fix._keep_references(boxes, lines, _RECT, _AS_BOX)
        self.assertEqual([b[2] for b in out], ["isolate_formula", "isolate_formula", "isolate_formula"])

    def test_keep_margin_headers_only_repeating_stamps(self):
        boxes = [
            _box((35.2, 37.2, 112.0, 45.1), 0.9, "abandon"),
            _box((35.2, 120.0, 200.0, 135.0), 0.9, "abandon"),
        ]
        lines = [
            (36.0, 37.5, 111.0, 44.5, "Form W-9 (Rev. 3-2024)"),
            (36.0, 121.0, 198.0, 134.0, "Form W-9 (Rev. 3-2024)"),
        ]
        out = layout_fix._keep_margin_headers(boxes, lines, 792.0, {"form w-# (rev. #-#)"}, _RECT, _AS_BOX)
        self.assertEqual([b[2] for b in out], ["isolate_formula", "abandon"])
        # Larger running titles (9pt) without strict stamp tokens stay translatable.
        normal = [_box((411.5, 40.5, 540.6, 51.5), 0.9, "abandon")]
        n_lines = [(412.0, 41.0, 540.0, 50.0, "Number 571 | October 21, 2026")]
        n_glyphs = [(420.0, 41.0, 50.0, 9.0)]
        n_out = layout_fix._keep_margin_headers(
            normal, n_lines, 792.0, {"number # | october #, #"}, _RECT, _AS_BOX, n_glyphs)
        self.assertEqual(n_out[0][2], "abandon")

    def test_keep_algorithm_boxes_and_trim_heading_overlap(self):
        alg = [_box((61.9, 305.2, 532.5, 728.4), 0.56, "figure")]
        alg_lines = [
            (70.0, 315.0, 200.0, 325.0, "Algorithm 1: Example"),
            (70.0, 330.0, 120.0, 340.0, "begin"),
            (80.0, 345.0, 220.0, 355.0, "x ← a + b; if x > 0 then"),
            (80.0, 360.0, 180.0, 370.0, "return x; end"),
        ]
        self.assertEqual(layout_fix._keep_algorithm_boxes(alg, alg_lines, _RECT, _AS_BOX)[0][2], "isolate_formula")

        h_boxes = [
            _box((58.9, 629.6, 287.9, 643.3), 0.84, "title"),
            _box((58.8, 644.4, 516.8, 698.3), 0.96, "plain text"),
        ]
        h_lines = [
            (60.0, 627.0, 290.0, 644.2, "What if I am pregnant?"),
            (60.0, 641.0, 504.3, 657.4, "There is limited experience."),
        ]
        trimmed = layout_fix._trim_heading_overlap(h_boxes, h_lines, _RECT, _AS_BOX)
        self.assertLessEqual(_RECT(trimmed[0])[3], 641.0)

    def test_keep_subfig_labels_pins_isolated_labels_only(self):
        lines = [
            (143.1, 655.5, 151.9, 663.5, "(a)"),
            (192.4, 655.5, 201.7, 663.5, "(ii)"),
            (242.1, 655.5, 250.9, 663.5, "(A)"),
            (100.0, 700.0, 110.0, 708.0, "(b)"),
            (114.0, 700.0, 260.0, 708.0, "inline prose next to label"),
        ]
        out = layout_fix._keep_subfig_labels([], lines, _RECT, _AS_BOX)
        self.assertEqual(len(out), 3)
        self.assertTrue(all(b[2] == "isolate_formula" for b in out))

    def test_split_bullet_items_text_and_vector_non_overlapping(self):
        box = _box((100.0, 100.0, 320.0, 180.0), 0.9, "plain text")
        lines = [
            (105.0, 102.0, 260.0, 122.0, "o loss of appetite"),
            (105.0, 116.0, 300.0, 136.0, "o yellowing of skin"),
            (120.0, 130.0, 180.0, 145.0, "and eyes"),
            (105.0, 146.0, 280.0, 166.0, "o dark urine"),
        ]
        out = layout_fix._split_bullet_items([box], lines, [], _RECT, _AS_BOX)
        self.assertEqual(len(out), 3)
        rs = [_RECT(b) for b in out]
        self.assertTrue(all(a[3] <= b[1] for a, b in zip(rs, rs[1:])))

        vec_lines = [
            (223.7, 374.4, 325.8, 387.0, "oral cavity (mouth)"),
            (223.7, 388.0, 331.1, 400.5, "oropharynx (throat)"),
            (223.7, 401.5, 330.0, 414.0, "liver"),
        ]
        bullets = [(213.7, 381.0), (213.7, 394.5), (213.7, 408.0)]
        vbox = _box((208.8, 373.0, 394.0, 420.0), 0.94, "plain text")
        vout = layout_fix._split_bullet_items([vbox], vec_lines, bullets, _RECT, _AS_BOX)
        self.assertEqual(len(vout), 3)


class ReflowFirstLineTests(unittest.TestCase):
    def test_first_line_indented_left_jump_restores_right_column(self):
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((36, 550), "5. a. Regular savings trust", fontsize=8)
        sp.insert_text((324.8, 550), "If your tax records are affected by identity theft", fontsize=8)
        sp.insert_text((316.8, 560), "notice from the IRS, respond right away to the phone", fontsize=8)
        tgt = pymupdf.open()
        tp = tgt.new_page(width=612, height=792)
        tp.insert_text((36, 550), "5. a. 通常的可撤銷儲蓄信託", fontname="china-t", fontsize=8)
        tp.insert_text((118.3, 550), "若您的稅務紀錄受到身分盜用影響且您收到美國國稅局的通知請立即", fontname="china-t", fontsize=8)
        tp.insert_text((316.8, 560), "依通知上所印的電話號碼回覆。", fontname="china-t", fontsize=8)
        shifts = reflow._first_line_shifts(sp, tp)
        self.assertEqual(len(shifts), 1)
        self.assertGreater(shifts[0]["dx"], 150.0)
        self.assertAlmostEqual(shifts[0]["anchor"], 118.3, delta=2.0)
        src.close()
        tgt.close()


class BatchingTagGuardTests(unittest.TestCase):
    def test_strip_unknown_tags_removes_invented_cjk_tags_and_keeps_valid(self):
        src = "<style id='1'>type</style> <code>x</code>"
        out = "<全形>類型</全形> <style id='1'>型別</style> <code>x</code>"
        cleaned = batching.strip_unknown_tags(src, out)
        self.assertEqual(cleaned, "類型 <style id='1'>型別</style> <code>x</code>")

    def test_build_prompt_includes_zh_mode_note(self):
        req = batching.Request("p", "batch", [(0, "软件", "plain text")], None, None, [])
        with patch.dict(os.environ, {batching.MODE_ENV: "zh-mixed"}):
            prompt, _ = batching.build_prompt([req], None)
        self.assertIn("CHINESE SOURCE MODE (mixed", prompt)

    def test_unwrap_style_placeholders_moves_formula_out_of_style(self):
        src = "<style id='17'>Check</style> {v21}<style id='22'>as</style> specified."
        bad = "<style id='26'>檢查</style> <style id='22'>{v21}</style>。"
        self.assertEqual(batching.unwrap_style_placeholders(src, bad), "<style id='26'>檢查</style> {v21}。")
        mixed = "<style id='22'>檢查 {v21} 之規定</style>"
        self.assertEqual(
            batching.unwrap_style_placeholders(src, mixed),
            "<style id='22'>檢查 </style>{v21}<style id='22'> 之規定</style>",
        )
        # Preserve placeholders that genuinely lived inside <style> in the source.
        src_in = "<style id='5'>{v21}</style> check"
        self.assertEqual(batching.unwrap_style_placeholders(src_in, "<style id='5'>{v21}</style> 檢查"),
                         "<style id='5'>{v21}</style> 檢查")

    def test_cache_rev_registered_in_configure_translator(self):
        from types import SimpleNamespace
        import engine_patches
        recorded = {}
        t = SimpleNamespace(
            options={},
            model="deepseek-v4.1-flash",
            add_cache_impact_parameters=lambda k, v: recorded.__setitem__(k, v),
        )
        engine_patches.configure_translator(
            t, SimpleNamespace(openai_base_url="https://example.com/v1", openai_api_key="sk-test"))
        self.assertEqual(recorded.get("pdf_translator_cache_rev"), engine_patches.CACHE_REV)
        self.assertTrue(bool(engine_patches.CACHE_REV))


class ZhPolicyTests(unittest.TestCase):
    def test_detect_text_classifies_all_scripts(self):
        hans = "近年来，公共图书馆不断推进数字化转型，软件平台与服务器网络已经覆盖无障碍阅读服务。"
        mixed = "臺灣社區藥局近年逐步參與慢性病照護，本調查走访十二家藥局，紀錄常見的用藥疑問與處方資訊。"
        mixed_close = "這個學校的研究設備可以进行数据分析。"
        mixed_en = "臺灣社區藥局近年逐步參與慢性病照護與研究，This method improves accuracy significantly under heavy load."
        hant_acronyms = "臺灣社區藥局近年採用 NIST FIPS 203 ML-KEM 標準進行加密，並透過 API 傳輸處方資訊與紀錄。"
        hant = "臺灣社區藥局近年逐步參與慢性病照護，本調查走訪十二家藥局，紀錄常見的用藥疑問與處方資訊。"
        eng = "This paper introduces a verified floating-point library for GPU kernels in Rust."
        self.assertEqual(zh_policy.detect_text(hans), "zh-hans")
        self.assertEqual(zh_policy.detect_text(mixed), "zh-mixed")
        self.assertEqual(zh_policy.detect_text(mixed_close), "zh-mixed")
        self.assertEqual(zh_policy.detect_text(mixed_en), "en")
        self.assertEqual(zh_policy.detect_text(hant_acronyms), "zh-hant-pure")
        self.assertEqual(zh_policy.detect_text(hant), "zh-hant-pure")
        self.assertEqual(zh_policy.detect_text(eng), "en")

    def test_passthrough_preserves_existing_translated_page_and_page_scope(self):
        import asyncio
        import library as lib_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            lib = lib_mod.Library(root)
            src = Path(tmp) / "two.pdf"
            with pymupdf.open() as doc:
                p1 = doc.new_page()
                p1.insert_text((72, 100), "臺灣社區藥局近年逐步參與慢性病照護服務觀察與用藥評估。", fontname="china-t", fontsize=12)
                p2 = doc.new_page()
                p2.insert_text((72, 100), "Second page original English text.", fontsize=12)
                doc.save(src)
            meta = lib.add("two.pdf", src)
            doc_id = meta["id"]
            # Case A: fresh doc, request page 1 only -> only page 1 marked done.
            ready = asyncio.Event()
            ready.set()
            mgr = lib_mod.JobManager(lib, lambda *a: None, ready, lambda *a: None, lambda *a: None)
            profile = {"id": "p1", "name": "Test", "model": "m1", "kind": "openai"}
            meta["job"] = {
                "status": "queued", "pages": "1", "requested": "1", "lang_in": "auto",
                "profile_id": "p1", "profile_name": "Test", "model": "m1", "ignore_cache": False,
            }
            asyncio.run(mgr._translate(doc_id))
            res_a = lib.get(doc_id)["result"]
            self.assertEqual(res_a["pages"], "1")
            self.assertEqual(res_a["mode"], "passthrough")

            # Case B: seed page 2 as an existing translated page, then run auto passthrough on page 1 only.
            prev_mono = lib.path(doc_id, "mono")
            with pymupdf.open(str(prev_mono)) as doc:
                doc.delete_page(1)
                p2_tr = doc.new_page()
                p2_tr.insert_text((72, 100), "第二頁既有譯文保留", fontname="china-t", fontsize=12)
                doc.save(str(prev_mono) + ".tmp")
            os.replace(str(prev_mono) + ".tmp", prev_mono)
            meta = lib.get(doc_id)
            old_var = lib.dir(doc_id) / (res_a.get("variant") or "__none__")
            if old_var.is_dir():
                import shutil
                shutil.rmtree(old_var)
            meta["result"] = {
                "has_mono": True, "has_dual": True, "pages": "2", "font": "auto",
                "profile_id": "en-prof", "profile_name": "DeepSeek", "model": "deepseek-v4.1-flash",
                "lang_in": "en", "token_usage": {"main": {"total": 123}},
            }
            meta["job"] = {
                "status": "queued", "pages": "1", "requested": "1", "lang_in": "auto",
                "profile_id": "p1", "profile_name": "Test", "model": "m1", "ignore_cache": False,
            }
            asyncio.run(mgr._translate(doc_id))
            res_b = lib.get(doc_id)["result"]
            self.assertIsNone(res_b["pages"])  # both pages 1 and 2 done
            self.assertEqual(res_b["mode"], "passthrough_partial")
            self.assertEqual(res_b["passthrough_pages"], "1")
            self.assertEqual(res_b["model"], "deepseek-v4.1-flash")
            self.assertEqual(res_b["token_usage"], {"main": {"total": 123}})
            with pymupdf.open(str(lib.path(doc_id, "mono"))) as out_doc:
                self.assertIn("臺灣社區藥局", out_doc[0].get_text())
                self.assertIn("第二頁既有譯文保留", out_doc[1].get_text())

    def test_resume_includes_original_only_pages(self):
        from library import passthrough_pages, translation_todo
        prev = {"pages": "1-2", "passthrough_pages": "2"}
        self.assertEqual(translation_todo({1, 2, 3}, {1, 2}, passthrough_pages(prev, 3)), [2, 3])
        self.assertEqual(passthrough_pages({}, 3), set())
        self.assertEqual(passthrough_pages({"passthrough_pages": None}, 3), {1, 2, 3})
        self.assertEqual(translation_todo({1}, {1, 2}, {2}), [1])
        self.assertEqual(translation_todo({2}, {1, 2}, set()), [2])

    def test_resolve_lang_on_explicit_zh_tw_is_passthrough(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.pdf"
            with pymupdf.open() as doc:
                doc.new_page().insert_text((72, 100), "hello", fontsize=12)
                doc.save(p)
            self.assertEqual(zh_policy.resolve_lang("zh-TW", p), ("passthrough", "zh-TW"))


class TextLayerTests(unittest.TestCase):
    def test_text_moved_above_per_line_white_band_preserving_clip_and_fill(self):
        import text_layer
        with tempfile.TemporaryDirectory() as tmp:
            src_p = Path(tmp) / "src.pdf"
            out_p = Path(tmp) / "out.pdf"
            with pymupdf.open() as src:
                sp = src.new_page(width=400, height=400)
                # Background white band drawn before visible dark text.
                sp.draw_rect(pymupdf.Rect(50, 100, 300, 112), color=None, fill=(1, 1, 1))
                sp.insert_text((60, 110), "Visible source line", fontsize=9)
                src.save(src_p)
            with pymupdf.open() as out:
                op = out.new_page(width=400, height=400)
                op.insert_text((60, 110), "x", fontsize=9)
                out.save(out_p)
            with pymupdf.open(str(out_p)) as out:
                op = out[0]
                font = op.get_fonts()[0][4]
                # Draw text first, THEN a clipped white fill-only band on top of it (y_pdf=288..300 -> top-down 100..112).
                stream = (
                    f"q BT /{font} 9 Tf 60 290 TD (Hidden) Tj ET Q "
                    f"q n 1 g 50 288 m 300 288 l 300 300 l 50 300 l h W* n 50 288 250 12 re f* n Q"
                ).encode("ascii")
                xref = op.get_contents()[0]
                out.update_stream(xref, stream)
                out.save(str(out_p) + ".tmp")
            os.replace(str(out_p) + ".tmp", out_p)

            def _dark(pdf_path):
                with pymupdf.open(str(pdf_path)) as d:
                    pix = d[0].get_pixmap(dpi=150, clip=pymupdf.Rect(55, 98, 130, 114), alpha=False)
                    return sum(1 for i in range(0, len(pix.samples), 3) if pix.samples[i] < 200)

            self.assertEqual(_dark(out_p), 0)
            moved = text_layer.fix_file(out_p, src_p)
            self.assertEqual(moved, 1)
            self.assertGreater(_dark(out_p), 50)
            with pymupdf.open(str(out_p)) as d:
                raw = d[0].read_contents()
                self.assertIn(b"W* n", raw)
                self.assertIn(b"re f*", raw)

    def test_tall_white_box_and_source_mask_untouched(self):
        import text_layer
        with tempfile.TemporaryDirectory() as tmp:
            src_p = Path(tmp) / "src.pdf"
            out_p = Path(tmp) / "out.pdf"
            with pymupdf.open() as src:
                sp = src.new_page(width=400, height=400)
                # Case 1: tall plot box (78pt > 24pt cap) behind visible text.
                sp.draw_rect(pymupdf.Rect(50, 50, 300, 128), color=None, fill=(1, 1, 1))
                sp.insert_text((60, 90), "Chart label", fontsize=9)
                # Case 2: per-line white strip that actually masks text on source page (0 dark pixels).
                sp.insert_text((60, 210), "Masked text", fontsize=9)
                sp.draw_rect(pymupdf.Rect(50, 200, 300, 212), color=None, fill=(1, 1, 1))
                src.save(src_p)
            with pymupdf.open() as out:
                op = out.new_page(width=400, height=400)
                op.insert_text((60, 90), "x", fontsize=9)
                out.save(out_p)
            with pymupdf.open(str(out_p)) as out:
                op = out[0]
                font = op.get_fonts()[0][4]
                stream = (
                    f"q BT /{font} 9 Tf 60 310 TD (Plot) Tj ET Q "
                    f"q 1 g 50 272 250 78 re f Q "
                    f"q BT /{font} 9 Tf 60 190 TD (Mask) Tj ET Q "
                    f"q 1 g 50 188 250 12 re f Q"
                ).encode("ascii")
                out.update_stream(op.get_contents()[0], stream)
                out.save(str(out_p) + ".tmp")
            os.replace(str(out_p) + ".tmp", out_p)
            self.assertEqual(text_layer.fix_file(out_p, src_p), 0)

    def test_text_straddling_two_white_bands_moves_above_both(self):
        import text_layer
        with tempfile.TemporaryDirectory() as tmp:
            src_p = Path(tmp) / "src.pdf"
            out_p = Path(tmp) / "out.pdf"
            with pymupdf.open() as src:
                sp = src.new_page(width=400, height=400)
                # Two adjacent 8pt white bands behind visible dark source text.
                sp.draw_rect(pymupdf.Rect(50, 100, 300, 108), color=None, fill=(1, 1, 1))
                sp.draw_rect(pymupdf.Rect(50, 108, 300, 116), color=None, fill=(1, 1, 1))
                sp.insert_text((60, 109), "Straddling source line", fontsize=9)
                src.save(src_p)
            with pymupdf.open() as out:
                op = out.new_page(width=400, height=400)
                op.insert_text((60, 109), "x", fontsize=9)
                out.save(out_p)
            with pymupdf.open(str(out_p)) as out:
                op = out[0]
                font = op.get_fonts()[0][4]
                # Text sits at y_pdf=291 (top-down baseline ~109, glyph bottom ~110.8):
                # overlaps band 2 (top-down 108..116, y_pdf=284..292) by only ~2.8pt (<35% of box!).
                stream = (
                    f"q BT /{font} 9 Tf 60 291 TD (Sliced) Tj ET Q "
                    f"q 1 g 50 292 250 8 re f Q "
                    f"q 1 g 50 284 250 8 re f Q"
                ).encode("ascii")
                out.update_stream(op.get_contents()[0], stream)
                out.save(str(out_p) + ".tmp")
            os.replace(str(out_p) + ".tmp", out_p)

            def _dark_bottom(pdf_path):
                with pymupdf.open(str(pdf_path)) as d:
                    pix = d[0].get_pixmap(dpi=150, clip=pymupdf.Rect(55, 108, 120, 112), alpha=False)
                    return sum(1 for i in range(0, len(pix.samples), 3) if pix.samples[i] < 200)

            self.assertEqual(_dark_bottom(out_p), 0)
            self.assertEqual(text_layer.fix_file(out_p, src_p), 1)
            self.assertGreater(_dark_bottom(out_p), 20)

    def test_long_doc_with_late_english_page_never_passes_through(self):
        zh_para = "臺灣社區藥局近年逐步參與慢性病照護服務，藥師透過用藥諮詢、血壓量測與衛教活動協助民眾了解處方資訊與紀錄。" * 25
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "eleven.pdf"
            with pymupdf.open() as doc:
                for _ in range(10):
                    pg = doc.new_page()
                    pg.insert_textbox(pymupdf.Rect(50, 50, 550, 750), zh_para, fontname="china-t", fontsize=10)
                ep = doc.new_page()
                ep.insert_text((72, 100), "This final page contains full English academic prose that must be translated.", fontsize=11)
                doc.save(p)
            # Total zh chars > 12,000, yet page 11 English MUST force translation.
            self.assertEqual(zh_policy.resolve_lang("auto", p), ("translate", "en"))
            # Selecting only pages 1-10 still allows passthrough cleanly.
            self.assertEqual(zh_policy.resolve_lang("auto", p, list(range(1, 11))), ("passthrough", "zh-TW"))
            # Selecting page 11 alone detects English.
            self.assertEqual(zh_policy.resolve_lang("auto", p, [11]), ("translate", "en"))


class TextColorLocalTests(unittest.TestCase):
    def _build_pdf(self, path: Path, items, links=()):
        """Build a 612x792 PDF with (x, y, text, size, blue) items and optional link rects."""
        with pymupdf.open() as doc:
            page = doc.new_page(width=612, height=792)
            for x, y, text, size, blue in items:
                col = (0, 0, 1) if blue else (0, 0, 0)
                page.insert_text((x, y), text, fontsize=size, color=col)
            for r in links:
                page.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(r), "page": 0})
            doc.save(str(path))

    def _span_colors(self, path: Path, needle: str):
        out = []
        with pymupdf.open(str(path)) as doc:
            for g in doc[0].get_texttrace():
                txt = "".join(chr(c[0]) for c in g["chars"])
                if needle in txt:
                    col = g.get("color") or (0, 0, 0)
                    is_blue = col[2] > 0.5 and col[0] < 0.3 and col[1] < 0.5
                    out.append((round(g["bbox"][1], 1), round(g["size"], 1), is_blue, txt))
        return out

    def _desired_map(self, src_p: Path, tgt_p: Path, needle: str):
        import text_color
        with pymupdf.open(str(src_p)) as sd, pymupdf.open(str(tgt_p)) as td:
            desired = text_color._desired_blue(sd[0], td[0])
            glyphs = text_color._glyphs(td[0])
            text = "".join(g["char"] for g in glyphs)
            hits = []
            start = 0
            while True:
                at = text.find(needle, start)
                if at < 0:
                    break
                end = at + len(needle)
                hits.append((round(glyphs[at]["y"], 1), round(glyphs[at]["size"], 1), all(desired[at:end])))
                start = at + 1
            return hits

    def test_same_string_heading_black_and_citation_blue(self):
        # Source: body citation "7.2" (blue, 12pt, link) vs heading "7.2" (black, 14.3pt, no link).
        # Target: body citation mistakenly black, heading mistakenly blue -> fix restores both.
        with tempfile.TemporaryDirectory() as tmp:
            src_p, tgt_p = Path(tmp) / "src.pdf", Path(tmp) / "tgt.pdf"
            self._build_pdf(
                src_p,
                [
                    (72, 180, "See Section ", 12.0, False),
                    (140, 180, "7.2", 12.0, True),
                    (162, 180, " for details.", 12.0, False),
                    (72, 370, "7.2 Encapsulation", 14.3, False),
                ],
                links=[(138, 168, 160, 184)],
            )
            self._build_pdf(
                tgt_p,
                [
                    (72, 180, "See 7.2 ref.", 12.0, False),
                    (72, 370, "7.2", 14.3, True),
                    (100, 370, "Heading", 14.3, False),
                ],
            )
            hits = self._desired_map(src_p, tgt_p, "7.2")
            self.assertEqual([(sz, b) for _, sz, b in hits], [(12.0, True), (14.3, False)])

    def test_same_size_formula_number_and_tech_name_keep_distinct_colors(self):
        # Same font size (12pt) on same page:
        #   body ref "2.12" (blue) vs formula label "(2.12)" (black)
        #   linked API "Core.Run" (blue) vs plain "Core.Run" in table cell (black)
        with tempfile.TemporaryDirectory() as tmp:
            src_p, tgt_p = Path(tmp) / "src.pdf", Path(tmp) / "tgt.pdf"
            self._build_pdf(
                src_p,
                [
                    (72, 200, "2.12", 12.0, True),
                    (450, 320, "(2.12)", 12.0, False),
                    (72, 460, "Core.Run", 12.0, True),
                    (72, 600, "Core.Run", 12.0, False),
                ],
                links=[(70, 188, 100, 204), (70, 448, 130, 464)],
            )
            self._build_pdf(
                tgt_p,
                [
                    (90, 200, "2.12", 12.0, False),
                    (450, 320, "(2.12)", 12.0, True),
                    (90, 460, "Core.Run", 12.0, False),
                    (90, 600, "Core.Run", 12.0, True),
                ],
            )
            self.assertEqual([b for _, _, b in self._desired_map(src_p, tgt_p, "2.12")], [True, False])
            self.assertEqual([b for _, _, b in self._desired_map(src_p, tgt_p, "Core.Run")], [True, False])

    def test_single_column_reflow_across_center_keeps_link_blue(self):
        # Regression guard for ext09 p6: blue "2025" at x=428 reflows left to x=235
        # on the same full-width line, above an unrelated black "2025" at y=583.
        with tempfile.TemporaryDirectory() as tmp:
            src_p, tgt_p = Path(tmp) / "src.pdf", Path(tmp) / "tgt.pdf"
            self._build_pdf(
                src_p,
                [
                    (72, 554, "Provisional Data for", 11.0, False),
                    (428, 554, "2025", 11.0, True),
                    (270, 583, "Published 2025 summary.", 11.0, False),
                ],
                links=[(280, 544, 460, 558)],
            )
            self._build_pdf(
                tgt_p,
                [
                    (235, 555, "2025", 10.0, True),
                    (270, 583, "2025", 11.0, False),
                ],
            )
            self.assertEqual([b for _, _, b in self._desired_map(src_p, tgt_p, "2025")], [True, False])

    def test_fix_file_repaints_heading_black_and_keeps_citation_blue_on_stream(self):
        import text_color
        with tempfile.TemporaryDirectory() as tmp:
            src_p, tgt_p = Path(tmp) / "src.pdf", Path(tmp) / "tgt.pdf"
            self._build_pdf(
                src_p,
                [
                    (140, 180, "7.2", 12.0, True),
                    (72, 370, "7.2", 14.3, False),
                ],
            )
            with pymupdf.open() as doc:
                op = doc.new_page(width=612, height=792)
                op.insert_text((72, 180), "x", fontsize=12)
                doc.save(str(tgt_p))
            with pymupdf.open(str(tgt_p)) as doc:
                op = doc[0]
                font = op.get_fonts()[0][4]
                # Emit BabelDOC-style per-glyph q...BT...ET Q blocks: citation black, heading blue.
                blocks = [
                    f"q 0 g BT /{font} 12 Tf {140 + i * 6} 612 TD ({ch}) Tj ET Q"
                    for i, ch in enumerate("7.2")
                ] + [
                    f"q 0 0 1 rg BT /{font} 14.3 Tf {72 + i * 8} 422 TD ({ch}) Tj ET Q"
                    for i, ch in enumerate("7.2")
                ]
                doc.update_stream(op.get_contents()[0], "\n".join(blocks).encode("ascii"))
                doc.save(str(tgt_p) + ".tmp")
            os.replace(str(tgt_p) + ".tmp", tgt_p)
            changed = text_color.fix_file(tgt_p, src_p)
            self.assertEqual(changed, 6)  # 3 chars K->B + 3 chars B->K
            colors = self._span_colors(tgt_p, "7")
            self.assertEqual([(sz, b) for _, sz, b, _ in colors], [(12.0, True), (14.3, False)])

    def test_same_paragraph_multiple_occurrences_match_reading_order(self):
        # One paragraph contains three "NTT" tokens: [black prose, blue ref, blue formula].
        # Horizontal reflow in target must preserve [False, True, True] in reading order.
        with tempfile.TemporaryDirectory() as tmp:
            src_p, tgt_p = Path(tmp) / "src.pdf", Path(tmp) / "tgt.pdf"
            self._build_pdf(
                src_p,
                [
                    (72, 160, "its ", 12.0, False),
                    (200, 160, "NTT", 12.0, False),
                    (230, 160, " form uses", 12.0, False),
                    (72, 176, "alg ", 12.0, False),
                    (110, 176, "NTT", 12.0, True),
                    (140, 176, " and satisfies", 12.0, False),
                    (72, 192, "f = ", 12.0, False),
                    (200, 192, "NTT", 12.0, True),
                    (230, 192, "(x).", 12.0, False),
                ],
            )
            self._build_pdf(
                tgt_p,
                [
                    (72, 160, "form ", 11.0, False),
                    (120, 160, "NTT", 11.0, False),
                    (160, 160, " uses ", 11.0, False),
                    (240, 160, "NTT", 11.0, False),
                    (280, 160, " and ", 11.0, False),
                    (240, 176, "NTT", 11.0, False),
                    (270, 176, "(x).", 11.0, False),
                ],
            )
            self.assertEqual([b for _, _, b in self._desired_map(src_p, tgt_p, "NTT")], [False, True, True])


class SameLineWrapAndInterleavedMathTests(unittest.TestCase):
    def test_same_line_wrap_unwraps_cjk_dosage_banner(self):
        import re as _re
        import reflow
        with tempfile.TemporaryDirectory() as tmp:
            src_p, out_p = Path(tmp) / "src.pdf", Path(tmp) / "out.pdf"
            with pymupdf.open() as src:
                sp = src.new_page(width=612, height=792)
                sp.insert_text((114, 110), "If you are prescribed 300 mg (Day 1) and 150 mg (Days 2-5)", fontsize=11)
                src.save(str(src_p))
            with pymupdf.open() as out:
                op = out.new_page(width=612, height=792)
                # Generate valid CID hex codes for china-t glyphs using PyMuPDF itself.
                sample = "劑量第天）"
                for idx, ch in enumerate(sample):
                    op.insert_text((100 + idx * 12, 110), ch, fontname="china-t", fontsize=10)
                out.save(str(out_p))
            with pymupdf.open(str(out_p)) as out:
                op = out[0]
                font = op.get_fonts()[0][4]
                raw = op.read_contents().decode("latin1")
                hexes = _re.findall(r"<[0-9A-Fa-f]+>", raw)
                self.assertEqual(len(hexes), 5)
                h_ji, h_liang, h_di, h_tian, h_rp = hexes
                # Build BabelDOC-style per-glyph q BT...TD...Tj ET Q stream:
                # left run covers x=146..506; tail run jumps back to x=480 overlapping "第"!
                glyphs_spec = [
                    (146, h_ji), (156, h_liang), (490, h_di), (500, h_ji),
                    (480, h_tian), (490, h_rp),
                ]
                stream = "\n".join(
                    f"q BT /{font} 10 Tf {x} 682 TD {hx} Tj ET Q" for x, hx in glyphs_spec
                ).encode("ascii")
                new_xref = out.get_new_xref()
                out.update_object(new_xref, "<<>>")
                out.update_stream(new_xref, stream)
                out.xref_set_key(op.xref, "Contents", f"{new_xref} 0 R")
                out.save(str(out_p) + ".tmp")
            os.replace(str(out_p) + ".tmp", out_p)

            with pymupdf.open(str(out_p)) as od, pymupdf.open(str(src_p)) as sd:
                raw_b = od[0].read_contents()
                upd, edits = reflow._fix_same_line_wraps(raw_b, sd[0], od[0])
                self.assertGreater(edits, 0)
                od.update_stream(od[0].get_contents()[0], upd)
                xs = [round(s["bbox"][0], 1) for s in od[0].get_texttrace() for _ in s["chars"]]
                # Strictly ascending x positions -> zero backward overlap!
                self.assertEqual(xs, sorted(xs))
                self.assertTrue(all(b - a >= 9.0 for a, b in zip(xs, xs[1:])))

    def test_same_line_wrap_skips_non_cjk_math(self):
        import reflow
        with tempfile.TemporaryDirectory() as tmp:
            src_p, out_p = Path(tmp) / "src.pdf", Path(tmp) / "out.pdf"
            with pymupdf.open() as src:
                src.new_page(width=612, height=792).insert_text((114, 110), "g(z) = exp(-l)", fontsize=11)
                src.save(str(src_p))
            with pymupdf.open() as out:
                op = out.new_page(width=612, height=792)
                op.insert_text((114, 110), "x", fontsize=10)
                out.save(str(out_p))
            with pymupdf.open(str(out_p)) as od, pymupdf.open(str(src_p)) as sd:
                font = od[0].get_fonts()[0][4]
                stream = "\n".join(
                    f"q BT /{font} 10 Tf {x} 682 TD ({ch}) Tj ET Q"
                    for x, ch in [(150, "a"), (160, "b"), (170, "c"), (155, "d"), (165, "e")]
                ).encode("ascii")
                od.update_stream(od[0].get_contents()[0], stream)
                _, edits = reflow._fix_same_line_wraps(stream, sd[0], od[0])
                self.assertEqual(edits, 0)

    def test_interleaved_math_preserves_subscripts_superscripts_and_parens(self):
        import text_order
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.pdf"
            with pymupdf.open() as doc:
                pg = doc.new_page(width=612, height=792)
                pg.insert_text((306, 470), "a", fontsize=10)
                doc.save(str(p))
            with pymupdf.open(str(p)) as doc:
                pg = doc[0]
                font = pg.get_fonts()[0][4]
                # Word-style separate clipped q cm ... BT ... ET Q objects:
                # 1) sub "1" drawn before "x"; 2) sup "*" drawn before "b"; 3) "()(|)" drawn before "PXPYX".
                def clip_bt(x, y_pdf, sz, txt):
                    return (
                        f"q 1 0 0 1 0 0 cm 0 0 m 612 0 l 612 792 l 0 792 l h W* n "
                        f"0 0 0 rg BT 0 Tr /{font} {sz} Tf 1 0 0 1 {x} {y_pdf} Tm [({txt})] TJ ET Q"
                    )
                stream = "\n".join([
                    clip_bt(339.6, 315.0, 5.2, "1"),
                    clip_bt(336.1, 316.7, 10.4, "x"),
                    clip_bt(480.0, 174.2, 5.2, "*"),
                    clip_bt(474.8, 169.6, 10.4, "b"),
                ]).encode("ascii")
                doc.update_stream(pg.get_contents()[0], stream)
                moved = text_order.reorder_page(doc, pg)
                self.assertGreater(moved, 0)
                t = doc[0].get_text()
                self.assertIn("x1", t.replace(" ", "").replace("\n", ""))
                self.assertIn("b*", t.replace(" ", "").replace("\n", ""))

    def test_side_by_side_clips_offpage_glyphs(self):
        import pdf_style
        with tempfile.TemporaryDirectory() as tmp:
            src_p, mono_p, dual_p = Path(tmp) / "src.pdf", Path(tmp) / "mono.pdf", Path(tmp) / "dual.pdf"
            with pymupdf.open() as src:
                src.new_page(width=612, height=792).insert_text((569.6, 12.6), "3", fontsize=10)
                src.save(str(src_p))
            with pymupdf.open() as mono:
                mp = mono.new_page(width=612, height=792)
                mp.insert_text((72, 100), "Right", fontsize=10)
                # Off-page glyph matching ext05 p3 bleed (-42.4 in mono -> 569.6 on left half without clip).
                mp.insert_text((-42.4, 12.6), "2", fontsize=10)
                mono.save(str(mono_p))
            with pymupdf.open(str(src_p)) as sd, pymupdf.open(str(mono_p)) as md:
                pdf_style.side_by_side(sd, md, dual_p, {})
            with pymupdf.open(str(dual_p)) as dd:
                left_chars = [
                    ch for b in dd[0].get_text("rawdict")["blocks"]
                    for ln in b.get("lines", ()) for sp in ln["spans"]
                    for ch in sp["chars"] if ch["bbox"][0] < 600 and ch["c"].strip()
                ]
                self.assertEqual("".join(c["c"] for c in left_chars), "3")

    def test_fix_underlines_nudges_heading_rule_below_cjk_baseline(self):
        import reflow
        with tempfile.TemporaryDirectory() as tmp:
            src_p, out_p = Path(tmp) / "src.pdf", Path(tmp) / "out.pdf"
            with pymupdf.open() as src:
                sp = src.new_page(width=612, height=792)
                sp.insert_text((400, 361.56), "Day 1 (First Day):", fontsize=11)
                sp.draw_rect(pymupdf.Rect(399.36, 362.76, 477.36, 363.48), color=None, fill=(0, 0, 0))
                src.save(str(src_p))
            with pymupdf.open() as out:
                op = out.new_page(width=612, height=792)
                op.insert_text((400, 364.37), "第 1 天（第一天）：", fontname="china-t", fontsize=10.5)
                op.insert_text((350, 376.79), "同時服用錠劑", fontname="china-t", fontsize=9.4)
                out.save(str(out_p))
            with pymupdf.open(str(out_p)) as od, pymupdf.open(str(src_p)) as sd:
                raw = od[0].read_contents() + b"\nq n 0 g 399.36 428.52 78 .72 re f n Q\n"
                upd, n = reflow._fix_underlines(raw, sd[0], od[0])
                self.assertEqual(n, 1)
                od.update_stream(od[0].get_contents()[0], upd)
                rects = [
                    dr["rect"] for dr in od[0].get_drawings()
                    if dr["rect"].height <= 2.0 and dr["rect"].width >= 20
                ]
                self.assertEqual(len(rects), 1)
                # Shifted cleanly below the CJK baseline (364.37) and above next line ink (~369.27).
                self.assertGreater(rects[0].y0, 365.0)
                self.assertLess(rects[0].y1, 369.0)


class R8GenericFixesTests(unittest.TestCase):
    def test_parse_ops_skips_uncompressed_inline_image_mask(self):
        import text_order
        stream = b"q 10 0 0 -4 100 200 cm\nBI\n/IM true\n/W 1\n/H 1\n/BPC 1\nID \x00\nEI Q\nBT /F1 10 Tf (ok) Tj ET"
        ops = text_order.parse_ops(stream)
        self.assertIn("INLINE_IMG", [o.name for o in ops])
        self.assertIn("BT", [o.name for o in ops])

    def test_text_order_handles_clipped_objects_without_leading_cm(self):
        import text_order
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "nocm.pdf"
            with pymupdf.open() as doc:
                pg = doc.new_page(width=612, height=792)
                pg.insert_text((510, 373), "b", fontsize=9)
                doc.save(str(p))
            with pymupdf.open(str(p)) as doc:
                pg = doc[0]
                font = pg.get_fonts()[0][4]
                def no_cm_clip(x, y_pdf, sz, txt):
                    return (
                        f"q 500 400 m 560 400 l 560 440 l 500 440 l h W* n "
                        f"0 0 0 rg BT 0 Tr /{font} {sz} Tf 1 0 0 1 {x} {y_pdf} Tm [({txt})] TJ ET Q"
                    )
                stream = "\n".join([
                    no_cm_clip(515.0, 422.4, 4.6, r"\("),
                    no_cm_clip(517.1, 422.4, 4.6, "i"),
                    no_cm_clip(519.0, 422.4, 4.6, r"\)"),
                    no_cm_clip(514.3, 416.8, 4.6, "t"),
                    no_cm_clip(510.2, 418.3, 9.1, "b"),
                ]).encode("ascii")
                doc.update_stream(pg.get_contents()[0], stream)
                moved = text_order.reorder_page(doc, pg)
                self.assertGreater(moved, 0)
                stream_xs = [round(sp["chars"][0][2][0], 1) for sp in doc[0].get_texttrace()]
                stream_chars = "".join(chr(sp["chars"][0][0]) for sp in doc[0].get_texttrace())
                self.assertEqual(stream_chars, "bt(i)")
                self.assertEqual(stream_xs, sorted(stream_xs))

    def test_protect_vector_plots_keeps_charts_and_spares_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plot.pdf"
            with pymupdf.open() as doc:
                pg = doc.new_page(width=612, height=792)
                for k in range(30):
                    pg.draw_line((60 + k * 4, 100), (60 + k * 4, 200), color=(0, 0, 0), width=0.5)
                pg.insert_text((80, 195), "Energy (meV)", fontsize=8)
                pg.insert_text((80, 225), "Fig. 1. Dispersion curves along high symmetry.", fontsize=9)
                doc.save(str(p))
            with pymupdf.open(str(p)) as doc:
                pg = doc[0]
                lines = layout_fix.page_lines(pg)
                boxes = [
                    _box((50, 80, 260, 210), 0.9, "figure"),
                    _box((50, 212, 320, 240), 0.9, "figure_caption"),
                ]
                out = layout_fix._protect_vector_plots(pg, boxes, lines)
                self.assertEqual([b[2] for b in out], ["isolate_formula", "figure_caption"])

    def test_gutter_shifts_snaps_right_col_and_ignores_hanging_refs(self):
        with pymupdf.open() as src, pymupdf.open() as tgt:
            sp = src.new_page(width=612, height=792)
            tp = tgt.new_page(width=612, height=792)
            for row in range(6):
                y = 220 + row * 14
                sp.insert_text((49, y), "Left column abstract text line padding long enough for the edge.", fontsize=9)
                sp.insert_text((312, y), "Right column intro text line padding long enough for the margin.", fontsize=9)
                tp.insert_text((49, y), "左欄摘要測試內容文字排滿寬度", fontname="china-t", fontsize=9)
            # Offending line shifted 38pt left across gutter (274..520)
            tp.insert_text((274, 234), "右欄第一段翻譯文字不慎左移越過中溝寬度", fontname="china-t", fontsize=9)
            # Normal hanging-indent line staying inside right column (312.9..540)
            tp.insert_text((312.9, 262), "右欄正常參考文獻續行未越過中溝寬度", fontname="china-t", fontsize=9)
            shifts = reflow._gutter_shifts(sp, tp)
            self.assertEqual(len(shifts), 1)
            self.assertAlmostEqual(shifts[0]["anchor"], 274.0, delta=2.0)
            self.assertAlmostEqual(shifts[0]["dx"], 38.0, delta=2.0)

    def test_drop_stale_link_underlines_drops_cjk_and_keeps_english(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_link({"kind": 2, "from": pymupdf.Rect(50, 100, 220, 114), "uri": "https://example.com/a"})
                sp.insert_link({"kind": 2, "from": pymupdf.Rect(50, 160, 220, 174), "uri": "https://example.com/b"})
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((50, 111), "已翻譯中文連結文字穿越底線位置", fontname="china-t", fontsize=10)
                tp.insert_text((50, 170), "https://example.com/b", fontsize=10)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                raw = (
                    b"q n 1 0 0 1 50 679 cm 0 0 1 RG .5 w 0 0 m 160 0 l S n Q\n"
                    b"q n 1 0 0 1 50 620 cm 0 0 1 RG .5 w 0 0 m 160 0 l S n Q\n"
                )
                upd, dropped = reflow._drop_stale_link_underlines(raw, sd[0], td[0])
                self.assertEqual(dropped, 1)
                self.assertNotIn(b"679", upd)
                self.assertIn(b"620", upd)


class R10GenericFixesTests(unittest.TestCase):
    def test_inline_url_shift_closes_gap_and_moves_uri_underline(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((60, 510), "please go to https://www.example.org/info", fontsize=10)
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((60, 510), "請前往", fontname="china-t", fontsize=10)
                tp.insert_text((118, 510), "https://www.example.org/info", fontsize=10)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                shifts = reflow._shifts(sd[0], td[0])
                self.assertEqual(len(shifts), 1)
                self.assertTrue(shifts[0]["shift_link"])
                self.assertLess(shifts[0]["dx"], -20.0)
                # Verify _rewrite shifts a stroked URI underline even when drawn after BT.
                raw = (
                    b"q BT /F1 10 Tf 118 282 TD (h) Tj ET Q\n"
                    b"q n 1 0 0 1 118 280 cm 0 0 1 RG .6 w 0 0 m 120 0 l S n Q\n"
                )
                upd, edits = reflow._rewrite(raw, 792.0, shifts)
                self.assertEqual(edits, 2)
                self.assertNotIn(b"118 280 cm", upd)
                self.assertNotIn(b"118 282 TD", upd)

    def test_inline_number_shift_closes_prose_gap_but_spares_table_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((78, 320), "* Significant increase (p < 0.05).", fontsize=8)
                sp.insert_text((78, 420), "30-34", fontsize=8)
                sp.insert_text((210, 420), "79.4", fontsize=8)
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((78, 320), "* 顯著上升（p <", fontname="china-t", fontsize=8)
                tp.insert_text((178, 320), "0.05).", fontsize=8)
                tp.insert_text((78, 420), "年齡", fontname="china-t", fontsize=8)
                tp.insert_text((120, 420), "79.4", fontsize=8)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                shifts = reflow._shifts(sd[0], td[0])
                self.assertEqual(len(shifts), 1)
                self.assertAlmostEqual(shifts[0]["anchor"], 178.0, delta=2.0)

    def test_chained_inline_number_pulls_trailing_cjk_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((54, 350), "Deaths per 100,000 standard population", fontsize=8.5)
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((54, 350), "每", fontname="china-t", fontsize=8.5)
                tp.insert_text((95, 350), "100,000", fontsize=8.5)
                tp.insert_text((185, 350), "標準人口死亡數", fontname="china-t", fontsize=8.5)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                shifts = reflow._shifts(sd[0], td[0])
                self.assertEqual(len(shifts), 2)
                self.assertLess(shifts[1]["dx"], shifts[0]["dx"])

    def test_fix_underlines_clears_cjk_ink_bottom_by_0_75(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((400, 361.56), "Day 1 (First Day):", fontsize=11)
                sp.draw_rect(pymupdf.Rect(399.36, 362.76, 477.36, 363.48), color=None, fill=(0, 0, 0))
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((400, 364.37), "第 1 天（第一天）：", fontname="china-t", fontsize=10.5)
                tp.insert_text((350, 379.0), "同時服用錠劑", fontname="china-t", fontsize=9.4)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                tl = max(reflow._trace_lines(td[0]), key=lambda t: -t["oy"])
                tl = min(reflow._trace_lines(td[0]), key=lambda t: t["oy"])
                raw = td[0].read_contents() + b"\nq n 0 g 399.36 428.52 78 .72 re f n Q\n"
                upd, n = reflow._fix_underlines(raw, sd[0], td[0])
                self.assertEqual(n, 1)
                td.update_stream(td[0].get_contents()[0], upd)
                rect = next(dr["rect"] for dr in td[0].get_drawings() if dr["rect"].height <= 2.0)
                self.assertGreaterEqual(rect.y0, tl["iy1"] + 0.70)

    def test_fix_banner_lines_centers_and_nudges_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.draw_rect(pymupdf.Rect(60.5, 95.6, 563.8, 96.1), color=None, fill=(0, 0, 0))
                sp.draw_rect(pymupdf.Rect(60.5, 125.0, 563.8, 125.5), color=None, fill=(0, 0, 0))
                sp.insert_text((248, 108), "If prescribed 300 mg Day 1", fontsize=10)
                sp.insert_text((248, 122), "Each dose is taken once daily", fontsize=10)
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                for idx, ch in enumerate("劑量服用"):
                    tp.insert_text((120 + idx * 12, 109), ch, fontname="china-t", fontsize=10)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                font = td[0].get_fonts()[0][4]
                import re as _re
                hexes = _re.findall(r"<[0-9A-Fa-f]+>", td[0].read_contents().decode("latin1"))
                stream = "\n".join([
                    f"q BT /{font} 10 Tf 180 683 TD {hexes[0]} Tj ET Q",
                    f"q BT /{font} 10 Tf 420 683 TD {hexes[1]} Tj ET Q",
                    f"q BT /{font} 10 Tf 95 668 TD {hexes[2]} Tj ET Q",
                    f"q BT /{font} 10 Tf 360 668 TD {hexes[3]} Tj ET Q",
                ]).encode("ascii")
                td.update_stream(td[0].get_contents()[0], stream)
                upd, edits = reflow._fix_banner_lines(stream, sd[0], td[0])
                self.assertGreater(edits, 0)
                td.update_stream(td[0].get_contents()[0], upd)
                xs = sorted({round(sp["bbox"][0], 1) for sp in td[0].get_texttrace() if sp["bbox"][1] > 112})
                center = 0.5 * (xs[0] + xs[-1] + 10.0)
                self.assertAlmostEqual(center, 312.15, delta=8.0)

    def test_fix_bracket_callouts_snaps_bracket_and_clears_callout(self):
        import re as _re
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((466.1, 369.0), "[", fontsize=32, color=(0.65, 0.66, 0.67))
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((469.1, 355.0), "佣", fontname="china-t", fontsize=9)
                tp.insert_text((478.1, 355.0), "金", fontname="china-t", fontsize=9)
                f_en = tp.insert_font(fontname="helv")
                tp.insert_text((519.3, 369.0), "[", fontname="helv", fontsize=35)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                fonts = {f[3]: f[4] for f in td[0].get_fonts()}
                cjk_f = next(v for k, v in fonts.items() if "Helv" not in k)
                en_f = next(v for k, v in fonts.items() if "Helv" in k)
                hexes = _re.findall(r"<[0-9A-Fa-f]+>", td[0].read_contents().decode("latin1"))
                stream = (
                    f"q BT /{cjk_f} 9 Tf 469.1 437 TD {hexes[0]} Tj ET Q\n"
                    f"q BT /{cjk_f} 9 Tf 478.1 437 TD {hexes[1]} Tj ET Q\n"
                    f"q BT /{en_f} 35 Tf 519.3 423 TD ([) Tj ET Q\n"
                ).encode("ascii")
                td.update_stream(td[0].get_contents()[0], stream)
                upd, edits = reflow._fix_bracket_callouts(stream, sd[0], td[0])
                self.assertEqual(edits, 3)
                td.update_stream(td[0].get_contents()[0], upd)
                br_x = next(sp["bbox"][0] for sp in td[0].get_texttrace() if sp["size"] >= 22)
                tx_x = min(sp["bbox"][0] for sp in td[0].get_texttrace() if sp["size"] < 20)
                self.assertAlmostEqual(br_x, 466.1, delta=1.5)
                self.assertGreater(tx_x, 476.0)

    def test_restore_missing_graphic_labels_rot_and_badge(self):
        import text_layer
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=400, height=400)
                for k in range(30):
                    sp.draw_line((40 + k * 2, 50), (40 + k * 2, 120), color=(0, 0, 0), width=0.5)
                sp.insert_text((200, 120), "Intensity (arb. units)", fontsize=8, rotate=90)
                sp.draw_rect(pymupdf.Rect(100, 200, 200, 270), color=None, fill=(0.86, 0.24, 0.30))
                sp.insert_text((112, 232), "BEST", fontsize=18, color=(1, 1, 1))
                sp.insert_text((112, 254), "BUYS", fontsize=18, color=(1, 1, 1))
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=400, height=400)
                tp.draw_rect(pymupdf.Rect(100, 200, 200, 270), color=None, fill=(0.86, 0.24, 0.30))
                td.save(str(tp_p))
            moved = text_layer.fix_file(tp_p, sp_p)
            self.assertEqual(moved, 2)
            with pymupdf.open(str(tp_p)) as td:
                txt = td[0].get_text()
                self.assertIn("Intensity", txt)
                self.assertIn("BEST", txt)
                self.assertIn("BUYS", txt)

    def test_strip_unknown_tags_normalizes_style_nbsp(self):
        out = batching.strip_unknown_tags("<style id='1'>(6)</style>", "可得<style\xa0id='1'>(6)</style>解")
        self.assertEqual(out, "可得<style id='1'>(6)</style>解")

    def test_soft_break_urls_keeps_scheme_and_spares_code_and_words(self):
        src = (
            "請前往 https://www.fda.gov/emergency-preparedness/use-auth "
            "或 IRS.gov/businesses/corporations/list-of-jurisdictions-that-do-not-issue-foreign-tins "
            "治療 COVID-19 並保留 <code>https://a.example/x-y-z-12345678</code> "
            "及 <style id='1'>https://example.org/foo-</style><style id='2'>bar/baz-qux</style>。"
        )
        out = batching.soft_break_urls(src)
        self.assertIn("https://www.fda.gov/\u200bemergency-\u200bpreparedness/\u200buse-\u200bauth", out)
        self.assertIn("IRS.gov/\u200bbusinesses/\u200bcorporations/\u200blist-\u200bof-\u200bjurisdictions-\u200bthat-\u200bdo-\u200bnot-\u200bissue-\u200bforeign-\u200btins", out)
        self.assertNotIn("https:/\u200b/", out)
        self.assertIn("COVID-19", out)
        self.assertIn("<code>https://a.example/x-y-z-12345678</code>", out)
        self.assertIn("<style id='1'>https://example.org/\u200bfoo-</style><style id='2'>bar/\u200bbaz-\u200bqux</style>", out)

    def test_soft_break_urls_recognizes_bare_hosts_split_across_style_spans(self):
        src = "<style id='1'>I</style><style id='2'>R</style><style id='3'>S</style><style id='4'>.gov/path-to-a-long-resource-name</style>"
        out = batching.soft_break_urls(src)
        self.assertIn("<style id='4'>.gov/\u200bpath-\u200bto-\u200ba-\u200blong-\u200bresource-\u200bname</style>", out)

    def test_double_indent_shifts_aligns_jagged_list_items_to_source(self):
        with pymupdf.open() as src, pymupdf.open() as tgt:
            sp = src.new_page(width=612, height=792)
            tp = tgt.new_page(width=612, height=792)
            sp.insert_text((41.0, 60.0), "2-The United States or its agencies.", fontsize=8)
            sp.insert_text((41.0, 72.0), "3-A state, the District of Columbia,", fontsize=8)
            sp.insert_text((36.0, 81.0), "or any political subdivision.", fontsize=8)
            tp.insert_text((41.2, 60.0), "2—美國或其任何機關。", fontname="china-t", fontsize=8)
            tp.insert_text((51.5, 72.0), "3—州、哥倫比亞特區或其任何政治區劃。", fontname="china-t", fontsize=8)
            shifts = reflow._double_indent_shifts(sp, tp)
            self.assertEqual(len(shifts), 1)
            self.assertAlmostEqual(shifts[0]["dx"], -10.5, delta=1.0)

    def test_strip_zwsp_removes_zero_width_space_blocks_only(self):
        from unittest.mock import patch
        with pymupdf.open() as doc:
            pg = doc.new_page(width=400, height=200)
            pg.insert_text((40, 80), "x", fontsize=10)
            font = pg.get_fonts()[0][4]
            stream = (
                f"q 0 0 1 rg BT /{font} 10 Tf 100 120 TD <0041> Tj ET Q "
                f"q 0 0 1 rg BT /{font} 10 Tf 106 120 TD <0236> Tj ET Q "
                f"q 0 0 1 rg BT /{font} 10 Tf 106 120 TD <0042> Tj ET Q"
            ).encode("ascii")
            fake_trace = [{
                "type": 0, "size": 10.0,
                "chars": [
                    (0x41, 0x0041, (100.0, 80.0), (100.0, 72.0, 106.0, 82.0)),
                    (0x200B, 0x0236, (106.0, 80.0), (106.0, 72.0, 106.0, 82.0)),
                    (0x42, 0x0042, (106.0, 80.0), (106.0, 72.0, 112.0, 82.0)),
                ],
            }]
            with patch.object(pymupdf.Page, "get_texttrace", return_value=fake_trace):
                upd, n = reflow._strip_zwsp(stream, pg)
            self.assertEqual(n, 1)
            self.assertIn(b"<0041>", upd)
            self.assertIn(b"<0042>", upd)
            self.assertNotIn(b"<0236>", upd)

    def test_is_late_script_moves_deferred_subscript_back_to_base(self):
        import text_order
        st = ("F1", 12.0, {}, {})
        st_sub = ("F1", 8.4, {}, {})
        ident = (1.0, 0.0, 0.0, 1.0)
        pieces = [
            text_order.Piece([text_order.Glyph(b"Z", 0, 77.4, 253.1, 12.0, ord("Z"), 77.4, 85.4)], st, ident),
            text_order.Piece([text_order.Glyph(b"l", 0, 85.4, 251.7, 8.4, ord("l"), 85.4, 89.4)], st_sub, ident),
            text_order.Piece([text_order.Glyph(b"W", 0, 97.2, 253.3, 12.0, ord("W"), 97.2, 200.0)], st, ident),
            text_order.Piece([text_order.Glyph(b"L", 0, 213.5, 253.3, 12.0, ord("L"), 213.5, 228.4)], st, ident),
            text_order.Piece([text_order.Glyph(b"m", 0, 85.4, 259.0, 8.4, ord("m"), 85.4, 93.9)], st_sub, ident),
        ]
        ordered, moved = text_order._order(pieces)
        self.assertGreater(moved, 0)
        self.assertEqual([it.glyph.code for it in ordered], [b"Z", b"l", b"m", b"W", b"L"])

    def test_fix_inline_math_overlaps_pushes_cjk_only_and_keeps_formula(self):
        from unittest.mock import patch
        with pymupdf.open() as doc:
            pg = doc.new_page(width=612, height=792)
            pg.insert_text((40, 80), "x", fontsize=10)
            font = pg.get_fonts()[0][4]
            stream = (
                f"q BT /{font} 9.96 Tf 405 386 TD (0) Tj ET Q "
                f"q BT /{font} 6.97 Tf 410 388 TD (-) Tj ET Q "
                f"q BT /{font} 6.97 Tf 416 388 TD (2) Tj ET Q "
                f"q BT /{font} 6.97 Tf 420 388 TD (0) Tj ET Q "
                f"q BT /{font} 9.96 Tf 412 386 TD <0041> Tj ET Q "
                f"q BT /{font} 9.96 Tf 422 386 TD <0042> Tj ET Q "
                f"q BT /{font} 9.96 Tf 485 386 TD (|) Tj ET Q"
            ).encode("ascii")
            fake_trace = [{
                "type": 0, "size": 9.96,
                "chars": [
                    (ord("0"), 1, (405.0, 406.0), (405.0, 398.0, 410.0, 408.0)),
                    (ord("|"), 2, (485.0, 406.0), (485.0, 398.0, 488.0, 408.0)),
                    (ord("以"), 3, (412.0, 406.0), (412.0, 398.0, 422.0, 408.0)),
                    (ord("下"), 4, (422.0, 406.0), (422.0, 398.0, 432.0, 408.0)),
                ],
            }, {
                "type": 0, "size": 6.97,
                "chars": [
                    (ord("-"), 5, (410.0, 404.0), (410.0, 399.0, 416.0, 406.0)),
                    (ord("2"), 6, (416.0, 404.0), (416.0, 399.0, 420.0, 406.0)),
                    (ord("0"), 7, (420.0, 404.0), (420.0, 399.0, 424.0, 406.0)),
                ],
            }]
            with patch.object(pymupdf.Page, "get_texttrace", return_value=fake_trace):
                upd, n = reflow._fix_inline_math_overlaps(stream, pg)
            self.assertEqual(n, 2)
            self.assertIn(b"420 388 TD (0)", upd)
            self.assertIn(b"425.8 386 TD <0041>", upd)
            self.assertIn(b"485 386 TD (|)", upd)

    def test_fix_shrunk_table_lines_restores_echoed_ascii_and_cjk_header(self):
        import re as _re
        with pymupdf.open() as sd, pymupdf.open() as td:
            sp = sd.new_page(width=612, height=792)
            tp = td.new_page(width=612, height=792)
            sp.draw_rect(pymupdf.Rect(309, 478, 339, 495), color=(0.5, 0.5, 0.5), width=0.8)
            sp.draw_line((309, 478), (339, 478))
            sp.draw_line((309, 495), (339, 495))
            sp.draw_line((309, 478), (309, 495))
            sp.draw_line((339, 478), (339, 495))
            sp.insert_text((313.1, 488.0), "list", fontsize=8.0)
            tp.insert_text((313.7, 488.0), "list", fontsize=4.8)
            font = tp.get_fonts()[0][4]
            stream = b"q BT /" + font.encode("ascii") + b" 4.8 Tf 313.7 304 TD (list) Tj ET Q"
            upd, n = reflow._fix_shrunk_table_lines(stream, sp, tp)
            self.assertEqual(n, 1)
            self.assertTrue(_re.search(rb"8(?:\.0+)?\s+Tf", upd))

    def test_is_late_script_restores_short_jump_subscript(self):
        import text_order
        st = ("F1", 12.0, {}, {})
        st_sub = ("F1", 8.4, {}, {})
        ident = (1.0, 0.0, 0.0, 1.0)
        pieces = [
            text_order.Piece([text_order.Glyph(b"Z", 0, 250.7, 253.1, 12.0, ord("Z"), 250.7, 258.7)], st, ident),
            text_order.Piece([text_order.Glyph(b"a", 0, 270.5, 253.3, 12.0, ord("a"), 270.5, 288.8)], st, ident),
            text_order.Piece([text_order.Glyph(b"m", 0, 258.7, 259.0, 8.4, ord("m"), 258.7, 267.1)], st_sub, ident),
        ]
        ordered, moved = text_order._order(pieces)
        self.assertGreater(moved, 0)
        self.assertEqual([it.glyph.code for it in ordered], [b"Z", b"m", b"a"])

    def test_fix_detached_hats_centers_inline_hat_and_indicator_hat(self):
        from unittest.mock import patch
        with pymupdf.open() as sd, pymupdf.open() as td:
            sp = sd.new_page(width=612, height=792)
            tp = td.new_page(width=612, height=792)
            tp.insert_text((400, 200), "X", fontsize=10)
            font = tp.get_fonts()[0][4]
            stream = (
                f"q BT /{font} 9.2 Tf 429.3 263.9 TD (^) Tj ET Q "
                f"q BT /{font} 9.2 Tf 435.4 263.9 TD (1) Tj ET Q "
                f"q BT /{font} 9.2 Tf 439.7 263.9 TD (() Tj ET Q "
                f"q BT /{font} 9.2 Tf 443.7 263.9 TD (X) Tj ET Q "
                f"q BT /{font} 9.2 Tf 500.0 263.9 TD (^) Tj ET Q "
                f"q BT /{font} 9.2 Tf 503.4 263.9 TD (X) Tj ET Q"
            ).encode("ascii")
            src_trace = [{"type": 0, "size": 9.5, "chars": [(0x02C6, 1, (400.0, 200.0), (400.0, 192.0, 403.5, 200.0))]}]
            tgt_trace = [{
                "type": 0, "size": 9.2,
                "chars": [
                    (0x02C6, 1, (429.3, 528.1), (429.3, 520.0, 432.7, 528.1)),
                    (ord("1"), 2, (435.4, 528.1), (435.4, 520.0, 439.5, 528.1)),
                    (ord("("), 3, (439.7, 528.1), (439.7, 520.0, 443.5, 528.1)),
                    (ord("X"), 4, (443.7, 528.1), (443.7, 520.0, 450.5, 528.1)),
                    (0x02C6, 5, (500.0, 528.1), (500.0, 520.0, 503.4, 528.1)),
                    (ord("X"), 6, (503.4, 528.1), (503.4, 520.0, 510.2, 528.1)),
                ],
            }]
            with patch.object(pymupdf.Page, "get_texttrace", side_effect=[src_trace, tgt_trace]):
                upd, n = reflow._fix_detached_hats(stream, sp, tp)
            self.assertEqual(n, 2)
            self.assertNotIn(b"429.3 263.9 TD", upd)
            self.assertNotIn(b"500.0 263.9 TD", upd)

    def test_fix_bracket_callouts_handles_far_drift_and_left_margin_text(self):
        import re as _re
        with tempfile.TemporaryDirectory() as tmp:
            sp_p, tp_p = Path(tmp) / "s.pdf", Path(tmp) / "t.pdf"
            with pymupdf.open() as sd:
                sp = sd.new_page(width=612, height=792)
                sp.insert_text((428.8, 460.0), "[", fontsize=32, color=(0.65, 0.66, 0.67))
                sp.insert_text((396.7, 545.0), "[", fontsize=32, color=(0.65, 0.66, 0.67))
                sd.save(str(sp_p))
            with pymupdf.open() as td:
                tp = td.new_page(width=612, height=792)
                tp.insert_text((55.3, 533.9), "申", fontname="china-t", fontsize=11)
                tp.insert_text((400.5, 532.8), "此", fontname="china-t", fontsize=9)
                tp.insert_font(fontname="helv")
                tp.insert_text((558.3, 460.0), "[", fontname="helv", fontsize=38)
                tp.insert_text((396.7, 545.0), "[", fontname="helv", fontsize=38)
                td.save(str(tp_p))
            with pymupdf.open(str(sp_p)) as sd, pymupdf.open(str(tp_p)) as td:
                fonts = {f[3]: f[4] for f in td[0].get_fonts()}
                cjk_f = next(v for k, v in fonts.items() if "Helv" not in k)
                en_f = next(v for k, v in fonts.items() if "Helv" in k)
                hexes = _re.findall(r"<[0-9A-Fa-f]+>", td[0].read_contents().decode("latin1"))
                stream = (
                    f"q BT /{cjk_f} 11 Tf 55.3 258.1 TD {hexes[0]} Tj ET Q\n"
                    f"q BT /{cjk_f} 9 Tf 400.5 259.2 TD {hexes[1]} Tj ET Q\n"
                    f"q BT /{en_f} 38 Tf 558.3 332.0 TD ([) Tj ET Q\n"
                    f"q BT /{en_f} 38 Tf 396.7 247.0 TD ([) Tj ET Q\n"
                ).encode("ascii")
                new_xref = td.get_new_xref()
                td.update_object(new_xref, "<<>>")
                td.update_stream(new_xref, stream)
                td.xref_set_key(td[0].xref, "Contents", f"{new_xref} 0 R")
                upd, edits = reflow._fix_bracket_callouts(stream, sd[0], td[0])
                self.assertEqual(edits, 2)
                td.update_stream(new_xref, upd)
                br_xs = sorted(round(sp["bbox"][0], 1) for sp in td[0].get_texttrace() if sp["size"] >= 22)
                self.assertEqual(br_xs, [396.7, 428.8])
                ci_x = next(sp["bbox"][0] for sp in td[0].get_texttrace() if sp["size"] < 10)
                self.assertGreater(ci_x, 408.0)


class UniqueFormulaRuleShiftTests(unittest.TestCase):
    def test_moves_only_short_rule_with_one_formula_owner(self):
        rules = [(10.0, 20.0, 15.0, "fraction"), (0.0, 30.0, 100.0, "table")]
        boxes = [(8.0, 15.0, 18.0, 25.0, 4.0, "formula-A")]
        self.assertEqual(
            reflow._unique_formula_rule_shifts(rules, boxes),
            [("fraction", 4.0, "formula-A")],
        )

    def test_refuses_overlapping_formula_owners_and_ambiguous_delta(self):
        rules = [(10.0, 20.0, 15.0, "fraction")]
        overlapping = [
            (8.0, 15.0, 18.0, 25.0, 4.0, "formula-A"),
            (9.0, 15.0, 19.0, 25.0, 4.0, "formula-B"),
        ]
        ambiguous = [
            (8.0, 15.0, 18.0, 25.0, 4.0, "formula-A"),
            (8.0, 15.0, 18.0, 25.0, 5.0, "formula-A"),
        ]
        self.assertEqual(reflow._unique_formula_rule_shifts(rules, overlapping), [])
        self.assertEqual(reflow._unique_formula_rule_shifts(rules, ambiguous), [])

    def test_rejects_long_table_rules(self):
        rules = [(0.0, 20.0, 100.0, "table")]
        boxes = [(0.0, 15.0, 100.0, 25.0, 4.0, "wide-region")]
        self.assertEqual(reflow._unique_formula_rule_shifts(rules, boxes), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
