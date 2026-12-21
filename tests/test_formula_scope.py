"""Cross-stream isolation and high-risk inline boundaries."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import pymupdf as m
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import formula_groups as fg
import formula_fragments as ff
import formula_rules as rules
import formula_spacing as spacing


def glyph(i,t,x,y=100,size=10,w=5,math=True):
    return fg.Run(i,'F',size,b'x'*len(t),t,'LMMath' if math else 'Times',x,y,x+w,size,(0.,0.,0.),True)


class FormulaScope(unittest.TestCase):
    def test_early_combining_mark_only_joins_unambiguous_math_base(self):
        from types import SimpleNamespace
        fonts = {'F': (1, 'cid', 'Type0', 'LMMath', 'F', 'Identity-H')}
        ops = [SimpleNamespace(name=k) for k in ('Tj','Tm','TJ','Tm','Tj')]
        mark = replace(glyph(0,'̂',108,97,w=0),raw=b'xx')
        word = glyph(2,'The',12,math=False)
        base = replace(glyph(4,'𝑥',100),raw=b'ab')
        def scan(*runs):
            return list(fg._early_marks(runs,ops,fonts))
        g, = scan(mark,word,base)
        self.assertEqual(g.runs, (base,mark))
        self.assertEqual(g.anchor.raw,b'ab')
        self.assertFalse(scan(mark,word,base,replace(base,x=101)))
        self.assertFalse(scan(mark,word,replace(base,y=114)))
        self.assertFalse(scan(mark,replace(word,x=103),base))
        self.assertFalse(scan(replace(mark,right=109),word,base))
        self.assertFalse(scan(replace(mark,safe=False),word,base))
        self.assertFalse(scan(mark,word,replace(base,font='Other')))
        ops[1].name = 'Tj'
        self.assertFalse(scan(mark,word,base))

    def test_wrapped_sum_keeps_limits_and_right_side_out_of_prose(self):
        row = [glyph(0,'holds(',80,w=20,math=False), glyph(1,'∑',100,93,10,8),
               glyph(2,'5',108,96,7,3,False), glyph(3,'𝑖',108,103,7,3),
               glyph(4,'=',111,103,7,4), glyph(5,'1',115,103,7,3,False),
               glyph(6,'𝑥',120), glyph(7,'𝑖',125,102,7,3), glyph(8,'=',131),
               replace(glyph(9,'2',15,112,10,5,False), safe=False, numeral_scale=.98,em=9.8),
               glyph(10,'),see2.1and3D',20,112,10,80,False)]
        with m.open() as doc:
            p = doc.new_page()
            g, = ff.wrapped_sums(p, [], row)
            self.assertEqual(''.join(r.text for r in g.runs), '∑5𝑖=1𝑥𝑖=2')
            self.assertEqual(g.runs[-1].y, g.anchor.y)
            self.assertGreater(g.runs[-1].x,g.runs[-2].right)
            self.assertEqual(g.runs[-1].numeral_scale,.98)
            self.assertEqual((row[9].x,row[9].y),(15,112))
            for idx,change in [(0,dict(text='text')), (2,dict(y=100)), (8,dict(text='+')),
                               (9,dict(numeral_scale=0)), (9,dict(y=125)), (9,dict(x=27)),
                               (10,dict(text='example')), (10,dict(y=120))]:
                changed = row.copy()
                changed[idx] = replace(changed[idx], **change)
                with self.subTest(idx=idx, change=change):
                    self.assertFalse(list(ff.wrapped_sums(p, [], changed)))
            p.draw_line((101,95),(133,95))
            self.assertFalse(list(ff.wrapped_sums(p, [], row)))

    def test_ignore_form_text_without_changing_source_or_nested_font(self):
        with m.open() as d, m.open() as inner:
            panel=inner.new_page(width=100,height=50)
            panel.insert_text((10,30),'nested')
            p=d.new_page()
            p.insert_text((20,40),'before')
            p.show_pdf_page(m.Rect(10,50,110,100),inner,0)
            p.insert_text((20,150),'after')
            p.clean_contents()
            data=p.read_contents();refs=p.get_contents();chars=p.get_text();n=d.xref_length()
            ops=fg.order.parse_ops(data)
            self.assertEqual([r.text for r in fg.read_runs(p,ops)],['before','after'])
            self.assertIn('nested',chars)
            self.assertEqual((data,refs,chars,n),(p.read_contents(),p.get_contents(),p.get_text(),d.xref_length()))
            self.assertTrue(all(v[6] in (0,p.xref) for v in fg.page_fonts(p).values()))

    def test_stacked_coefficient_requires_contiguous_function(self):
        row=[glyph(0,'coefficient',1,w=14,math=False),glyph(1,'3',20,96,7,3),
             glyph(15,'8',20,103,7,3),glyph(16,'sin',25,w=12),glyph(17,'(',37),
             glyph(18,'𝑡',42),glyph(19,')',47)]
        rule=rules.Rule(0,1,20,98,3,.4,b'q Q')
        with patch.object(rules,'_strokes',return_value=[(1,rule)]):
            g,=ff.coefficients(None,[],row,b'')
            self.assertEqual((g.anchor.text,g.anchor.y,g.rules),('𝑡',100,(rule,)))
            for i,invalid in [(1,dict(y=100)),(2,dict(x=24)),(3,dict(text='textbook')),(6,dict(safe=False)),(6,dict(text=']'))]:
                bad=row.copy();bad[i]=replace(bad[i],**invalid)
                self.assertFalse(list(ff.coefficients(None,[],bad,b'')))

    def test_nested_call_must_have_aligned_subscript(self):
        row=[glyph(0,'evaluate',0,w=15,math=False),glyph(1,'Φ',18),glyph(2,'(',23),glyph(3,'𝑋',28),
             glyph(4,'1',33,96,7,3),glyph(5,'/',36,96,7,3),glyph(6,'3',39,96,7,3),glyph(7,'𝑗',33,102,7,3),
             glyph(8,')',43),glyph(9,'.',48,math=False)]
        with m.open() as d:
            page=d.new_page();g,=ff.scripted_calls(page,[],row)
            self.assertEqual(g.runs,tuple(row[1:-1]))
            self.assertFalse(list(ff.scripted_calls(page,[],row[:7]+row[8:])))
            self.assertFalse(list(ff.scripted_calls(page,[],row[:-2]+row[-1:])))

    def test_trailing_mark_preserves_every_prefix_byte_and_kern(self):
        op,=fg.order.parse_ops(b'[(ab) -17.25 (c) -283 (^) 3.71] TJ')
        r=replace(glyph(0,'abcˆ',10,w=20,math=False),raw=b'abc^',
                  offsets=((0,0,6),(4,0,7),(8,0,8),(15,0,9)))
        mark=fg._trailing_accent(r,op)
        self.assertEqual((mark.x,mark.raw,mark.text,mark.offsets),(25,b'^','ˆ',((0.,0.,9),)))
        prefix,=fg.order.parse_ops(mark.prefix_show)
        self.assertEqual(prefix.operands[0][1],op.operands[0][1][:-2])
        for data in (b'[(abc^)] TJ', b'(abc^) Tj', b'[(abc) (x)] TJ'):
            self.assertIs(fg._trailing_accent(r,fg.order.parse_ops(data)[0]),r)
        for bad in [replace(r,safe=False),replace(r,raw=b'x'),replace(r,offsets=())]:
            self.assertIs(fg._trailing_accent(bad,op),bad)

    def test_attach_commas_inside_indices_but_not_terminal_punctuation(self):
        pair=[glyph(0,'ˆ',10),glyph(1,'𝑥',10),glyph(2,'ab',15,96,7,8)]
        for text,math,count in [('i,j',True,4),('i,',True,3),('i,j',False,3),('i,,j',True,3)]:
            g,=fg.clusters(pair+[glyph(3,text,15,102,7,8,math=math)])
            self.assertEqual(len(g.runs),count)

    def test_rejoined_relation_leaves_space_before_owned_line_only(self):
        left=glyph(3,'=',10);right=glyph(8,'𝑥',15.1)
        rule=rules.Rule(0,1,15.1,97,5,.4,b'q Q')
        a=fg.Group((left,),left);b=fg.Group((right,),right,(rule,))
        row=[replace(left,font=a.key),replace(right,font=b.key)]
        ops=fg.order.parse_ops(b'BT /F 10 Tf 10 100 TD (a) Tj ET BT /F 10 Tf 15.1 100 TD (a) Tj ET')
        fitted,_=spacing.fit(row,ops,{a.key:a,b.key:b},200)
        self.assertAlmostEqual(fitted[1].x,16.8)
        for other in (replace(b,rules=()),replace(b,rules=(replace(rule,x=19),))):
            self.assertEqual(spacing.fit(row,ops,{a.key:a,b.key:other},200)[0],row)


if __name__=='__main__':
    unittest.main()
