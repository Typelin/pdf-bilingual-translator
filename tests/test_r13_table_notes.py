import os
from pathlib import Path
import sys
import unittest
import pymupdf as pdf
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import layout_fix as lf


def cells(page, kind='table'):
    boxes = [(((64, 10), (64, 25), (64, 300), (64, 650)), .94, kind)]
    return [tuple(v for _,v in c) for c,_,tag in lf._table_note_cells(page, boxes) if tag == 'plain text']


class DetachedNotes(unittest.TestCase):
    def test_requires_touching_same_font_and_adjacent_peer(self):
        for case in ['note','number','unrelated','missing','foreign','overlap','other']:
            with self.subTest(case=case), pdf.open() as doc:
                p=doc.new_page()
                for i, text in enumerate(['Named beneficiaries','Individual applicants','Joint applicants']):
                    if case=='missing' and i!=1: continue
                    y=70+20*i
                    p.insert_text((50,y),text,fontsize=10)
                    x=50+pdf.get_text_length(text,fontsize=10)
                    if i==1:
                        p.insert_text((x+(3 if case=='unrelated' else 0),y-(6 if case!='number' else 0)),
                                      '1',fontsize=7,fontname='tiro' if case=='foreign' else 'helv')
                    else:
                        p.insert_text((x,y-3),'2',fontsize=7)
                if case=='overlap':p.insert_text((92,88),'X',fontsize=5)
                found=cells(p,'figure' if case=='other' else 'table')
                self.assertEqual(len(found),int(case=='note'))

    @unittest.skipUnless(os.getenv('PDF_TEST_TAX'), 'optional source document')
    def test_real_table_only_detached_mark(self):
        with pdf.open(os.environ['PDF_TEST_TAX']) as doc:
            found=cells(doc[4]);self.assertEqual(len(found),1)
            x,y,u,v=found[0]
            self.assertTrue(175<x<178.8 and 553<y<556.8 and 235.37<u<238 and 567<v<570)
