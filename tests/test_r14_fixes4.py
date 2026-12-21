"""Regression tests for generic defects caught during r14 sealed blind holdout."""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import layout_fix  # noqa: E402
import reflow  # noqa: E402


def _box(coords, label="plain text", score=0.95):
    return (tuple((64, float(v)) for v in coords), score, label)


def _rect(item):
    return [c[1] for c in item[0]]


class R14Fixes4Tests(unittest.TestCase):
    def test_trim_watermark_overlap_keeps_prose_initials(self):
        doc = pymupdf.open()
        page = doc.new_page(width=420, height=620)
        # Vertical rotated margin stamp overlapping body x0=33.5 by 2.5pt
        page.insert_text((30, 380), "arXiv:1603.05027v3 [cs.CV] 25 Jul 2016", fontsize=18, rotate=90)
        page.insert_text((34, 330), "Deep residual networks consist of stacked units.", fontsize=10)
        page.insert_text((34, 342), "Each unit can be expressed in a general form:", fontsize=10)
        plines = layout_fix.page_lines(page)
        boxes = [
            _box((33.5, 321.1, 379.4, 345.3), "plain text"),
            _box((14.9, 39.3, 36.0, 383.1), "abandon"),
        ]
        out = layout_fix._trim_watermark_overlap(page, boxes, plines)
        ab = [b for b in out if b[2] == "abandon"]
        self.assertEqual(len(ab), 1)
        self.assertLessEqual(_rect(ab[0])[2], 33.1)
        doc.close()

    def test_split_footnote_runs_handles_abandon_urls_and_continuations(self):
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((319.9, 720), "1", fontsize=6)
        page.insert_text((323.5, 720), "https://example.org/a", fontsize=9)
        page.insert_text((319.9, 731), "2", fontsize=6)
        page.insert_text((323.5, 731), "http://example.org/b", fontsize=9)
        page.insert_text((319.9, 742), "3", fontsize=6)
        page.insert_text((323.5, 742), "In all cases we set 4H,", fontsize=9)
        page.insert_text((307.3, 753), "i.e., 3072 for H = 768.", fontsize=9)
        page.insert_text((319.9, 764), "4", fontsize=6)
        page.insert_text((323.5, 764), "We note that in the literature...", fontsize=9)
        lines = layout_fix.page_lines(page)
        glyphs = layout_fix.page_glyphs(page)
        boxes = [_box((306.3, 711.0, 526.6, 770.0), "abandon")]
        out = layout_fix._split_footnote_runs(boxes, lines, _rect, _box, glyphs, page.rect.height)
        plain = [b for b in out if b[2] == "plain text"]
        self.assertEqual(len(plain), 4)
        # Ensure wrapped continuation stays attached to footnote 3, not split off.
        self.assertGreater(_rect(plain[2])[3] - _rect(plain[2])[1], 18.0)
        # Ensure top-margin abandon stamps are never converted to plain text.
        top_boxes = [_box((306.3, 10.0, 526.6, 65.0), "abandon")]
        self.assertEqual(
            layout_fix._split_footnote_runs(top_boxes, lines, _rect, _box, glyphs, page.rect.height),
            top_boxes,
        )
        doc.close()

    def test_reflow_shifts_pulls_stranded_trailing_period(self):
        src = pymupdf.open()
        sp = src.new_page(width=612, height=792)
        sp.insert_text((108.0, 740.0), "31st Conference on Neural Information Processing Systems, USA.", fontsize=9)
        tgt = pymupdf.open()
        tp = tgt.new_page(width=612, height=792)
        # Simulate Chinese shorter line with '.' stranded 100pt to the right.
        tp.insert_text((108.4, 740.0), "第31屆神經資訊處理系統會議", fontname="china-t", fontsize=9)
        tp.insert_text((360.0, 740.0), ".", fontsize=9)
        shifts = reflow._shifts(sp, tp)
        self.assertTrue(any(abs(s["anchor"] - 360.0) < 2.0 and s["dx"] < -80.0 for s in shifts), shifts)
        src.close()
        tgt.close()

    def test_reflow_align_and_spread_cramped_rows(self):
        r1 = Path(Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/blind_holdout_v5/docs/sealed-01/result.json')
        r3 = Path(Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/blind_holdout_v5/docs/sealed-03/result.json')
        if not (r1.is_file() and r3.is_file()):
            self.skipTest("sealed blind artifacts not available")
        import json
        d1 = json.loads(r1.read_text("utf-8"))
        d3 = json.loads(r3.read_text("utf-8"))
        with tempfile.TemporaryDirectory() as td:
            # Verify sealed-01 p6 Table 1 baseline alignment and p1 footer dot.
            p1 = Path(td) / "s01.pdf"
            shutil.copy2(d1["outputs"]["translated.pdf"]["path"], p1)
            reflow.fix_file(p1, d1["source"])
            with pymupdf.open(p1) as doc:
                dots = [
                    sp for b in doc[0].get_text("dict", clip=pymupdf.Rect(90, 725, 500, 750))["blocks"]
                    for ln in b.get("lines", []) for sp in ln["spans"] if sp["text"].strip() == "."
                ]
                self.assertTrue(dots and dots[0]["bbox"][0] < 380.0, dots)
                t1 = {
                    "".join(sp["text"] for sp in ln["spans"]).strip(): round(ln["spans"][0]["origin"][1], 1)
                    for b in doc[5].get_text("dict", clip=pymupdf.Rect(115, 110, 235, 188))["blocks"]
                    for ln in b.get("lines", [])
                }
                self.assertLessEqual(t1["卷積"] - 170.5, 1.0, t1)
                self.assertGreaterEqual(t1["自我注意力（受限）"] - t1["卷積"], 10.0, t1)
            # Verify sealed-03 p14 cramped URL line separation.
            p3 = Path(td) / "s03.pdf"
            shutil.copy2(d3["outputs"]["translated.pdf"]["path"], p3)
            reflow.fix_file(p3, d3["source"])
            with pymupdf.open(p3) as doc:
                ys = {}
                for b in doc[13].get_text("dict", clip=pymupdf.Rect(300, 385, 535, 430))["blocks"]:
                    for ln in b.get("lines", []):
                        txt = "".join(sp["text"] for sp in ln["spans"]).strip()
                        if "我們在表" in txt:
                            ys["top"] = ln["spans"][0]["origin"][1]
                        if "出自" in txt and "gluebenchmark" in txt:
                            ys["bot"] = ln["spans"][0]["origin"][1]
                self.assertIn("top", ys)
                self.assertIn("bot", ys)
                self.assertGreaterEqual(ys["bot"] - ys["top"], 11.0, ys)


if __name__ == "__main__":
    unittest.main()
