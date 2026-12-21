"""Distinguish inline subscripts from symbols floating over a later row."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import text_order as order


def item(ch, x, y, size, right):
    glyph = order.Glyph(ch.encode(), 0, x, y, size, ord(ch), x, right)
    return order.Item(glyph, (), (1, 0, 0, 1), False)


class AlgorithmOrderTests(unittest.TestCase):
    def test_lowered_letter_stays_with_its_variable_before_matrix(self):
        # Source trace from ax02, Appendix A. Brackets start above the rest
        # of a matrix, sometimes even inside the variable's own baseline run.
        for name, x, right, script, bracket, across in [
            ('c', 94.798, 98.779, 98.788, 94.798, False),
            ('s', 145.634, 149.920, 149.927, 148.399, True),
        ]:
            with self.subTest(name=name):
                row = [item(name, x, 548.059, 8.966, right),
                       item('a', script, 549.055, 5.978, script + 4.029),
                       item('←', script + 7, 548.059, 8.966, script + 16)]
                below = item('\ufffd', bracket, 552.921, 8.966, bracket + 6.779)
                runs = [order.Run(548.059, 8.966, row)]
                if across:
                    runs.append(order.Run(552.921, 8.966, [below]))
                else:
                    row.append(below)
                self.assertEqual(order._attach_air_symbols(runs), 0)
                self.assertEqual(''.join(chr(i.glyph.char) for r in runs for i in r.items),
                                 name + 'a←\ufffd')

    def test_true_air_symbols_still_follow_their_bases(self):
        for symbol, x, y in [('$', 15, 101), ('k', 18, 101), ('i', 15, 104)]:
            with self.subTest(symbol=symbol):
                original = item('x', 10, 100, 10, 15)
                raised = item(symbol, x, y, 6, x + 3)
                arrow = item('→', 13, 106, 10, 24)
                runs = [order.Run(100, 10, [original, raised]), order.Run(106, 10, [arrow])]
                self.assertEqual(order._attach_air_symbols(runs), 1)
                self.assertEqual(runs[0].items, [original])
                self.assertEqual(runs[1].items, [arrow, raised])
