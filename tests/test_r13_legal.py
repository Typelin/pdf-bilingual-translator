"""Source-backed footer, URL, and linked index regression tests. No fixtures or network."""
import sys
import os
import tempfile
from unittest.mock import patch
import unittest
from dataclasses import replace
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import legal_layout as layout
import legal_pre_layout as pre


def run(text, x, y, start=0, size=10, font='Roman', color=(0., 0., 0.)):
    return [layout.Glyph(start+i, ch, x+i*size/2, y, size/2, size, font, color)
            for i, ch in enumerate(text)]


class FooterTests(unittest.TestCase):
    def setUp(self):
        source = 'Contact desk 111-222-3333'
        self.src = run(source, 30, 755) + run(source, 30, 755, len(source))
        self.tgt = run('聯絡人 111-222-3333', 30, 756) + run('聯絡人電話 111-222-3333', 30, 756.5, 50)

    def test_overprint_keeps_foreground(self):
        self.assertEqual(set(range(16)), layout._duplicates(self.src, self.tgt, 800))

    def test_one_source_copy_does_not_authorize_removal(self):
        self.assertFalse(layout._duplicates(self.src[:len(self.src)//2], self.tgt, 800))

    def test_different_digits_or_body_text_never_dropped(self):
        modified = self.tgt[:-1] + [replace(self.tgt[-1], ch='8')]
        self.assertFalse(layout._duplicates(self.src, modified, 800))
        self.assertFalse(layout._duplicates(self.src, self.tgt, 1000))


    def test_identical_overlay_needs_exact_stream_correspondence(self):
        block = b'q 0 g BT/F0 10 Tf 10 90 TD (A)Tj ET Q'
        data = block + b' ' + block
        glyphs = run('A', 10, 10) + run('A', 10, 10, 1)
        changed, count = layout._serialize(data, 100, glyphs, {}, {0})
        self.assertEqual((block, 1), (changed.strip(), count))
        self.assertEqual((block, 0), layout._serialize(block, 100, glyphs, {}, {0}))
        mismatch = glyphs[:1] + [replace(glyphs[-1], ch='B')]
        self.assertEqual((data, 0), layout._serialize(data, 100, mismatch, {}, {0}))


class URLTests(unittest.TestCase):
    def setUp(self):
        self.src = run('abc.io/', 130, 100) + run('first/part', 85, 111, 7)
        self.links = [{'uri': 'https://abc.io/first/part', 'from': pymupdf.Rect(*r)}
                      for r in [(130, 92, 165, 102), (85, 103, 135, 113)]]
        self.tgt = run('a', 85, 95, size=8) + run('b', 85, 104, 1, size=8)
        self.tgt += run('c.io/first/part。', 85, 113, 2, size=8)

    def test_moves_with_surrounding_punctuation(self):
        moves = layout._urls(self.src, self.tgt, self.links)
        self.assertEqual(len(self.tgt), len(moves))
        self.assertEqual(moves[0], (130, 100, 10))
        self.assertEqual(moves[7], (85, 111, 10))
        self.assertEqual(moves[len(self.tgt)-1], (135, 111, 8))

    def test_text_must_match_uri_and_be_unique(self):
        self.assertFalse(layout._urls(self.src, self.tgt[1:], self.links))
        self.assertFalse(layout._urls(self.src, self.tgt*2, self.links))
        self.assertFalse(layout._urls(self.src, self.tgt, self.links[:1]))
        self.assertFalse(layout._urls(self.src, self.src, self.links))

    def test_do_not_obscure_neighboring_prose(self):
        self.assertFalse(layout._urls(self.src, self.tgt + run('x', 135, 100, 200), self.links))


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.src, self.tgt, self.links = [], [], []
        for x in (30, 230):
            for j in range(6):
                y, ref = 60+j*12, str(j+1)
                self.src += run('Heading', x, y, len(self.src))
                self.src += run(ref, x+45, y, len(self.src), font='Link')
                self.links.append({'kind': pymupdf.LINK_GOTO, 'page': j,
                                   'from': pymupdf.Rect(x+45, y-8, x+50, y+2)})
                xx, yy = x+j%2*20, 60+j//2*12
                self.tgt += run('標題', xx, yy, len(self.tgt))
                self.tgt += run(ref, xx+10, yy, len(self.tgt), font='Link')

    def test_restore_indents_and_exact_labels(self):
        moves = layout._index_moves(self.src, self.tgt, self.links, 700)
        self.assertEqual(len(self.tgt), len(moves))
        self.assertEqual((75, 72, 10), moves[5])
        self.assertEqual((230, 120, 10), moves[33])

    def test_disagreeing_destination_rejects_page(self):
        self.links[-1]['page'] = 56
        self.assertFalse(layout._index_moves(self.src, self.tgt, self.links, 700))

    def test_missing_or_mutated_label_rejects_page(self):
        self.assertFalse(layout._index_moves(self.src, self.tgt[:-1], self.links, 700))
        self.tgt[-1] = replace(self.tgt[-1], ch='0')
        self.assertFalse(layout._index_moves(self.src, self.tgt, self.links, 700))

    def test_ambiguous_mapping_and_unsupported_stream_untouched(self):
        data = b'q 0 g BT/F0 10 Tf 10 90 TD (X)Tj ET Q'
        moves = {0: (20, 10, 10)}
        self.assertEqual((data, 0), layout._serialize(data, 100, run('X', 10, 10)*2, moves, set()))
        self.assertEqual((data, 0), layout._serialize(data, 100, run('X', 10, 10),
                                                   {**moves, 1:(25, 10, 10)}, set()))
        multi = data.replace(b'(X)', b'(Hello)')
        self.assertEqual((multi, 0), layout._serialize(multi, 100, run('Hello', 10, 10), moves, set()))

    def test_reposition_and_reorder_standalone_glyphs(self):
        data = b'q 0 g BT/F0 10 Tf 10 90 TD (A)Tj ET Q q 0 g BT/F0 10 Tf 15 90 TD (B)Tj ET Q'
        changed, count = layout._serialize(data, 100, run('AB', 10, 10),
                                           {1:(10, 10, 10), 0:(15, 10, 10)}, set())
        self.assertEqual(count, 2)
        self.assertLess(changed.index(b'(B)'), changed.index(b'(A)'))


class MarginalTextTests(unittest.TestCase):
    rect = pymupdf.Rect(0, 0, 600, 800)

    def test_folio_restores_single_centered_line_only(self):
        src = run('-25-', 290, 762)
        tgt = run('‑', 290, 761, size=7) + run('25‑', 290, 772, 1, size=7)
        moves = layout._folio(src, tgt, self.rect)
        self.assertEqual([290, 295, 300, 305], [v[0] for v in moves.values()])
        self.assertEqual({762}, {v[1] for v in moves.values()})
        self.assertFalse(layout._folio(src, src, self.rect))
        self.assertFalse(layout._folio(run('-26-', 290, 762), tgt, self.rect))
        self.assertFalse(layout._folio(run('-25-', 281, 762), tgt, self.rect))
        self.assertFalse(layout._folio(src, tgt + run('A', 305, 772, 4), self.rect))

    def test_orphan_requires_callout_and_sentence_boundary(self):
        src = run('Adjacent reminder', 80, 710) + run('More details', 80, 722, 17)
        badge = run('!', 60, 719, 29)
        line = '請先完整閱讀以下說明。務必確認'
        tgt = run(line, 80, 710, size=8) + run('後', 80, 722, len(line), size=8)
        moves = layout._note_orphan(src+badge, tgt, self.rect)
        self.assertEqual(list(moves), list(range(len(line)-4, len(line)+1)))
        self.assertFalse(layout._note_orphan(src, tgt, self.rect))
        self.assertFalse(layout._note_orphan(src+badge, tgt+run('a', 92, 722, 80), self.rect))
        no_cut = [replace(g, ch='和') if g.ch=='。' else g for g in tgt]
        self.assertFalse(layout._note_orphan(src+badge, no_cut, self.rect))


class PreLayoutTests(unittest.TestCase):
    def setUp(self):
        self.pdf = pymupdf.open()
        self.addCleanup(self.pdf.close)
        self.pdf.new_page(width=400, height=600)
        page = self.pdf[0]
        page.insert_text((20, 36), 'Subject list', fontname='hebo', fontsize=10)
        page.draw_line((20, 42), (380, 42))
        for k, x in enumerate((20, 220)):
            for j in range(6):
                y = 80 + j * 40
                if j in (0, 3):
                    page.insert_text((x, y-15), chr(65+k*2+j//3), fontname='hebo', fontsize=10)
                page.insert_text((x, y), 'Caption', fontsize=10)
                edge = x+pymupdf.get_text_length('Caption', fontsize=10)+4
                page.insert_text((edge, y), '1', fontsize=10)
                page.insert_link({'kind':pymupdf.LINK_GOTO, 'from':pymupdf.Rect(edge,y-8,edge+6,y+2),
                                  'page':0,'to':pymupdf.Point(0,0)})
        self.page = self.pdf.reload_page(page)
        self.boxes = [pre._box((20, 52, 380, 286), 'table'), pre._box((20, 20, 110, 38), 'title')]

    def test_missing_links_only_recovered_from_same_job_and_identical_geometry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'input').mkdir()
            path = root/'input'/'source.pdf'
            self.pdf.save(path)
            with pymupdf.open(path) as doc:
                page = doc[0]
                for link in page.get_links():
                    page.delete_link(link)
                page = doc.reload_page(page)
                self.assertFalse(page.get_links())
                with patch.dict(os.environ, PDF_TRANSLATOR_FAIL_FILE=str(root/'other'/'fatal.txt')):
                    self.assertFalse(pre._job_links(page))
                with patch.dict(os.environ, PDF_TRANSLATOR_FAIL_FILE=str(root/'fatal.txt')):
                    self.assertEqual(12, len(pre._job_links(page)))
                    page.insert_text((70, 540), 'Unrelated source page')
                    self.assertFalse(pre._job_links(page))

    def test_two_line_label_overlap_requires_exact_anchor(self):
        lead = run('Main heading', 20, 80)
        tail = run('Item', 32, 92, len(lead))
        ref = run('6', 56, 92, len(lead)+len(tail), font='Ref', color=(0,0,1))
        tgt = run('翻譯主標題說明', 20, 80)
        tgt += run('及這裡的次標題文字', 20, 92, len(tgt))
        tgt += [replace(ref[0], i=len(tgt))]
        args = ([[lead, tail+ref]], {ref[0].i:ref})
        changes = layout._pinned_overlaps(*args, tgt)
        self.assertEqual(set(changes), set(range(len(tgt)-1)))
        self.assertLess(changes[len(tgt)-2][0] + 5, 56)
        for altered in (replace(tgt[-1], x=58), replace(tgt[-1], ch='5')):
            self.assertFalse(layout._pinned_overlaps(*args, tgt[:-1]+[altered]))

    def test_preserve_title_and_translate_each_entry(self):
        boxes = pre.protect(self.page, self.boxes)
        self.assertIn(self.boxes[1], boxes)
        self.assertEqual(12, sum(b[-1]=='plain text' for b in boxes))
        self.assertEqual(16, sum(b[-1]=='isolate_formula' for b in boxes))

    def test_reject_truncated_link_map_or_crossing_title(self):
        boxes = [pre._box((20, 22, 380, 286))]
        self.assertIs(pre.protect(self.page, boxes), boxes)
        self.page.delete_link(self.page.get_links()[0])
        self.page = self.pdf.reload_page(self.page)
        self.assertIs(pre.protect(self.page, self.boxes), self.boxes)


class SourceLayerTests(unittest.TestCase):
    def test_anchored_numbers_only_recover_small_horizontal_drift(self):
        source = [run(str(i%10),60,20+i*12,i,font='Ref')[0] for i in range(20)]
        labels = {g.i:[g] for g in source}
        moved = [replace(source[0],x=42)] + source[1:]
        self.assertEqual(len(labels),len(layout._anchored_labels(labels,moved)))
        for first in [replace(moved[0],x=77),replace(moved[0],x=12),
                      replace(moved[0],y=23),replace(moved[0],size=9),replace(moved[0],ch='5')]:
            self.assertFalse(layout._anchored_labels(labels,[first]+moved[1:]))
        self.assertFalse(layout._anchored_labels(labels,moved+run('x',60,20,20)))
        self.assertFalse(layout._anchored_labels(labels,moved+[replace(g,font='Copy') for g in moved]))

    def test_compressed_caption_uses_free_source_baseline(self):
        a = run('A long entry',20,110)
        b = run('with more words',32,122,len(a))
        c = run('end',32,134,len(a)+len(b))
        num = run('3',50,134,len(a)+len(b)+len(c),font='Ref',color=(0,0,1))
        words = run('標題譯文',20,112)+run('較長的項目說明',20,128,4)
        tgt = words+[replace(num[0],i=len(words))]
        moves = layout._pinned_overlaps([[a,b,c+num]],{num[0].i:num},tgt)
        self.assertEqual({110,122},{v[1] for v in moves.values()})
        self.assertNotIn(len(words),moves)
        # A number that is absent from the source may identify a different row.
        tgt[0] = replace(tgt[0],ch='8')
        self.assertFalse(layout._pinned_overlaps([[a,b,c+num]],{num[0].i:num},tgt))

    def test_note_order_does_not_clone_forms_or_cross_transform(self):
        text = b'q 0 g BT/F0 10 Tf 80 95 TD (A)Tj ET Q'
        icon = b'q 1 0 0 1 40 90 cm 0 g 0 G /X0 Do Q'
        data = text+b' '+icon
        plan = [(0,layout._NOTE_FORM.search(data))]
        changed,n = layout._note_order(data,plan)
        self.assertEqual(n,1)
        self.assertEqual(changed.split(),(icon+b' '+text).split())
        for invalid in (data+b' '+icon, b'q 1 0 0 1 2 2 cm '+data+b' Q', data+b' /X1 Do'):
            self.assertEqual(layout._note_order(invalid,plan),(invalid,0))

    def test_other_page_sharing_form_is_never_mutated(self):
        with pymupdf.open() as doc:
            doc.new_page();doc.new_page()
            form = doc.get_new_xref()
            doc.update_object(form,'<< /Type /XObject /Subtype /Form /BBox [0 0 30 30] >>')
            doc.update_stream(form,b'0 g 0 0 30 30 re f')
            icon = b'q 1 0 0 1 40 90 cm 0 g 0 G /X0 Do Q'
            for page in doc:
                doc.xref_set_key(page.xref,'Resources',f'<< /XObject << /X0 {form} 0 R >> >>')
                stream = doc.get_new_xref();doc.update_object(stream,'<<>>')
                doc.update_stream(stream,icon);page.set_contents(stream)
            first,other = doc[0],doc[1]
            original = doc.xref_stream(form)
            shapes = [(layout._NOTE_FORM.search(icon),None,form,form)]
            with patch.object(layout,'_note_shapes',return_value=shapes), \
                 patch.object(layout,'_form_text',return_value=b'1 g 0 0 30 30 re f'):
                self.assertEqual(layout.repair_note_forms(first,first),1)
            self.assertNotEqual(doc[0].get_xobjects()[0][0],form)
            self.assertEqual(doc[1].get_xobjects()[0][0],form)
            self.assertEqual(doc.xref_stream(form),original)

    def test_shared_indirect_page_resources_must_be_rejected(self):
        with pymupdf.open() as doc:
            first = doc.new_page()
            with patch.object(pymupdf.Page,'get_xobjects',return_value=[(1,'Image',0,(0,0,24,24))]), \
                 patch.object(layout,'_note_shapes',side_effect=AssertionError('indirect resources')):
                self.assertEqual(layout.repair_note_forms(first,first),0)


if __name__ == '__main__':
    unittest.main()
