"""Position merged captions from source table geometry, not page margins."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import pdf_style


def line(text, x, y, width):
    return dict(bbox=(x, y, x + width, y + 10),
                spans=[dict(text=text, size=10, origin=(x, y + 8))])


class TableCaptionTests(unittest.TestCase):
    def setUp(self):
        self.page = SimpleNamespace(rect=fitz.Rect(0, 0, 800, 600))
        self.table = fitz.Rect(50, 100, 350, 300)
        self.source = [line('TABLE XII', 175, 60, 50), line('Results by group', 120, 72, 160),
                       line('and age', 160, 84, 80)]
        self.caption = line('表 XII 各組結果', 60, 59, 100)
        self.header = line('欄名', 80, 99, 40)

    def shifts(self, targets, tables=None):
        with patch('table_cells.infer_tables', return_value=[self.table] if tables is None else tables):
            return pdf_style._table_caption_shifts(self.page, self.page, self.source, targets)

    def test_uses_local_center_and_last_caption_line_not_prose_or_header(self):
        other = line('另一欄', 490, 60, 80)
        body = line('表 XII 顯示各組差異', 60, 320, 160)
        shifts = self.shifts([self.caption, other, self.header, body])
        self.assertEqual(len(shifts), 1)
        self.assertEqual(shifts[0][-2:], (90, -25))
        self.assertEqual(self.shifts([line('表 XII 各組結果', 150, 84, 100), self.header]), [])

    def test_rejects_mismatch_wrap_and_ambiguous_tables(self):
        self.assertFalse(self.shifts([line('表 XIII 其他結果', 60, 59, 100)]))
        self.assertFalse(self.shifts([self.caption, line('第二行', 60, 71, 80)]))
        self.assertFalse(self.shifts([self.caption], []))
        self.assertFalse(self.shifts([self.caption], [self.table, self.table]))
        self.source[1] = line('Left aligned', 50, 72, 100)
        self.assertFalse(self.shifts([self.caption]))

    def test_parallel_tables_with_arabic_and_roman_labels(self):
        self.source.extend([line('Table 12:', 585, 60, 50), line('Results', 535, 72, 150)])
        right = fitz.Rect(510, 90, 710, 240)
        shifts = self.shifts([self.caption, line('表 12：結果', 620, 59, 80)], [right, self.table])
        self.assertEqual([s[-2:] for s in shifts], [(90, -25), (-50, -13)])
