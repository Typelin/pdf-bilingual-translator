"""Regression tests for source-referenced metric and header geometry."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import table_metrics as tm

TRACE = Path(Path(__file__).resolve().parents[3] / 'outputs/tasks/pdf-bilingual-20261217/codex_acceptance_1219/r14_run/dsh_r17/trace_3')


class MetricTests(unittest.TestCase):
    def test_matching_requires_distinct_token_and_room(self):
        def word(x, y, val):
            return (x, y, x+20, y+8, val)
        src = [word(50+i*40, y, f'{i+1}.{y}') for y in (100, 112) for i in range(4)]
        tgt = [word(46, 100, '1.100')] + src[1:]
        glyphs = [{'ch': ch, 'ox': 46+i*4, 'oy': 106, 'size': 6,
                   'bb': (46+i*4, 101, 50+i*4, 107)} for i,ch in enumerate('1.100')]
        def count(s, t, g=glyphs):
            return len(list(tm._numeric_plans(s, t, g)))
        self.assertEqual(count(src, tgt), 1)
        self.assertEqual(count(src, [word(46, 100, '1.101')]+tgt[1:]), 0)
        self.assertEqual(count(src+[word(210, 100, '1.100')], tgt), 0)
        self.assertEqual(count(src, tgt+[word(210, 100, '1.100')]), 0)
        self.assertEqual(count(src, tgt+[word(69, 100, 'extra')]), 0)
        self.assertEqual(count(src, tgt, glyphs[:-1]), 0)
        self.assertEqual(count(src[:4], tgt), 0)
        self.assertEqual(count(src+[word(29, 100, 'prefix')], tgt), 0)

    def test_method_boundary_requires_verified_source_and_partial_move(self):
        with fitz.open() as d:
            p = d.new_page()
            p.insert_text((40, 60), 'ABC+XZ', fontsize=10)
            grid = tm.tc.TableGrid(20, 120, 40, 100, [40,70,100], [20,70,120], False)
            pts = [tm._pt(g) for g in tm.tc._target_glyphs(p)]
            full = {'per_glyph': dict.fromkeys(pts)}
            split = {'per_glyph': dict.fromkeys(pts[:2])}
            unrelated = {'per_glyph': {(300, 50): None}}
            with patch.object(tm.tc, 'infer_tables', return_value=[grid]):
                self.assertEqual(tm.protect_header_tokens(p,p,[split,unrelated,full]), [unrelated,full])
                blank = d.new_page()
                self.assertEqual(tm.protect_header_tokens(blank,d[0],[split]), [split])

    def test_protect_parenthesized_units_and_aligned_uncertainties(self):
        with fitz.open() as d:
            p = d.new_page()
            p.insert_text((40, 60), 'avg (ms)', fontsize=10)
            p.insert_text((40, 90), '± 0.012', fontsize=10)
            grid = tm.tc.TableGrid(20, 120, 40, 100, [40,70,100], [20,70,120], False)
            gs = tm.tc._target_glyphs(p)
            plans = [{'per_glyph': {tm._pt(g): None}} for g in gs if g['ch'] in ('m','2')]
            self.assertEqual(len(plans), 2)
            with patch.object(tm.tc, 'infer_tables', return_value=[grid]):
                self.assertEqual(tm.protect_header_tokens(p,p,plans), [])

    @unittest.skipUnless((TRACE/'02_before_reflow.pdf').is_file(), 'optional local table trace')
    def test_real_trace_restores_metrics_with_no_second_pass_drift(self):
        with fitz.open(TRACE/'02_source.pdf') as ds, fitz.open(TRACE/'02_before_reflow.pdf') as dt:
            s,p = ds[6],dt[6]
            def words(pg):
                return {w[4]:w for w in pg.get_text('words') if 144<w[1]<153}
            orig, before = words(s), words(p)
            data, n = tm.fix_page(p.read_contents(),s,p)
            self.assertGreater(n,0)
            refs = p.get_contents()
            dt.update_stream(refs[0],data)
            for ref in refs[1:]:
                dt.update_stream(ref,b'')
            p = dt.reload_page(p)
            after = words(p)
            for token in ('7.025','107.90','306,139','79,399'):
                self.assertAlmostEqual(tm._cx(after[token]),tm._cx(orig[token]),delta=.15)
            for token in ('34.86','97','42.90','37.69'):
                self.assertEqual(before[token][:5],after[token][:5])
            self.assertGreater(after['7.025'][0]-after['34.86'][2],4)
            self.assertGreater(after['107.90'][0]-after['97'][2],4)
            self.assertGreater(after['306,139'][2]-after['306,139'][0],19)
            self.assertEqual(tm.fix_page(data,s,p)[1],0)
