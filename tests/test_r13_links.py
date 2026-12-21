"""Offline navigation checks using only in-memory PDF documents."""
import sys
import unittest
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import pdf_style


class InternalLabels(unittest.TestCase):
    def setUp(self):
        self.src = fitz.open()
        self.dst = fitz.open()
        for doc in (self.src, self.dst):
            self.addCleanup(doc.close)
            for _ in range(3):
                doc.new_page(width=400, height=440)
        self.a, self.b = self.src[0], self.dst[0]

    def anchor(self, label, y=50, target=1):
        self.a.insert_text((35, y), label)
        return {'from': self.a.search_for(label)[-1], 'kind': fitz.LINK_GOTO,
                'page': target, 'to': fitz.Point(30, 52)}

    def test_multiline_monolingual_and_side_by_side(self):
        self.a.insert_link(self.anchor('Section Z.4'))
        self.a = self.src.reload_page(self.a)
        self.b.insert_text((290, 100), 'Section')
        self.b.insert_text((50, 116), 'Z.4 other words')
        mapped = pdf_style.restore_navigation(self.src, self.dst)
        with fitz.open(stream=self.dst.tobytes(), filetype='pdf') as mono, fitz.open() as dual:
            for _ in range(3):
                dual.new_page(width=800, height=440)
            pdf_style.restore_navigation(self.src, dual, columns=2, translated_boxes=mapped)
            with fitz.open(stream=dual.tobytes(), filetype='pdf') as side:
                for doc, dx in ((mono, 0), (side, 400)):
                    links = doc[0].get_links()
                    self.assertEqual(len(links), 3 if dx else 2)
                    if dx:
                        self.assertEqual(links[0]['from'], self.a.get_links()[0]['from'])
                    for label in ('Section', 'Z.4'):
                        rect = mono[0].search_for(label)[0]
                        center = (rect.tl + rect.br) / 2 + (dx, 0)
                        hit = [l for l in links if center in l['from']]
                        self.assertEqual(len(hit), 1)
                        self.assertEqual(hit[0]['page'], 1)
                        self.assertEqual(hit[0]['to'], fitz.Point(dx + 30, 52))
                    self.assertFalse(any((dx + 180, 105) in l['from'] for l in links))

    def test_ordinal_not_link_array_order_or_nearest(self):
        first = self.anchor('Table 4', 100)
        second = self.anchor('Table 4', 180)
        self.b.insert_text((110, 90), 'Table 4')
        self.b.insert_text((60, 310), 'Table 4')
        boxes = pdf_style._translated_boxes(self.a, self.b, [second, first])
        self.assertEqual(boxes, self.b.search_for('Table 4')[::-1])

    def test_conflicting_destinations_are_not_swapped(self):
        links = [self.anchor('Diagram D.5', 65), self.anchor('Diagram D.5', 170, 2)]
        self.b.insert_text((230, 290), 'Diagram D.5')
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, links),
                         [link['from'] for link in links])

    def test_reject_substrings_and_unrelated_line_or_column(self):
        anchors = [self.anchor(t, 40 + i * 30) for i, t in enumerate(
            ('Z.5', '2023x', 'Case 7', 'Title X1', 'Group M5', 'K.9'))]
        self.b.insert_text((90, 55), 'ZZ.5 Z.50 Z.5.2 Q.Z.5 2023xy Case 70 Case 7-2')
        self.b.insert_text((90, 120), 'Title')
        self.b.insert_text((90, 260), 'X1')
        self.b.insert_text((50, 320), 'Group')
        self.b.insert_text((290, 320), 'M5')
        self.b.insert_text((40, 345), 'K.9 and K.9')
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, anchors),
                         [link['from'] for link in anchors])

    def test_repeated_source_single_survivor_never_reused(self):
        links = [self.anchor('Panel P3', 40), self.anchor('Panel P3', 190)]
        self.b.insert_text((125, 201), 'Panel P3')
        boxes = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertEqual(boxes, [links[0]['from'], self.b.search_for('Panel P3')[0]])

    def test_repeated_localized_sibling_requires_unique_ink_and_serial(self):
        blue = (0, 0.6, 0.8)
        links = []
        for y in (40, 180):
            self.a.insert_text((50, y), 'Panel 47', color=blue)
            links.append({'from': self.a.search_for('Panel 47')[-1], 'kind': fitz.LINK_GOTO,
                          'page': 1, 'to': fitz.Point(40, 20)})
        self.b.insert_text((90, 66), '圖示 47', fontname='china-t')
        self.b.insert_text((90, 86), '圖示 470', fontname='china-t', color=blue)
        self.b.insert_text((90, 116), '圖示 47', fontname='china-t', color=blue)
        self.b.insert_text((90, 222), 'Panel 47', color=blue)
        boxes = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertIn((95, 112), boxes[0])
        self.assertIn((95, 219), boxes[1])
        self.b.insert_text((90, 144), '圖示 47', fontname='china-t', color=blue)
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, links)[0], links[0]['from'])

    def test_numeric_reference_does_not_cover_compound_suffix(self):
        links = [self.anchor('7', 40), self.anchor('K.7', 120, 2)]
        self.b.insert_text((35, 40), 'K.7')
        self.b.insert_text((35, 90), '7')
        plain, mixed = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertIn((37, 86), plain)
        self.assertIn((47, 36), mixed)
        self.assertFalse(plain.intersects(mixed))

    def test_bare_domain_preserves_uri_but_never_real_launch(self):
        for kind, name, y in ((fitz.LINK_URI, 'www.example.org', 70),
                              (fitz.LINK_LAUNCH, 'www.example.com', 110)):
            self.a.insert_text((50, y), name)
            self.b.insert_text((150, y), name)
            self.a.insert_link({'kind': kind, 'uri': name, 'file': name,
                                'from': self.a.search_for(name)[0]})
        self.a = self.src.reload_page(self.a)
        pdf_style.restore_navigation(self.src, self.dst)
        self.b = self.dst.reload_page(self.b)
        pdf_style.restore_navigation(self.src, self.dst)
        with fitz.open(stream=self.dst.tobytes(), filetype='pdf') as doc:
            links = doc[0].get_links()
            self.assertEqual(len(links), 1)
            self.assertEqual(doc.xref_get_key(links[0]['xref'], 'A/S'), ('name', '/URI'))
            self.assertEqual(doc.xref_get_key(links[0]['xref'], 'A/URI')[1], 'www.example.org')
            self.assertIn((155, 67), links[0]['from'])

    def test_numeric_cite_does_not_steal_bracketed_year(self):
        self.a.insert_text((30, 50), '[Lee 2010]')
        self.a.insert_text((30, 150), 'Lynn [2010]')
        self.b.insert_text((130, 50), 'Lynn [2010]')
        self.b.insert_text((130, 150), '[Lee 2010]')
        links = [{'from': box, 'kind': fitz.LINK_NAMED, 'nameddest': 'cite.' + name}
                 for box, name in zip(self.a.search_for('2010'), ['lee2010', 'lynn2010'])]
        mapped = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertIsNotNone(mapped[1])
        self.assertLess(mapped[1].y0, 60)
        self.assertGreater(mapped[0].y0, 120)

    def test_nonbreaking_hyphen_and_no_caption_match(self):
        links = [self.anchor('IV-A7', 42), self.anchor('G.8', 140)]
        self.a.insert_text((35, 160), 'G.8,')
        links[1]['from'] = self.a.search_for('G.8')[-1]
        self.b.insert_text((100, 90), 'IV-A7')
        self.assertEqual('IV‑A7'.translate(pdf_style._HYPHENS), 'IV-A7')
        self.b.insert_text((150, 150), 'see G.8, text')
        self.b.insert_text((150, 205), 'G.8. Caption')
        first, second = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertGreater(first.x0, 95)
        self.assertIn((174, 146), second)

    def test_translated_coloured_label_accepts_only_proven_position(self):
        blue = (0.1, 0.2, 0.8)
        self.a.insert_text((60, 80), 'Plate 21', color=blue)
        link = {'from': self.a.search_for('Plate 21')[0], 'kind': fitz.LINK_GOTO, 'page': 1}
        self.b.insert_text((130, 121), '版面 21', fontname='china-t')
        self.b.insert_text((130, 141), '版面 21', fontname='china-t', color=blue)
        self.b.insert_text((130, 181), '版面 210', fontname='china-t', color=blue)
        self.assertIn((133, 136), pdf_style._translated_boxes(self.a, self.b, [link])[0])
        self.b.insert_text((130, 201), '頁面 21', fontname='china-t', color=blue)
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, [link])[0], link['from'])

    def test_coloured_subserial_not_confused_with_gloss(self):
        blue = (0, 0.6, 0.8)
        self.a.insert_text((55, 80), 'Plate 12 (D)', color=blue)
        link = {'from': self.a.search_for('Plate 12 (D)')[0], 'kind': fitz.LINK_GOTO, 'page': 1}
        self.b.insert_text((130, 70), '版面 12', fontname='china-t', color=blue)
        self.b.insert_text((130, 120), '版面 12(D)', fontname='china-t', color=blue)
        self.assertIn((134, 116), pdf_style._translated_boxes(self.a, self.b, [link])[0])

    def test_caption_serial_requires_same_row_and_independent_caption(self):
        self.a.insert_text((40, 80), 'see Pl. 9. Next')
        self.a.insert_text((40, 190), 'Pl. 9. Caption')
        link = {'from': self.a.search_for('Pl. 9')[0], 'kind': fitz.LINK_GOTO, 'page': 1}
        self.b.insert_text((130, 83), '參見版 9內文', fontname='china-t')
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, [link])[0], link['from'])
        self.b.insert_text((125, 203), '版 9. 說明', fontname='china-t')
        self.assertIn((156, 79), pdf_style._translated_boxes(self.a, self.b, [link])[0])

    def test_missing_x_does_not_destroy_y_or_dual_offset(self):
        self.src.xref_set_key(self.src.pdf_catalog(), 'Names',
                              f'<</Dests << /Names [(section) [{self.src[1].xref} 0 R /XYZ null 320 0]] >> >>')
        self.a.insert_text((35, 60), 'Z.8')
        self.a.insert_link(self.anchor('C.4', 110))
        self.a = self.src.reload_page(self.a)
        self.src.xref_set_key(self.a.get_links()[0]['xref'], 'A/D', '(section)')
        with fitz.open(stream=self.src.tobytes(), filetype='pdf') as source:
            link = source[0].get_links()[0]
            self.assertEqual(link['kind'], fitz.LINK_NAMED)
            for col in (0, 1):
                target = pdf_style._destination(source, link, col)
                self.assertEqual(target['to'], fitz.Point(col*400, 120))
            pdf_style.restore_navigation(source, self.dst)
            with fitz.open(stream=self.dst.tobytes(), filetype='pdf') as result:
                self.assertEqual(result[0].get_links()[0]['to'], fitz.Point(0, 120))

    def test_author_pair_requires_same_linked_year(self):
        self.a.insert_text((40, 80), '[Green and Blue 2014]')
        links = [{'kind': fitz.LINK_NAMED, 'nameddest': 'cite.green2014abstract',
                  'from': self.a.search_for(label)[0]} for label in ('Green and Blue', '2014')]
        self.b.insert_text((100, 140), '[Green 與 Blue 2014]', fontname='china-t')
        self.assertIn((116, 136), pdf_style._translated_boxes(self.a, self.b, links)[0])
        links[1]['nameddest'] = 'cite.other2014'
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, links)[0], links[0]['from'])

    def test_spans_spaces_and_hyphens(self):
        link = self.anchor('See-also (R4)')
        self.b.insert_text((212, 234), 'See-also   (R4)')
        box, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIn((214, 232), box)
        self.assertNotIn((38, 45), box)

    def test_wrapped_url_uses_every_visible_glyph(self):
        url = 'https://example.org/reference/hand-book'
        self.a.insert_text((48, 80), 'example.org/reference/hand-book')
        self.b.insert_text((185, 105), 'example.org/')
        self.b.insert_text((40, 120), 'reference/hand-book')
        link = {'kind': fitz.LINK_URI, 'uri': url, 'from': self.a.search_for('example.org/reference/hand-book')[0]}
        box, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIsInstance(box, tuple)
        self.assertEqual(len(box), 2)
        self.assertIn((190, 100), box[0])
        self.assertIn((45, 115), box[1])
        self.assertFalse(any((140, 105) in z for z in box))

    def test_coloured_wrapped_label_collapses_to_one_line(self):
        ink = (0, 0.4, 0.7)
        self.a.insert_text((185, 80), 'Terms and', color=ink)
        self.a.insert_text((40, 95), 'Conditions', color=ink)
        links = [{'kind': fitz.LINK_NAMED, 'nameddest': 'section',
                  'from': self.a.search_for(label)[0]} for label in ('Terms and', 'Conditions')]
        self.b.insert_text((123, 96), '使用條款', fontname='china-t', color=ink)
        first, second = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertIn((128, 92), first)
        self.assertIn((160, 92), second)
        self.assertFalse(first.intersects(second))

    def test_ambiguity_and_wrong_colour_do_not_steal_labels(self):
        ink = (0, 0.4, 0.7)
        self.a.insert_text((80, 80), 'Conditions', color=ink)
        link = {'kind': fitz.LINK_NAMED, 'nameddest': 'section', 'from': self.a.search_for('Conditions')[0]}
        for x in (50, 155):
            self.b.insert_text((x, 82), '內容', fontname='china-t', color=ink)
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, [link]), [link['from']])

    def test_repeated_index_numbers_follow_original_reading_order(self):
        ink = (0, 0.4, 0.7)
        links = []
        for j, label in enumerate(('7', '7', '9')):
            self.a.insert_text((100, 80 + j*15), label, color=ink)
            links.append({'kind': fitz.LINK_NAMED, 'nameddest': f'index-{j}',
                          'from': self.a.search_for(label)[-1]})
            self.b.insert_text((100, 59 + j*15), label, color=ink)
        out = pdf_style._translated_boxes(self.a, self.b, links[::-1])
        self.assertIn((103, 55), out[2])
        self.assertIn((103, 70), out[1])

    def test_roman_identifier_beats_closer_wrong_chapter(self):
        ink = (0, .4, .7)
        self.a.insert_text((55, 100), 'Chapter IX', color=ink)
        link = {'kind': fitz.LINK_NAMED, 'nameddest': 'chapter', 'from': self.a.search_for('Chapter IX')[0]}
        self.b.insert_text((55, 100), '第XIX章', fontname='china-t', color=ink)
        self.b.insert_text((285, 115), '第IX章', fontname='china-t', color=ink)
        box, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIn((290, 110), box)
        self.assertNotIn((59, 96), box)

    def test_linked_initialism_beats_same_ink_heading(self):
        ink = (0, .4, .7)
        self.a.insert_text((80, 84), 'Blue-Bird Association', color=ink)
        link = {'kind': fitz.LINK_URI, 'uri': 'https://example.net/resource',
                'from': self.a.search_for('Blue-Bird Association')[0]}
        self.b.insert_text((80, 63), '資料區', fontname='china-t', color=ink)
        self.b.insert_text((78, 84), 'BBA', color=ink)
        box, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIn((82, 80), box)
        self.assertNotIn((82, 60), box)
        self.assertLess(box.width, 38)

    def test_reordered_emphasis_uses_styled_phrase_not_neighbour_roman(self):
        ink = (0, .4, .7)
        self.a.insert_text((82, 100), 'Eligibility', color=ink)
        self.a.insert_text((142, 100), 'in Volume XX')
        link = {'kind': fitz.LINK_NAMED, 'nameddest': 'other', 'from': self.a.search_for('Eligibility')[0]}
        self.b.insert_text((82, 100), '第XX冊', fontname='china-t', color=ink)
        self.b.insert_text((126, 100), '-', fontname='helv')
        self.b.insert_text((134, 100), '資格', fontname='china-t')
        box, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIn((139, 96), box)
        self.assertNotIn((85, 96), box)

    def test_split_prefix_and_roman_direct_reference_exclude_caption(self):
        ink = (0, .4, .7)
        self.a.insert_text((60, 100), 'Appendix IV', color=ink)
        link = {'kind': fitz.LINK_GOTO, 'page': 1, 'from': self.a.search_for('Appendix IV')[0]}
        self.b.insert_text((275, 87), '附', fontname='china-t', color=ink)
        self.b.insert_text((48, 102), '錄IV', fontname='china-t', color=ink)
        self.b.insert_text((70, 126), 'IV', color=ink)
        boxes, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIsInstance(boxes, tuple)
        self.assertIn((280, 83), boxes[0])
        self.assertIn((50, 98), boxes[1])
        self.assertFalse(any((73, 122) in r for r in boxes))

    def test_hyphenated_prefix_leaves_adjacent_ordinal_free(self):
        ink = (0, .4, .7)
        self.a.insert_text((210, 100), 'Avail-', color=ink)
        self.a.insert_text((50, 115), 'ability (A2)', color=ink)
        links = [{'kind': fitz.LINK_GOTO, 'page': 1, 'to': fitz.Point(55, 72),
                  'from': self.a.search_for(label)[0]} for label in ('Avail-', 'ability (A2)')]
        self.b.insert_text((78, 103), '可用性(A2)', fontname='china-t', color=ink)
        self.b.insert_text((212, 103), '段落', fontname='china-t', color=ink)
        a, b = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertIn((82, 99), a)
        self.assertNotIn((215, 99), a)
        self.assertIn((105, 99), b)
        self.assertFalse(a.intersects(b))
        links[0]['to'] = fitz.Point(55, 90)
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, links)[0], links[0]['from'])

    def test_paired_citations_reordered_with_equal_year_and_infix(self):
        self.a.insert_text((30, 50), '[Parker et al. 2022; Perry et al. 2022]')
        self.b.insert_text((35, 105), '[Perry等人2022; Parker etal. 2022]', fontname='china-t', fontsize=9)
        links = []
        for i, name in enumerate(('Parker', 'Perry')):
            for rect in (self.a.search_for(name + ' et al.')[0], self.a.search_for('2022')[i]):
                links.append(dict(kind=fitz.LINK_NAMED, nameddest='cite.' + name, **{'from': rect}))
        boxes = pdf_style._translated_boxes(self.a, self.b, links)
        for box, rect in zip(boxes, [self.b.search_for('Parker')[0], self.b.search_for('2022')[1],
                                    self.b.search_for('Perry')[0], self.b.search_for('2022')[0]]):
            self.assertIn((rect.tl+rect.br)/2, box)

    def test_new_year_with_same_name_is_not_a_match(self):
        self.a.insert_text((30, 50), '[Nunez et al. 2022]')
        self.b.insert_text((130, 80), '[Nunez et al. 2023; Hunt et al. 2022]')
        links = [dict(kind=fitz.LINK_NAMED, nameddest='cite.x', **{'from': self.a.search_for(s)[0]})
                 for s in ('Nunez et al.', '2022')]
        self.assertEqual(pdf_style._translated_boxes(self.a, self.b, links), [l['from'] for l in links])

    def test_bare_ordinal_rejects_longer_identifier(self):
        self.a.insert_text((80, 55), 'Section III-C')
        self.b.insert_text((35, 51), '第III-C2節', fontname='china-t')
        self.b.insert_text((180, 70), '第III-C節', fontname='china-t')
        l = {'kind': fitz.LINK_NAMED, 'nameddest': 'subsection.3.3', 'from': self.a.search_for('III-C')[0]}
        box, = pdf_style._translated_boxes(self.a, self.b, [l])
        self.assertIn((198, 67), box)
        self.assertNotIn((53, 47), box)

    def test_trim_sentence_stop_and_do_not_steal_url_prefix(self):
        links = []
        for i, tail in enumerate(('/v.', '')):
            s = 'www.example.net/topic' + tail
            self.a.insert_text((40, 40 + 13*i), s, color=(0,0,1))
            links.append({'kind': fitz.LINK_URI, 'uri': 'https://' + s.rstrip('.'),
                          'from': self.a.search_for(s)[-1]})
        self.b.insert_text((40, 43), 'www.example.net/topic/v', color=(0,0,1))
        self.b.insert_text((200, 90), 'www.example.net/topic', color=(0,0,1))
        first, second = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertIn((205, 86), second)
        self.assertFalse(first.intersects(second))

    def test_superscript_without_full_center_is_not_body_digit(self):
        self.a.insert_text((36, 60), '3', fontsize=6)
        tiny = self.a.search_for('3')[0]
        tiny.y0 = tiny.y1 - 2.6
        self.b.insert_text((36, 60), '3')
        self.b.insert_text((109, 64), '3', fontsize=6)
        l = {'kind': fitz.LINK_GOTO, 'from': tiny, 'page': 0, 'to': fitz.Point(40,380)}
        mapped, = pdf_style._translated_boxes(self.a, self.b, [l])
        self.assertIn((110, 62), mapped)
        self.assertNotIn((37, 57), mapped)

    def test_repeated_author_distinct_targets_never_rebind(self):
        self.a.insert_text((25, 48), '[Farmer et al. 2023; Farmer et al. 2023]')
        self.b.insert_text((65, 80), '[Farmer et al. 2023; Farmer et al. 2023]')
        links = [{'kind': fitz.LINK_NAMED, 'nameddest': 'cite.ref' + str(n),
                  'from': self.a.search_for(token)[n]}
                 for n in range(2) for token in ('Farmer et al.', '2023')]
        result = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertEqual(result, [r['from'] for r in links])

    def test_missing_vector_badge_does_not_shift_remaining_authors(self):
        def draw(page, surname, x, y):
            text = surname + ' 3'
            page.insert_text((x-fitz.get_text_length(text, fontsize=7)-2, y), text, fontsize=7)
            page.draw_circle((x+4, y-3), 4, color=None, fill=(0, .8, .2))
            page.draw_circle((x+4, y-3), 1, color=None, fill=(1, 1, 1))
            return fitz.Rect(x-1, y-9, x+9, y+3)

        links = [{'kind': fitz.LINK_URI, 'uri': 'https://example.org/' + surname,
                  'from': draw(self.a, surname, x, 60)}
                 for surname, x in [('Moore', 100), ('Thomas', 170)]]
        draw(self.b, 'Thomas', 124, 80)
        first, second = pdf_style._translated_boxes(self.a, self.b, links)
        self.assertEqual(first, links[0]['from'])
        self.assertIn((128, 77), second)

    def test_rotated_margin_label_does_not_overlap_main_text(self):
        text = 'ABC:2345.2345a 2026'
        for page in (self.a, self.b):
            page.insert_text((30, 300), text, fontsize=14, rotate=90)
        self.b.insert_text((31, 280), 'body')
        link = {'kind': fitz.LINK_URI, 'uri': 'https://example.org/2345.2345a',
                'from': self.a.search_for(text)[0]}
        r = link['from']
        center = (r.tl + r.br) / 2
        r.x0 -= 6
        r.x1 = center.x - 1
        mapped, = pdf_style._translated_boxes(self.a, self.b, [link])
        self.assertIn(center, mapped)
        self.assertLess(mapped.x1, 31)

    def test_preserve_unselected_pages(self):
        link = self.anchor('Panel 8')
        self.a.insert_link(link)
        self.a = self.src.reload_page(self.a)
        self.b.insert_text((120, 280), 'Panel 8')
        self.assertEqual(pdf_style.restore_navigation(self.src, self.dst, selected={1}), {})
        with fitz.open(stream=self.dst.tobytes(), filetype='pdf') as doc:
            self.assertEqual(doc[0].get_links()[0]['from'], self.a.get_links()[0]['from'])


if __name__ == '__main__':
    unittest.main()
