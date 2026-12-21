import sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pymupdf as m
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import prose_bounds as pb, formula_groups as fg


def box(x,y,u,v,label='plain text'):
    return tuple((32,q) for q in (x,y,u,v)),.96,label


class Bounds(unittest.TestCase):
    def test_clipped_two_rows_and_punctuation(self):
        with m.open() as d:
            p=d.new_page();p.insert_text((20,50),'Identifying inputs and targets (2018)',fontsize=10)
            p.insert_text((20,62),'can be challenging.',fontsize=10)
            right=p.get_text('words')[4][2]
            arr=[box(36,40,right-3.2,65)]
            out=pb.clean_boxes(p,arr)
            self.assertLess(out[0][0][0][1],20)
            self.assertGreater(out[0][0][2][1],right)
            self.assertEqual(out,pb.clean_boxes(p,out))
            for label in ('figure','title','table','isolate_formula'):
                other=[box(36,40,right-3.2,65,label)]
                self.assertEqual(other,pb.clean_boxes(p,other))
            conflict=arr+[box(4,40,23,66,'table')]
            self.assertEqual(36,pb.clean_boxes(p,conflict)[0][0][0][1])

    def test_gutter_code_and_unowned_ink(self):
        for name,font in [('123.', 'helv'),('start','cour'),('Block','helv')]:
            with self.subTest(name=name),m.open() as d:
                p=d.new_page();p.insert_text((20,50),name+' long text to test',fontname=font,fontsize=10)
                if name=='Block':p.insert_text((21,64),'!',fontsize=10)
                boxes=[box(32,37,170,69)]
                self.assertEqual(boxes,pb.clean_boxes(p,boxes))

    def test_stacked_scripts_require_one_base_and_opposite_sides(self):
        a=fg.Run(3,'F',10,b'Q','Q','CMMI',40,50,46,10,(0.,0.,0.),True,((0.,0.,1),))
        left=fg.replace(a,name='CMR',text='from',pos=1,x=18,right=37)
        right=fg.replace(left,text='into',pos=9,x=62,right=78)
        top=fg.replace(a,size=6,em=6,pos=5,text='max',x=47,right=59,y=46)
        bottom=fg.replace(top,text='i',pos=7,x=46,right=49,y=52)
        def check(b=bottom,r=right):
            return list(fg._stacked_scripts([left,a,top,b,r],fg.order.parse_ops(b'0 0 Td '*10)))
        self.assertEqual(3,check()[0].copies)
        self.assertFalse(check(fg.replace(bottom,y=47)))
        self.assertFalse(check(fg.replace(bottom,x=54)))
        self.assertFalse(check(r=fg.replace(right,x=112)))

    def test_identifier_leaves_the_sentence_stop_in_prose(self):
        import identifier_masks as im
        r=fg.Run(1,'F',10,b'go.', 'go.', 'CMTT',6,50,21,10,(0.,0.,0.),True,((0.,0.,1),(5.,0.,2),(10.,0.,3)))
        result=im._without_punctuation(r,fg.order.parse_ops(b'[(g)(o)(.)2]TJ')[0])
        self.assertEqual(('go',b'go',16), (result.text,result.raw,result.right))
        self.assertIn(b'-1000.00000000 <2e>',result.suffix_show)
        self.assertIsNone(im._without_punctuation(r,fg.order.parse_ops(b'[(go.)]TJ')[0]))

    def test_mask_respects_saved_and_restored_colour(self):
        import identifier_masks as im
        ops=fg.order.parse_ops(b'0 0 0 1 k q 1 0 0 rg BI /IM true /W 1 /H 1 /BPC 1 ID \x00 EI Q BI /IM true /W 1 /H 1 /BPC 1 ID \x00 EI')
        self.assertEqual([5],list(im._black_masks(ops)))

    def test_preserve_rgb_and_reverse_space(self):
        import formula_spacing as fs,formula_restore as fr
        color=(0.13669031858444214,0.12195010483264923,0.1252918243408203)
        a=fg.Run(3,'C',10,b'X','X','Math',100,50,106,10,color,True,((0.,0.,1),))
        b=fg.replace(a,x=106,right=121)
        g=fg.Group((a,b),a);marker=fg.replace(a,font=g.key)
        space=fg.replace(a,pos=8,x=124,right=126,text='\xa0');han=fg.replace(a,pos=13,x=110,right=120,text='文')
        ops=fg.order.parse_ops(b'BT /C 10 Tf 100 50 TD (X) Tj ET BT /C 10 Tf 124 50 TD ( ) Tj ET BT /C 10 Tf 110 50 TD (Y) Tj ET')
        new,edits=fs.fit([marker,space,han],ops,{g.key:g},500)
        self.assertEqual(new[-1].x,126);self.assertEqual(len(edits),1)
        self.assertFalse(fs._backtrack(marker,space,fg.replace(han,y=61),{g.key:g}))
        self.assertFalse(fs._backtrack(marker,space,fg.replace(han,text='2'),{g.key:g}))
        self.assertIn(b'0.136690318584 0.121950104833 0.125291824341 rg',fr._expand(g,marker,100,0))

    def test_wide_requires_named_code_and_geometric_overlay(self):
        lookup=Mock();page=SimpleNamespace(parent=SimpleNamespace(xref_get_key=lookup))
        mark=fg.Run(0,'a',10,b'x','�','MSBM10',54,48,72,10,(0.,0.,0.),True)
        base=fg.Run(1,'b',10,b'XYZ','XYZ','CMMI10',52,50,73,10,mark.color,True)
        def probe(key,body=base):
            lookup.return_value=('array',key)
            return list(fg._wide_accents(page,{'a':(1,)},[mark,body],[]))
        group,=probe('[119 /other /hatwide]')
        self.assertEqual((group.runs,group.anchor.x,group.anchor.y,group.anchor.raw),((mark,base),52,50,b'X'))
        for bad in ['[119 /hatwide]','[120 /question]','[120 /hatwideOther]']:
            self.assertFalse(probe(bad))
        self.assertFalse(probe('[120 /hatwide]',fg.replace(base,y=66)))

if __name__=='__main__':unittest.main()
