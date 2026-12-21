"""Synthetic, offline tests for recovering source author badges."""
from pathlib import Path
import sys
import unittest

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import author_icons


class BadgeTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = fitz.open(), fitz.open()
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.source = self.a.new_page()
        self.dest = self.b.new_page()
        self.links = []

    def badge(self, page, x, y, inner=True):
        page.draw_circle((x+4, y-4), 4, color=None, fill=(.4, .7, .15))
        if inner:
            page.draw_circle((x+4, y-4), 2, color=None, fill=(1, 1, 1))
        return fitz.Rect(x-1, y-10, x+9, y+2)

    def name(self, page, text, x, y):
        page.insert_text((x, y), text, fontsize=10)
        return x + fitz.get_text_length(text, fontsize=10)

    def original(self, text='L. Grey 2', *, y=80, inner=True, host='orcid.org'):
        end = self.name(self.source, text, 55, y)
        box = self.badge(self.source, end + 1, y, inner)
        self.links.append({'kind': fitz.LINK_URI, 'from': box,
                           'uri': f'https://{host}/0000-0001-1234-{len(self.links):04d}'})

    def repair(self, count):
        rects = [l['from'] for l in self.links]
        text = self.dest.get_text()
        n = author_icons.restore(self.source, self.dest, self.links, rects)
        self.assertEqual(n, count)
        self.assertEqual(self.dest.get_text(), text)
        return rects

    def test_recover_two_names_in_reverse_order_and_repeat(self):
        self.original('S. Forest 2*')
        self.original('M. Sky 8, 4', y=104)
        end = self.name(self.dest, 'M. Sky 8, 4', 72, 65)
        name = self.name(self.dest, 'S. Forest 2*', 90, 122)
        self.name(self.dest, ', Next', name+1, 122)
        front, back = self.repair(2)
        self.assertLess(front.x1, 90)
        self.assertGreater(back.x0, end)
        self.assertEqual(len(self.dest.get_drawings()), 4)
        self.assertEqual([front, back], self.repair(0))
        self.assertEqual(len(self.dest.get_drawings()), 4)

    def test_existing_symbol_relabelled_without_duplicate(self):
        self.original()
        end = self.name(self.dest, 'L. Grey 2', 150, 105)
        self.badge(self.dest, end+1, 105)
        box, = self.repair(0)
        self.assertIn((end+5, 101), box)
        self.assertEqual(len(self.dest.get_drawings()), 2)

    def test_no_room_on_either_side(self):
        self.original()
        end = self.name(self.dest, 'prefix L. Grey 2', 60, 110)
        self.name(self.dest, ', next', end+.5, 110)
        self.assertEqual(self.repair(0)[0], self.links[0]['from'])

    def test_repeated_surname_with_same_mark_is_ambiguous(self):
        self.original()
        self.name(self.dest, 'L. Grey 2', 60, 70)
        self.name(self.dest, 'L. Grey 2', 60, 95)
        self.repair(0)

    def test_different_affiliation_is_not_a_match(self):
        self.original()
        self.name(self.dest, 'L. Grey 20', 86, 123)
        self.repair(0)

    def test_different_first_name_is_not_a_match(self):
        self.original('Alice Grey 2')
        self.name(self.dest, 'Evan Grey 2', 86, 123)
        self.repair(0)

    def test_displaced_survivor_must_not_be_duplicated(self):
        self.original()
        self.name(self.dest, 'L. Grey 2', 86, 123)
        self.badge(self.dest, 148, 123)
        self.repair(0)

    def test_rotated_text_blocks_placement(self):
        self.original()
        end = self.name(self.dest, 'L. Grey 2', 86, 123)
        self.dest.insert_text((end+6, 124), 'v', fontsize=10, rotate=90)
        self.dest.insert_text((82, 124), 'v', fontsize=10, rotate=90)
        self.repair(0)

    def test_nfkc_expansion_blocks_placement(self):
        self.original()
        end = self.name(self.dest, 'L. Grey 2', 86, 123)
        for x in (end+1, 76):
            self.dest.insert_text((x, 131), '¼', fontsize=10)
        self.assertIn('¼', self.dest.get_text())
        self.repair(0)

    def test_other_uri_or_incomplete_source_drawing(self):
        self.original(inner=False)
        self.original('Z. Quinn 1', y=93, host='not-orcid.org')
        self.name(self.dest, 'L. Grey 2', 80, 95)
        self.name(self.dest, 'Z. Quinn 1', 80, 109)
        self.repair(0)

    def test_do_not_cover_other_art_or_link(self):
        self.original()
        end = self.name(self.dest, 'L. Grey 2', 80, 110)
        self.dest.draw_rect((end, 98, end+20, 111), fill=(.3, .2, .1))
        self.links.append({'kind': fitz.LINK_URI, 'uri': 'https://example.com',
                           'from': fitz.Rect(68, 96, 79, 112)})
        self.repair(0)


if __name__ == '__main__':
    unittest.main()
