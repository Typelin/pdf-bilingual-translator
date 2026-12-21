"""Regression guards for booktabs sections and merged headers."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import table_cells as tc


class SectionBands(unittest.TestCase):
    def setUp(self):
        self.tbl = tc.TableGrid(0, 120, 0, 50, [0, 20, 50], [0, 52, 95, 120], False)
        self.src = [dict(text=t, x0=x, x1=e, oy=y, sz=8) for t, x, e, y in
                    [('Group', 50, 70, 30), ('model', 0, 30, 40),
                     ('12', 60, 68, 40), ('34', 80, 88, 40), ('56', 100, 108, 40)]]
        self.g = [dict(ch=c, ox=x, oy=y, x0=x, x1=x+s, size=s) for c,x,y,s in
                  [('新',50,30,6), ('組',50,39,6), ('別',50,48,6), ('例',0,42,8)]]
        self.g += [dict(ch=c, ox=x, oy=40, x0=x, x1=x+4, size=8) for c,x in zip('123456',[60,64,80,84,100,104])]

    def test_restores_spanning_label_not_numbers(self):
        per = tc._section_band(self.tbl, self.src, self.g)
        self.assertEqual([per[50, y] for y in (30,39,48)], [(48,30,8),(56,30,8),(64,30,8)])
        self.assertEqual(per[0,42][1], 40)
        self.assertFalse(any((g['ox'],g['oy']) in per for g in self.g[4:]))

    def test_ambiguous_data_is_not_repartitioned(self):
        self.assertEqual(tc._section_band(self.tbl, self.src, self.g[:-1]), {})
        self.g[-1]['ch'] = '9'
        self.assertEqual(tc._section_band(self.tbl, self.src, self.g), {})

    def test_regular_table_is_not_a_section(self):
        self.assertIsNone(tc._section_band(self.tbl, self.src[1:], self.g))
        self.src[0]['x0'] -= 20
        self.assertIsNone(tc._section_band(self.tbl, self.src, self.g))

    def test_no_split_inside_mixed_header(self):
        def check(text):
            gs = [dict(ch=c, x0=i, x1=i+1, oy=8, size=8) for i,c in enumerate(text)]
            return tc._split_merged_header_by_slots(gs, [0,1,2,3], [0,30,48,66,82])
        self.assertIsNone(check('𝐸fin時間（毫秒）翻轉（SG）'))
        self.assertIsNone(check('時間（毫秒）翻轉和交叉SG'))
        self.assertEqual([''.join(g['ch'] for g in part) for part in check('時間（毫秒）翻轉交叉SG')],
                         ['時間（毫秒）','翻轉','交叉','SG'])

    def test_exact_anchors_outweigh_spaces_inside_a_formula(self):
        src = ['Cost E', 'Duration (s)', 'Count', 'Loss.', 'ID']
        gs = [{'ch': c} for c in 'CostE耗時（秒）CountLoss.ID']
        parts = tc._match_header_anchors(gs, src)
        self.assertEqual([''.join(g['ch'] for g in p) for p in parts],
                         ['CostE', '耗時（秒）', 'Count', 'Loss.', 'ID'])
        self.assertIsNone(tc._match_header_anchors(gs[:-1], src))
        self.assertIsNone(tc._match_header_anchors(gs, ['Cost', *src[1:]]))

    def test_long_label_preserves_word_break_before_scores(self):
        label = [dict(ch='項', ox=x, oy=40, x0=x, x1=x+8, size=8) for x in range(0, 56, 8)]
        per = tc._section_band(self.tbl, self.src, self.g[:3] + label + self.g[4:])
        x, _, size = per[48, 40]
        self.assertLessEqual(x + size, 52.001)
