"""Booktabs subcolumns may not be collapsed onto their grouping rule."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import table_metrics as tm

DATA = Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/dsh_r17/anchor_live'


class SubHeaderTests(unittest.TestCase):
    def _probe(self, *, line=True, single=False):
        with fitz.open() as pdf:
            p = pdf.new_page()
            p.insert_text((58, 60), 'Model', fontsize=8)
            if line:
                p.draw_line((33, 64), (105, 64), width=.5)
            if not single:
                p.insert_text((36, 74), 'Loss', fontsize=8)
            p.insert_text((80, 74), 'Rate', fontsize=8)
            grid = tm.tc.TableGrid(20, 200, 48, 120, [48, 80, 120], [20, 118, 200], False)
            gs = [g for g in tm.tc._target_glyphs(p) if g['oy'] == 74 and g['ox'] > 70]
            self.assertEqual(len(gs), 4)
            move = lambda dy: {'per_glyph': {tm._pt(g): (g['ox'], g['oy'] + dy, 8) for g in gs}}
            safe, unsafe = move(-1), move(-9)
            with patch.object(tm.tc, 'infer_tables', return_value=[grid]):
                return tm.protect_header_tokens(p, p, [safe, unsafe]), safe, unsafe

    def test_prevent_crossing_but_keep_safe_adjustment(self):
        result, safe, _ = self._probe()
        self.assertEqual(result, [safe])

    def test_shifted_unique_identifier_remains_atomic(self):
        with fitz.open() as doc:
            doc.new_page().insert_text((90, 60), 'MOD+FIT', fontsize=8)
            doc.new_page().insert_text((64, 60), 'MOD+FIT', fontsize=8)
            grid = tm.tc.TableGrid(20, 200, 48, 120, [48, 80, 120], [20, 118, 200], False)
            gs = tm.tc._target_glyphs(doc[1])
            whole = {'per_glyph': {tm._pt(g): (g['ox']+2, g['oy'], 8) for g in gs}}
            part = {'per_glyph': dict(list(whole['per_glyph'].items())[3:])}
            with patch.object(tm.tc, 'infer_tables', return_value=[grid]):
                self.assertEqual(tm.protect_header_tokens(doc[0], doc[1], [part, whole]), [whole])

    def test_no_rule_or_single_subcolumn_means_no_veto(self):
        for options in ({'line': False}, {'single': True}):
            result, safe, unsafe = self._probe(**options)
            self.assertEqual(result, [safe, unsafe])

    @unittest.skipUnless((DATA/'02_before_reflow.pdf').is_file(), 'optional local live trace')
    def test_real_header_does_not_cross_or_stack(self):
        with fitz.open(DATA/'02_source.pdf') as src, fitz.open(DATA/'02_before_reflow.pdf') as pdf:
            p = pdf[6]
            def headers(page):
                return [w[:5] for w in page.get_text('words') if 132.5 < tm._cy(w) < 144 and
                        ('T2T' in w[4] or 'fin' in w[4] or '@100' in w[4] or w[4] == 'SG') and w[0] < 405]
            before = headers(p)
            self.assertEqual(len(before), 10)
            data, _, _ = tm.tc.fix_page(p.read_contents(), src[6], p)
            ref = pdf.get_new_xref()
            pdf.update_object(ref, '<<>>')
            pdf.update_stream(ref, data)
            p.set_contents(ref)
            self.assertEqual(headers(pdf.reload_page(p)), before)
