import os
from pathlib import Path
import sys
import unittest
import pymupdf as pdf
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import reflow


class LinkStrokes(unittest.TestCase):
    def setUp(self):
        doc = pdf.open()
        self.addCleanup(doc.close)
        self.label = 'abc.example.org/extended/reference'
        for index in range(2):
            p = doc.new_page(width=360, height=300)
            if not index:
                for t,y in [(self.label[:16],110),(self.label[16:],124)]:
                    left = 150 if y==110 else 50
                    p.insert_text((left,y),t,fontsize=10,color=(0,0,1))
                    x = left + pdf.get_text_length(t,fontsize=10)
                    p.insert_link(dict(kind=pdf.LINK_URI,uri='https://'+self.label,
                                       **{'from':pdf.Rect(left,y-9,x,y+2)}))
                    p.draw_line((left,y+1),(x,y+1),width=.5,color=(0,0,1))
            else:
                p.insert_text((64,102),self.label,fontsize=10,color=(0,0,1))
        self.src,self.tgt=doc[0],doc[1]
        def stroke(box):
            a,b,x,y=box; y-=1; x=round(x,5)
            return (f'q n 1 0 0 -1 0 300 cm 0 0 0 1 k 1 1 0 0 K 1 J .5 w {a} {y} m '
                    f'{a} {y-.75} l {x} {y-.75} l {x} {y} l {x} {y+.75} l {a} {y+.75} l '
                    f'W* n {a} {y} m {x} {y} l S n Q').encode()
        self.parts=[stroke(k['from']) for k in self.src.get_links()]
        self.assertEqual(len(self.parts),2)
        self.data=b' '.join(self.parts)
        self.tgt.wrap_contents()
        self.tgt.parent.update_stream(self.tgt.get_contents()[0],self.tgt.read_contents()+b' '+self.data)

    def test_relocate_with_rewrap_and_no_unrelated_edits(self):
        data,n=reflow._drop_stale_link_underlines(self.data,self.src,self.tgt)
        self.assertGreater(n,0)
        self.assertEqual(data.count(b' l S'),1)
        self.assertEqual((data,0),reflow._drop_stale_link_underlines(data,self.src,self.tgt))

    def test_abstain_on_other_column(self):
        with pdf.open() as doc:
            page=doc.new_page(width=360,height=300)
            page.insert_text((175,102),self.label,fontsize=10,color=(0,0,1))
            self.assertEqual((self.data,0),reflow._drop_stale_link_underlines(self.data,self.src,page))

    def test_abstain_on_duplicate_incomplete_and_ambiguous_stroke(self):
        for data in [self.parts[0],self.data+b' '+self.parts[0],self.data.replace(b'W* n',b'W n')]:
            self.assertEqual((data,0),reflow._drop_stale_link_underlines(data,self.src,self.tgt))
        self.tgt.insert_text((64,140),self.label,fontsize=10,color=(0,0,1))
        self.assertEqual((self.data,0),reflow._drop_stale_link_underlines(self.data,self.src,self.tgt))

    @unittest.skipUnless(os.getenv('PDF_TEST_LINK_SRC') and os.getenv('PDF_TEST_LINK_OUT'),'optional real pages')
    def test_legal_multirow_no_glyph_or_unrelated_stroke_change(self):
        with pdf.open(os.environ['PDF_TEST_LINK_SRC']) as src, pdf.open(os.environ['PDF_TEST_LINK_OUT']) as doc:
            for n in [7,8]:
                with self.subTest(page=n+1):
                    p=doc[n]; before=p.get_text(); count=len(p.get_drawings()); hits=0
                    for ref in p.get_contents():
                        data=doc.xref_stream(ref)
                        new,edits=reflow._drop_stale_link_underlines(data,src[n],p)
                        if edits:
                            doc.update_stream(ref,new); hits+=edits
                    self.assertGreater(hits,0)
                    self.assertEqual(before,doc[n].get_text())
                    self.assertEqual(len(doc[n].get_drawings()),count-1)
