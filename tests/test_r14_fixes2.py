"""Regression tests for r14 second-batch root-cause fixes."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import batching  # noqa: E402
import engine_patches  # noqa: E402
import layout_fix  # noqa: E402
import pdf_style  # noqa: E402
import reflow  # noqa: E402


def _mk_box(b, name="plain text"):
    return (tuple((64, float(v)) for v in b), 0.9, name)


class R14SecondBatchTests(unittest.TestCase):
    def test_protect_google_placeholders_normalizes_retries_and_repairs(self):
        src = "Compute {v0} and <style id='1'>{v1}</style> for x."
        # 1) Whitespace inside { v 0 } and stray style wrapper on {v1}.
        out = engine_patches._protect_google_placeholders(
            src,
            "計算 { v 0 } 與 <style id='1'>{v1}</style>。",
            lambda: (_ for _ in ()).throw(AssertionError("should not retry")),
        )
        self.assertTrue(batching.placeholders_match(src, out), out)
        # 2) Missing {v1} succeeds on retry.
        calls = []
        out2 = engine_patches._protect_google_placeholders(
            src,
            "計算 {v0}。",
            lambda: (calls.append(1), "計算 {v0} 與 {v1}。")[1],
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(batching.placeholders_match(src, out2), out2)
        # 3) Missing {v1} after failed retry repairs deterministically.
        out3 = engine_patches._protect_google_placeholders(
            src,
            "計算 {v0}。",
            lambda: "仍缺佔位符",
        )
        self.assertTrue(batching.placeholders_match(src, out3), out3)

    def test_mask_urls_and_placeholder_joined_identifiers(self):
        # URLs with trailing punctuation and style tags.
        src_url = "Visit <style id='1'>www.irs.gov/EIN</style>, or https://www.fda.gov/test/a-b."
        masked, table = batching.mask_identifiers(src_url)
        self.assertIn("[[URL0]]", masked)
        self.assertIn("[[URL1]]", masked)
        self.assertNotIn("www.irs.gov/EIN", masked)
        self.assertNotIn("https://www.fda.gov/test/a-b", masked)
        restored, ok = batching.restore_identifiers(masked, table)
        self.assertTrue(ok)
        self.assertEqual(restored, src_url)

        # Identifiers whose underscore was tokenized into {vN} by BabelDOC.
        src_id = "native C{v8}igl.slim{v9}precompute / slim{v10}solve"
        masked_id, tbl_id = batching.mask_identifiers(src_id)
        self.assertIn("C{v8}[[ID0]]", masked_id)
        self.assertIn("[[ID1]]", masked_id)
        self.assertEqual(batching.restore_identifiers(masked_id, tbl_id), (src_id, True))

        src_id2 = "See flip{v11}patch, 2d{v13}simple, and WeberZorin{v20}fig19."
        masked_id2, tbl_id2 = batching.mask_identifiers(src_id2)
        self.assertIn("[[ID0]]", masked_id2)
        self.assertIn("[[ID1]]", masked_id2)
        self.assertIn("[[ID2]]", masked_id2)
        self.assertEqual(batching.restore_identifiers(masked_id2, tbl_id2), (src_id2, True))

        # Unbalanced <style> tag edge balancing around masked identifier.
        src_edge = "call igl.slim_<style id='1'>precompute</style> now"
        masked_edge, tbl_edge = batching.mask_identifiers(src_edge)
        self.assertEqual(batching.restore_identifiers(masked_edge, tbl_edge), (src_edge, True))

    def test_ruled_prose_cells_positive_and_negative(self):
        # Positive: 2-column ruled prose/bullet table with >=3 horizontal rules.
        rules = [(40.0, 100.0, 300.0), (40.0, 130.0, 300.0), (40.0, 180.0, 300.0)]
        vrules = [(160.0, 100.0, 180.0)]
        lines = [
            (45.0, 106.0, 150.0, 118.0, "IF the payment is for"),
            (166.0, 106.0, 290.0, 118.0, "THEN exempt payee is"),
            (45.0, 136.0, 155.0, 148.0, "• First prose bullet item"),
            (45.0, 149.0, 155.0, 161.0, "continued on a second line"),
            (45.0, 162.0, 155.0, 174.0, "• Second bullet inside same cell"),
            (166.0, 136.0, 292.0, 148.0, "Exempt payees 1 through 4 and"),
            (166.0, 149.0, 292.0, 161.0, "all eligible corporations."),
        ]
        out = layout_fix._ruled_prose_cells((40.0, 100.0, 300.0, 180.0), lines, rules, vrules, _mk_box)
        self.assertIsNotNone(out)
        self.assertEqual(len(out), 5, out)
        self.assertTrue(all(item[2] == "plain text" for item in out))

        # Negative 1: numeric matrix without prose.
        num_lines = [
            (45.0, 106.0, 100.0, 118.0, "123 456"),
            (166.0, 106.0, 220.0, 118.0, "789 012"),
            (45.0, 136.0, 100.0, 148.0, "1.2 3.4"),
            (166.0, 136.0, 220.0, 148.0, "5.6 7.8"),
        ]
        self.assertIsNone(
            layout_fix._ruled_prose_cells((40.0, 100.0, 300.0, 180.0), num_lines, rules, vrules, _mk_box)
        )
        # Negative 2: no vertical divider.
        self.assertIsNone(
            layout_fix._ruled_prose_cells((40.0, 100.0, 300.0, 180.0), lines, rules, [], _mk_box)
        )

    def test_split_bullet_items_clamps_outer_bounds(self):
        # Tall 12pt bullet glyph starts at y0=175.6 while parent box starts at 181.1.
        lines = [
            (315.8, 175.6, 401.5, 192.7, "• Broker proceeds."),
            (315.8, 186.8, 553.3, 203.9, "• Short-term original issue discount"),
            (315.0, 199.9, 389.8, 214.1, "(short-term OID)."),
        ]
        boxes = [_mk_box((314.5, 181.1, 558.1, 213.0), "plain text")]
        rect = lambda item: [c[1] for c in item[0]]
        out = layout_fix._split_bullet_items(boxes, lines, [], rect, _mk_box)
        self.assertEqual(len(out), 2)
        self.assertGreaterEqual(rect(out[0])[1], 181.1)
        self.assertLessEqual(rect(out[-1])[3], 213.0)

    def test_place_phrases_relocates_direct_goto_tagged_code(self):
        src = pymupdf.open()
        src.new_page(width=400, height=200)
        src.new_page(width=400, height=200)
        sp = src[0]
        sp.insert_text((50, 80), "see in-situ conversion (M1) here", fontsize=10, color=(0, 0.4, 0.8))
        r = sp.search_for("in-situ conversion (M1)")[0]
        links = [{"kind": pymupdf.LINK_GOTO, "from": r, "page": 1, "to": pymupdf.Point(10, 10)}]

        tgt = pymupdf.open()
        tp = tgt.new_page(width=400, height=200)
        tp.insert_text((50, 62), "如就地轉換（M1）所述。", fontsize=10, fontname="china-ts", color=(0, 0.4, 0.8))
        ink, sfonts = [], []
        stxt, sbx = pdf_style._link_text(sp, ink, sfonts)
        labels = []
        for i, lk in enumerate(links):
            ids = [k for k, b in enumerate(sbx) if b and lk["from"].intersects(pymupdf.Rect(*b)) and stxt[k].strip()]
            if ids:
                labels.append((i, stxt[ids[0]:ids[-1] + 1], ids))
        self.assertTrue(labels, f"no labels found in {stxt!r}")
        rects = {i: links[i]["from"] for i, _, _ in labels}
        pdf_style._place_phrases(tp, links, labels, stxt, ink, rects)
        moved_rect = rects[labels[0][0]]
        self.assertLess(moved_rect.y0, 70.0)
        hit = tp.get_text("text", clip=moved_rect)
        self.assertIn("M1", hit)
        self.assertIn("就地", hit)
        src.close()
        tgt.close()

    def test_vertical_cjk_overlaps_empty_safe_and_lifts_colliding_row(self):
        doc = pymupdf.open()
        pg = doc.new_page(width=400, height=200)
        upd, edits = reflow._fix_vertical_cjk_overlaps(b"q Q", pg)
        self.assertEqual(edits, 0)
        self.assertEqual(upd, b"q Q")
        # Real BabelDOC-style glyph TD ops overlapping vertically by ~1.1pt.
        pg.insert_text((50, 82.6), "混合實體", fontsize=10, fontname="china-ts")
        pg.insert_text((114, 80.0), "6", fontsize=10)
        pg.insert_text((50, 91.5), "政府間協定", fontsize=10, fontname="china-ts")
        data = b"q BT /china-ts 10 Tf 50 117.4 TD <6df7> Tj ET Q"
        upd2, edits2 = reflow._fix_vertical_cjk_overlaps(data, pg)
        self.assertEqual(edits2, 1)
        self.assertNotIn(b"117.4 TD", upd2)
        doc.close()

    def test_first_line_shifts_does_not_throw_left_column_into_right_column(self):
        # Two-column page mimicking supp02 p3: left paragraph first line gets an
        # extra CJK indent (x=70.1 vs source 60.0) and extends right up to 310.0,
        # while the right column already occupies x=322..564 on the exact same row.
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((60, 62), "In practice it is desirable to avoid recompiling Python", fontsize=9.5)
        sp.insert_text((50, 74), "interpreter. As such dynamic loading is common.", fontsize=9.5)
        sp.insert_text((322, 62), "The performance aspect will be evaluated under", fontsize=9.5)
        sp.insert_text((312, 74), "mance (RQ3), based on concerns in Section II.D.", fontsize=9.5)

        tgt = pymupdf.open()
        tp = tgt.new_page(width=612, height=792)
        tp.insert_text((70.1, 62), "在實務上最好避免重新編譯直譯器因此這樣做", fontsize=10, fontname="china-ts")
        tp.insert_text((50.1, 74), "動態載入是繫結最常用的方法這需要使用共用", fontsize=10, fontname="china-ts")
        tp.insert_text((322, 62), "The performance aspect will be evaluated under", fontsize=9.5)
        tp.insert_text((312, 74), "mance (RQ3), based on concerns in Section II.D.", fontsize=9.5)

        self.assertEqual(reflow._first_line_shifts(sp, tp), [])
        src.close()
        tgt.close()


if __name__ == "__main__":
    unittest.main()
