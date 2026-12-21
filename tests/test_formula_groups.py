"""Regression coverage for source-glyph transport and the native output contract."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import formula_groups as fg
import formula_restore as restore
import formula_spacing as spacing
import formula_rules as rules


def run(pos, text, x, y, size=10, width=5, font='F'):
    return fg.Run(pos, font, size, b'a'*len(text), text, 'LMMathItalic', x, y, x+width,
                  size, (0.,0.,0.), True, tuple((i*4.,0.,1) for i in range(len(text))))


def cluster():
    return [run(0,'ˆ',11,97), run(1,'β',10,100), run(2,'d',15,102,7,4)]


class FormulaGroups(unittest.TestCase):
    def test_order_and_script(self):
        runs=cluster()+[run(3,'文',20,100)]
        g,=fg.clusters(runs)
        self.assertEqual(''.join(r.text for r in g.runs),'ˆβd')
        self.assertEqual((g.left,g.width),(10,9))
        self.assertEqual(g.anchor.text,'β')

    def test_reject_unrelated_base_and_unknown_font(self):
        for base in [replace(cluster()[1],x=18),replace(cluster()[1],name='Times'),
                     replace(cluster()[1],safe=False)]:
            self.assertEqual(list(fg.clusters([cluster()[0],base])),[])

    def test_limits_require_lower_and_math_operator(self):
        runs=[run(1,'p',12,98,7),run(2,'�',10,100),run(3,'q',9,115,7),run(4,'=1',13,115,7)]
        self.assertFalse(list(fg.clusters(runs)))
        runs[1]=replace(runs[1],name='LMMathExtension')
        self.assertFalse(list(fg.clusters(runs[:-1])))
        g,=fg.clusters(runs)
        self.assertEqual(len(g.runs),4)
        self.assertEqual(restore._expand(g,g.anchor,200,0).count(b' Tj'),5)

    def test_anchor_identity_and_scale(self):
        g,=fg.clusters(cluster())
        marker=replace(g.anchor,x=20,y=50,em=5)
        content=restore._expand(g,marker,200,0)
        self.assertIn(b'20.500000 151.500000 Tm',content)
        self.assertIn(b'22.500000 149.000000 Tm',content)
        self.assertEqual(content.count(b' Tj'),3)
        with self.assertRaises(ValueError):
            restore._expand(g,replace(marker,raw=b'b'),200,0)
        with self.assertRaises(ValueError):
            restore._expand(g,replace(marker,em=0),200,0)

    def test_collision_reserves_script(self):
        g,=fg.clusters(cluster())
        data=b'BT /F 10 Tf 10 100 TD (a) Tj ET BT /F 10 Tf 15 100 TD (b) Tj ET'
        ops=fg.order.parse_ops(data)
        row=[run(3,'β',10,100,font=g.key),run(8,',',15,100)]
        fitted,edits=spacing.fit(row,ops,{g.key:g},200)
        self.assertGreater(fitted[1].x,19)
        self.assertEqual(len(edits),1)
        self.assertEqual(spacing.fit(row,ops,{g.key:g},200,[(10,93,20,94)])[1],[])

    def test_collapse_complete_chain_and_reject_partial(self):
        g,=fg.clusters(cluster())
        g=replace(g,copies=3)
        data=b''.join(f' BT /{g.key} 10 Tf {x} 100 TD (a) Tj ET'.encode() for x in (10,15,20))
        ops=fg.order.parse_ops(data)
        runs=[run(3+5*i,'β',x,100,font=g.key) for i,x in enumerate((10,15,20))]
        result,edits=restore._collapse(runs,ops,{g.key:g},200)
        self.assertEqual(result,[runs[0]])
        self.assertEqual(fg._splice(data,edits).count(b'Tj'),1)
        for bad in [runs[:2], [runs[0],replace(runs[1],raw=b'b'),runs[2]],
                    [runs[0],replace(runs[1],y=130),runs[2]],
                    [runs[0],replace(runs[1],font='different'),runs[2]]]:
            with self.assertRaises(ValueError):
                restore._collapse(bad,ops,{g.key:g},200)
        with self.assertRaisesRegex(ValueError,'transformed'):
            restore._collapse(runs,ops,{g.key:g},214)

    def test_wide_reservation_and_column_gap(self):
        runs=cluster()+[run(9,'𝑇',69,100,10,5)]
        g=fg.Group(tuple(runs),runs[1],copies=12)
        row=[run(3,'β',10,100,font=g.key),run(8,'.',70,100),run(13,'A',99,100)]
        ops=fg.order.parse_ops(b'BT /F 10 Tf 10 100 TD (a) Tj ET BT /F 10 Tf 70 100 TD (b) Tj ET')
        fitted,edits=spacing.fit(row,ops,{g.key:g},200)
        self.assertGreater(fitted[1].x,74)
        self.assertEqual(fitted[2],row[2])
        self.assertEqual(len(edits),1)

    def test_overlapping_edits_fail_closed(self):
        with self.assertRaises(ValueError):
            fg._splice(b'abcd',[(0,2,b'a'),(1,3,b'b')])

    def test_original_stroke_and_code_are_used(self):
        line=rules.Rule(0,3,10,20,8,.5,b'q .5 w 0 0 m 8 0 l S Q')
        g,=fg.clusters(cluster())
        stream=rules.render(replace(g,rules=(line,)),replace(g.anchor,x=20,y=110),200)
        self.assertIn(line.source,stream)
        self.assertIn(b'10.000000 -10.000000 cm',stream)

    def test_page_font_copy_and_marker_cleanup(self):
        with fitz.open() as doc:
            p=doc.new_page()
            ref=p.insert_font(fontname='helv')
            page_ref=p.xref
            other=doc.new_page()
            doc.xref_set_key(other.xref,'Resources',doc.xref_get_key(page_ref,'Resources')[1])
            holder,prefix=fg._fonts(doc[0])
            doc.xref_set_key(holder,prefix+'BtxGroup7',f'{ref} 0 R')
            self.assertEqual([f[4] for f in doc[1].get_fonts()],['helv'])
            self.assertEqual({f[4] for f in doc[0].get_fonts()},{'helv','BtxGroup7'})
            fg._fonts(doc[0],['BtxGroup7'])
            self.assertEqual(doc[0].get_fonts(),doc[1].get_fonts())
            with self.assertRaises(ValueError):
                fg._fonts(doc[0],['helv'])

    def test_wrapped_run_keeps_operator_and_ignores_column_jump(self):
        import formula_fragments as ff
        prev=replace(run(0,'before',10,90,width=32),name='Times')
        row=[prev,run(1,'𝑃',44,90),run(2,'𝑖',49,92,7),run(3,'=',55,90)]
        row=[replace(r,x=r.x+180,right=r.right+180) for r in row]
        tail=[run(4,'𝑥',30,102),run(5,'𝑖',36,103,7),run(6,'𝑎',41,103,7),
              replace(run(7,'words',48,102),name='Times')]
        with fitz.open() as doc:
            p=doc.new_page()
            groups=list(ff.groups(p,[],row+tail))
            self.assertEqual([''.join(r.text for r in g.runs) for g in groups],['𝑃𝑖=','𝑥𝑖𝑎'])
            self.assertTrue(all(g.positioned and g.copies>1 for g in groups))
            self.assertFalse(list(ff.groups(p,[],row+[replace(r,y=r.y+200) for r in tail])))

    def test_aligned_wrap_splits_only_its_prose_box(self):
        import formula_inline as fi
        a=run(0,'𝑆',20,100,font='BtxGroup0')
        b=replace(run(2,'represents',50,100,width=100),name='Times')
        end=run(3,'𝑥',154,100,width=32,font='BtxGroup3')
        start=run(4,'𝑦',20,112,width=25,font='BtxGroup4')
        after=replace(run(5,'Therefore',48,112),name='Times')
        row=[a,replace(a,pos=1,x=25,right=35),b,end,start,after]
        box=(tuple((32,x) for x in (19,61,188,125)),.92,'plain text')
        display=(*box[:2],'isolate_formula')
        result=fi.separate_rows([box,display],row)
        top,bottom,untouched=result
        self.assertEqual(untouched,display)
        self.assertEqual(top[0][3],bottom[0][1])
        self.assertTrue(100<top[0][3][1]<104)
        self.assertEqual(fi.separate_rows(result,row),result)
        for bad in [replace(start,x=50),replace(start,y=100),replace(start,font='F')]:
            self.assertEqual(fi.separate_rows([box],row[:4]+[bad,after]),[box])

    def test_wrapped_fraction_owns_exactly_one_stroke(self):
        from unittest.mock import patch
        import formula_fragments as ff
        prefix=[replace(run(0,'given',140,80),name='Times'),run(1,'fun',150,80,width=12),
                run(2,'𝑘',162,82,7),run(3,'(',167,80),run(4,'𝑥',172,80),
                run(5,')',177,80),run(6,'=',182,80)]
        tail=[run(7,'𝑥',24,89,7),run(21,'∥',20,95,7),run(22,'𝑥',25,95,7),
              run(23,'∥',30,95,7),run(24,'𝑘',36,93),run(25,'sin',41,93,width=12),
              run(26,'(',53,93),run(27,'𝑥',58,93),run(28,')',63,93)]
        line=rules.Rule(0,12,20,90,15,.4,b'q .4 w 0 0 m 15 0 l S Q')
        with patch.object(rules,'_strokes',return_value=[(7,line)]):
            a,b=ff.fractions(None,[],prefix+tail,b'')
            self.assertEqual(a.rules,())
            self.assertEqual(b.rules,(line,))
            self.assertEqual((b.anchor.x,b.anchor.y),(20,93))
            self.assertEqual(rules.render(b,b.anchor,200).count(line.source),1)
            for bad in [replace(tail[0],y=94),replace(tail[0],safe=False),replace(tail[0],x=8)]:
                self.assertFalse(list(ff.fractions(None,[],prefix+[bad]+tail[1:],b'')))

    def test_inline_compound_subscript_and_math_call(self):
        import formula_inline as fi
        prev=replace(run(0,'block',10,100,width=25),name='Times')
        after=replace(run(3,'of',58,100,width=10),name='Times')
        with fitz.open() as doc:
            p=doc.new_page()
            sub=[prev,run(1,'𝐵',38,100,width=6),run(2,'𝑇,𝑑',44,101.5,6.6,width=11),after]
            gs=list(fi.groups(p,[],sub))
            self.assertEqual([''.join(r.text for r in g.runs) for g in gs],['𝐵𝑇,𝑑'])
            for bad in [run(2,',𝑑',44,101.5,6.6,width=8),run(2,'𝑇,',44,101.5,6.6,width=8),run(2,'𝑇,𝑑',44,100,6.6,width=11)]:
                self.assertEqual(list(fi.groups(p,[],[prev,sub[1],bad,after])),[])
            call=[prev,run(1,'𝑂',38,100,width=7),run(2,'(',45,100,width=3),run(3,'𝑁',48,100,width=7),run(4,')',55,100,width=3),replace(after,pos=5,x=60,right=70)]
            gs=list(fi.groups(p,[],call))
            self.assertEqual([''.join(r.text for r in g.runs) for g in gs],['𝑂(𝑁)'])
            plain=[prev,run(1,'𝑂',38,100,width=7),run(2,'(',45,100,width=3),replace(run(3,'see',48,100,width=12),name='Times'),run(4,')',60,100,width=3),replace(after,pos=5,x=65,right=75)]
            self.assertEqual(list(fi.groups(p,[],plain)),[])

    def test_missing_or_duplicate_anchor_is_not_publishable(self):
        g,=fg.clusters(cluster())
        with fitz.open() as doc:
            p=doc.new_page()
            p.insert_font(fontname='helv')
            for count in (0,2):
                ref=doc.get_new_xref();doc.update_object(ref,'<<>>')
                doc.update_stream(ref,b'BT /helv 10 Tf 10 100 TD (a) Tj ET '*count)
                p.set_contents(ref)
                if count:
                    holder,prefix=fg._fonts(p)
                    doc.xref_set_key(holder,prefix+g.key, str(p.get_fonts()[0][0])+' 0 R')
                    doc.update_stream(ref,doc.xref_stream(ref).replace(b'/helv',b'/'+g.key.encode()))
                with self.assertRaisesRegex(ValueError,'missing math|unexpected math'):
                    restore.restore_page(p,p,[g],None)


if __name__=='__main__':
    unittest.main()
