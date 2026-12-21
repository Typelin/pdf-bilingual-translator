import os, sys, unittest, tempfile
from pathlib import Path
from unittest.mock import patch
import pymupdf as fitz
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import word_boundaries as wb


class Boundaries(unittest.TestCase):
    def test_require_original_and_abstain_on_conflicting_spelling(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'source.pdf'
            with fitz.open() as d:
                for text in ('Jackson et al. (2019)','Jacksonet is a separate name.'):
                    d.new_page().insert_text((40,80),text)
                d.save(path)
            self.assertFalse(wb.collect(path,[1,2]))
            with patch.dict(os.environ,{wb.ENV:wb.collect(path,[1])}):
                src="<style id='1'>Jacksonet al. </style>{v3}"
                self.assertEqual(wb.repair(src),src.replace('Jacksonet','Jackson et'))
                for t in ('Caseyet al.', 'Jackson et al.', '/Jacksonet al.', 'Jacksonet al.org','@Jacksonet al.'):
                    self.assertEqual(t,wb.repair(t))
            with patch.dict(os.environ,{wb.ENV:''}):
                self.assertEqual(wb.repair(src),src)

    def test_malformed_mapping_cannot_inject_content(self):
        for payload in ('{','[]','{"Jacksonet al.":"Jones et al."}','{"Jacksonet al.":"{v2}"}'):
            with patch.dict(os.environ,{wb.ENV:payload}):
                self.assertEqual(wb.repair('Jacksonet al.'),'Jacksonet al.')

    def test_native_gap_requires_evidence_and_preserves_endpoints(self):
        with fitz.open() as doc:
            doc.new_page(); doc.new_page()
            src, dst = doc[0], doc[1]
            src.insert_text((40,80),'Jackson et al.')
            dst.insert_font(fontname='helv')
            x=50.;ops=[]
            for i,letter in enumerate('Jacksonetal.'):
                if i==9:
                    x+=3.5
                ops.append(f'BT /helv 10 Tf {x:.5f} 720 TD ({letter}) Tj ET')
                x+=fitz.get_text_length(letter,fontname='helv',fontsize=10)
            ref=doc.get_new_xref();doc.update_object(ref,'<<>>');doc.update_stream(ref,' '.join(ops).encode())
            dst.set_contents(ref)
            coords=lambda:[c[2] for s in dst.get_texttrace() for c in s['chars']]
            before=coords()
            self.assertEqual(0,wb.restore_gaps(dst,dst))
            self.assertEqual(2,wb.restore_gaps(src,dst))
            after=coords()
            self.assertEqual(before[:7]+before[9:],after[:7]+after[9:])
            self.assertAlmostEqual(after[7][0]-before[7][0],1.75,places=3)
            self.assertEqual(0,wb.restore_gaps(src,dst))
