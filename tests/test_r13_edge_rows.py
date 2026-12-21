import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import pymupdf as m
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import prose_bounds as pb
import script_join as sj


def box(r, label='plain text'):
    return tuple((64, n) for n in r), .83, label


def rect(b):
    return m.Rect([v for _, v in b[0]])


class EdgeRows(unittest.TestCase):
    def test_single_clipped_sentence_and_negative_neighbours(self):
        for kind in ['prose', 'table', 'formula', 'adjacent', 'code', 'multiline', 'one_edge', 'url']:
            with self.subTest(kind=kind), m.open() as doc:
                page=doc.new_page()
                text='Annual interest, transfer and investment charges'
                if kind=='url':
                    text='Annual interest, https://example.org and charges'
                page.insert_text((50, 60),text, fontsize=10, fontname='cour' if kind=='code' else 'helv')
                right=page.get_text('words')[-1][2]
                r=(80,49,right if kind=='one_edge' else right-12,74 if kind=='multiline' else 62)
                boxes=[box(r)]
                if kind in ('table','formula'):
                    boxes.append(box((47,48,69,63),kind))
                elif kind=='adjacent':
                    page.insert_text((48,58), 'Q', fontsize=8)
                elif kind=='multiline':
                    page.insert_text((90,72),'Second paragraph', fontsize=10)
                out=pb.clean_boxes(page,boxes)
                if kind=='prose':
                    self.assertLess(rect(out[0]).x0,50)
                    self.assertGreater(rect(out[0]).x1,right)
                    self.assertEqual(out,pb.clean_boxes(page,out))
                else:
                    self.assertEqual(out,boxes)

    @unittest.skipUnless(os.getenv('PDF_TEST_CUT_ROW'), 'optional source document')
    def test_actual_row_and_title(self):
        with m.open(os.environ['PDF_TEST_CUT_ROW']) as doc:
            p=doc[0]
            boxes=[box((48.48,204.86,300.05,415.93)),box((86.654,413.996,272.213,425.304)),
                   box((311,313.73,563.6,432.6)),box((63.1,46.82,546.28,105.7),'title')]
            out=pb.clean_boxes(p,boxes)
            self.assertLess(rect(out[1]).x0,58.93)
            self.assertGreater(rect(out[1]).x1,287.17)
            self.assertEqual(out[:1]+out[2:],boxes[:1]+boxes[2:])
            hints=sj.formula_boxes(p,out)
            self.assertEqual(len(hints),3)
            self.assertGreater(rect(hints[0]).x0,537)
            self.assertEqual(hints[1:],sj.formula_boxes(p)[1:])

    def test_math_star_requires_both_title_and_footnote(self):
        with m.open() as doc:
            p=doc.new_page()
            p.insert_text((50,70),'Our additional findings',fontsize=18)
            x=p.get_text('words')[-1][2]
            sub=[dict(text=c,left=x-40+i*5,right=x-35+i*5,top=54,bottom=72,y=70,size=18) for i,c in enumerate('findings')]
            star=dict(text='∗',left=x,right=x+6,top=46,bottom=58,y=57,size=12)
            title=[box((45,43,x+8,73),'title')]
            with patch.object(sj,'groups',return_value=[sub+[star]]):
                self.assertLess(rect(sj.formula_boxes(p,title)[0]).x0,x-35)
                p.insert_text((40,756),'*Supported by our colleagues.',fontsize=8)
                self.assertGreater(rect(sj.formula_boxes(p,title)[0]).x0,x-1)
                self.assertLess(rect(sj.formula_boxes(p,[box((45,43,x+8,73))])[0]).x0,x-35)
                for other in [sub[:1]+[star],sub+[dict(star,text='−')],sub+[dict(star,y=79)],sub+[star,star]]:
                    with patch.object(sj,'groups',return_value=[other]):
                        self.assertLess(rect(sj.formula_boxes(p,title)[0]).x0,x-35)
