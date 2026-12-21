import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import pdf_style


class AliasTests(unittest.TestCase):
    def test_one_reply_character_identifies_shared_glyph(self):
        from engine_aliases import resolve
        pairs = {0x2e7e: {'查', '査'}, 20: {'為', '爲'}, 21: {'獨'}}
        self.assertEqual(resolve(pairs, set('檢查為爲獨')), {0x2e7e: ('查', {'查', '査'})})
        self.assertEqual(resolve(pairs, set('叉')), {})

    def test_map_requires_matching_gid_and_old_character(self):
        import pymupdf
        with pymupdf.open() as doc:
            ref = doc.get_new_xref()
            doc.update_object(ref, '<<>>')
            cmap = doc.get_new_xref()
            doc.update_object(cmap, '<<>>')
            doc.xref_set_key(ref, 'ToUnicode', f'{cmap} 0 R')
            doc.update_stream(cmap, b'2 beginbfchar\n<2e7e> <67fb>\n<2e7f> <67fc>\nendbfchar')
            aliases = {i: ('查', {'查', '査'}) for i in [0x2e7e, 0x2e7f]}
            self.assertTrue(pdf_style.canonicalize_engine_map(doc, ref, aliases))
            self.assertIn(b'<2E7E> <67e5>', doc.xref_stream(cmap))
            self.assertIn(b'<2E7F> <67fc>', doc.xref_stream(cmap))
            self.assertFalse(pdf_style.canonicalize_engine_map(doc, ref, aliases))

    def test_reply_repertoire_not_plaintext(self):
        import engine_aliases as ea
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {ea.ENV:tmp}):
            ea.record('[{"id":0,"output":"檢查\\u70ba12abc"}]')
            ea.record('查')
            self.assertEqual(ea.read(Path(tmp)), set('檢查為'))
            self.assertNotIn(b'abc', (Path(tmp)/ea.FILE).read_bytes())
            self.assertEqual(ea.read(Path(tmp)/'other'),set())

    def test_preserve_source_and_other_pages(self):
        from engine_aliases import candidates
        class Page:
            def __init__(self, ref, name):
                self.fonts = [(ref, 'ttf', 'Type0', 'ABCDEF+'+name, name, 'Identity-H')]
            def get_fonts(self, full=False):
                return self.fonts
        self.assertEqual(candidates([Page(3,'a.ttf'),Page(4,'b.ttf')], [Page(1,'a.ttf'),Page(2,'a.ttf')], [1]), {})
        self.assertEqual(candidates([Page(3,'a.ttf'),Page(4,'b.ttf')], [Page(1,'c.ttf'),Page(1,'c.ttf')], [1]), {})
        self.assertEqual(candidates([Page(3,'a.ttf'),Page(4,'b.ttf')], [Page(1,'c.ttf'),Page(2,'d.ttf')], [1]), {1:'c.ttf'})

    def test_skip_ambiguous_font_ownership(self):
        import engine_aliases as ea
        from unittest.mock import Mock
        def page(ref, key, base, form=0):
            return Mock(get_fonts=Mock(return_value=[(ref, 'ttf', 'Type0', base, key, 'Identity-H', form)]))
        class Doc(list):
            mapping = ('null', 'null')
            def xref_get_key(self, ref, name):
                return {'ToUnicode':('xref','55 0 R'), 'DescendantFonts':('array','[7 0 R]'),
                        'CIDToGIDMap':self.mapping, 'Subtype':('name','/CIDFontType2')}[name]
        original = [page(11,'x','AAAAAA+Source')]
        normal = page(1,'a.ttf','BBBBBB+Engine')
        self.assertEqual(ea.candidates(original,Doc([normal]),[1]), {1:'a.ttf'})
        for doc in [Doc([normal,page(2,'b.ttf','Other')]),Doc([page(1,'a.ttf','CCCCCC+Source')]),
                    Doc([page(1,'a.ttf','Engine',42)])]:
            self.assertFalse(ea.candidates(original,doc,[1]))
        doc = Doc([normal]);doc.mapping = ('xref','8 0 R')
        self.assertFalse(ea.candidates(original,doc,[1]))

    def test_disabled_observer_and_literal_brackets(self):
        import engine_aliases as ea
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {ea.ENV:tmp}):
            with patch.dict(os.environ, {'PDF_FIXES_OFF':'glyphaliases'}):
                ea.record('查')
                self.assertFalse((Path(tmp)/ea.FILE).exists())
            ea.record('[註] 查與査')
            self.assertTrue({'査','查'} <= ea.read(Path(tmp)))
