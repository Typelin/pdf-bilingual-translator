"""Regression tests for PDF graphics-state operators in GLYPH matching."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import legal_layout
import pdf_style


class GlyphStateRegexTests(unittest.TestCase):
    def test_trace_match_accepts_float_rounding_only_with_unique_close_glyph(self):
        index = {(77.3, 308.0): [(77.278388977, 307.950012207, (0x7d20, False, False))]}
        self.assertEqual(pdf_style._trace_match(index, 77.27839, 307.95)[0], 0x7d20)
        self.assertIsNone(pdf_style._trace_match(index, 77.28, 307.95))
        index[77.3, 307.9] = [(77.2788, 307.9499, (0x7d21, False, False))]
        self.assertIsNone(pdf_style._trace_match(index, 77.27839, 307.95))
        self.assertEqual(pdf_style._trace_match({(395.5, 494.0): [(395.450012, 493.96949, 42)]},
                                                395.45, 493.96949), 42)

    def test_bold_lead_stops_before_the_following_prose(self):
        src = [dict(text='Sampling', flags=16), dict(text='distribution.', flags=16),
               dict(text='The rest', flags=0)]
        stop = pdf_style._lead_stop(src)
        self.assertEqual(stop, '。')
        chars = [dict(c=c, origin=(10*i, 20)) for i, c in enumerate('分布取樣。正文')]
        rect = pdf_style._lead_rect(chars, stop)
        self.assertIn((40, 20), rect)
        self.assertNotIn((50, 20), rect)
        self.assertIsNone(pdf_style._lead_rect(chars, '：'))
        self.assertIsNone(pdf_style._lead_stop([src[0], src[-1]]))

    def test_black_heading_requires_same_number_term_and_source_colour(self):
        src = [dict(text='2.4.5 Arithmetic with NTT', color=0)]
        token = dict(text='NTT', color=255,
                     chars=[dict(c=c, origin=(i, 10)) for i, c in enumerate('NTT')])
        target = [dict(text='2.4.5 運算', color=0), token]
        self.assertEqual(list(pdf_style._black_heading_tokens(src, target)), [(0, 10), (1, 10), (2, 10)])
        for text, color in [('2.4.5 Arithmetic with NTT', 255), ('2.4.50 NTT', 0), ('2.4.5 FFT', 0)]:
            self.assertFalse(list(pdf_style._black_heading_tokens([dict(text=text, color=color)], target)))

    def test_pdf_style_matches_real_world_graphics_states(self):
        samples = [
            b"q /RelativeColorimetric ri 1 i 0 0 0 rg 0 0 0 RG BT/SourceHanSerifTW-Regular.ttf 14 Tf 212.971 739.864 TD (.J)Tj ET Q",
            b"q/G3 gs/G4 gs 4 M/G3 gs 1 1 1 rg 1 1 1 RG BT/SourceHanSansTW-Regular.ttf 10 Tf 10 20 TD <1234>Tj ET Q",
            b"q 1 .48 0 .16 K 4 M/GS0 gs 1 .48 0 .16 k 2 w BT/SourceHanSerifTW-Bold.ttf 11 Tf 5 6 TD <abcd>Tj ET Q",
            b"q /CS0 CS/GS0 gs[]0 d /CS0 cs 0 0 0 scn 0 .404 .667 SCN 1 J 1 j/GS1 gs BT/LXGWWenKaiTC-Regular.1.520.ttf 9 Tf 1 2 TD (aB)Tj ET Q",
            b"q [2 3] 0 d /d65gray cs 0 scn 4 M BT/SourceHanSerifTW-Regular.ttf 8 Tf 3 4 TD <0041>Tj ET Q",
        ]
        for raw in samples:
            with self.subTest(raw=raw[:60]):
                m = pdf_style.GLYPH.fullmatch(raw)
                self.assertIsNotNone(m)
                lm = legal_layout._GLYPH.fullmatch(raw)
                self.assertIsNotNone(lm)

    def test_rejects_transforms_clips_and_paths(self):
        bad_samples = [
            b"q 1 0 0 1 10 20 cm BT/SourceHanSerifTW-Regular.ttf 10 Tf 1 2 TD <1234>Tj ET Q",
            b"q 0 0 10 10 re W* n BT/SourceHanSerifTW-Regular.ttf 10 Tf 1 2 TD <1234>Tj ET Q",
            b"q 0 0 m 10 10 l S BT/SourceHanSerifTW-Regular.ttf 10 Tf 1 2 TD <1234>Tj ET Q",
        ]
        for raw in bad_samples:
            with self.subTest(raw=raw):
                self.assertIsNone(pdf_style.GLYPH.fullmatch(raw))
                self.assertIsNone(legal_layout._GLYPH.fullmatch(raw))


if __name__ == "__main__":
    unittest.main()
