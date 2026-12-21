import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import batching as b


class StyledRetry(unittest.TestCase):
    source = ("1. <style id='3'>(Type</style> <style id='7'>check)</style> If {v13}is not "
              "an array of bytes of length {v30}for the value of {v39}specified by the relevant "
              "parameter set, then input checking failed.")
    fragments = ['(Type', 'check)', 'If', 'is not an array of bytes of length', 'for the value of',
                 'specified by the relevant parameter set, then input checking failed.']
    translated = ['（類型', '檢查）', '若', '不是長度為', '的位元組陣列，且參數值為', '，則檢查失敗。']

    def setUp(self):
        self.co = object.__new__(b.Coalescer)
        self.co.requests = 0
        self.co.doc_title = None
        self.co.raw = Mock(side_effect=AssertionError('unverified response'))
        self.req = b.Request('', 'batch', [(42, self.source, 'text'), (7, 'Other', 'title')], None, None, [])

    @staticmethod
    def response(values):
        return json.dumps([dict(id=i, output=v) for i, v in enumerate(values)]), 'stop'

    def test_style_and_positions_survive_bad_reply(self):
        sent = []
        def call(prompt):
            texts = [i['text'] for i in json.loads(prompt.rsplit('Input:\n', 1)[1])]
            sent.append(texts)
            if texts == self.fragments:
                return self.response(self.translated)
            return self.response([s.replace('{v39}', '{v30}') if s != 'Other' else '其他' for s in texts])
        self.co.call = call
        self.co._send([self.req])
        result = json.loads(self.req.future.result(timeout=0))
        self.assertEqual([r['id'] for r in result], [42, 7])
        self.assertEqual(result[1]['output'], '其他')
        value = result[0]['output']
        self.assertIn("<style id='3'>（類型</style><style id='7'>檢查）</style>", value)
        self.assertEqual(b.PLACEHOLDER.findall(value), ['{v13}', '{v30}', '{v39}'])
        self.assertEqual(sent, [[self.source, 'Other'], [self.source], [self.source], self.fragments])

    def test_upstream_space_styles_keep_phrases_intact(self):
        decorated = self.source.replace('is not an', "is<style id='19'> </style>not<style id='21'> </style>an")
        self.co.call = Mock(return_value=self.response(self.translated))
        result = self.co._translate_between_formulas(self.req, decorated)
        items = json.loads(self.co.call.call_args.args[0].rsplit('Input:\n', 1)[1])
        self.assertEqual([i['text'] for i in items], self.fragments)
        self.assertIn('不是長度為', result)

    def test_invalid_structure_is_never_guessed(self):
        co = self.co
        co.call = Mock(return_value=self.response(self.translated))
        for src in ["<style id='3'>Compare {v1}", "<style id='1'><style id='2'>Test</style></style> {v3}",
                    "<style id='1'>test</style><style id='1'>other</style>{v2}",
                    "<style id='1'>test</style> result < {v3}", "<code>func()</code> is {v2}",
                    "<style id='5'>f</style>oo() is {v3}", "<style id='2'>print('test')</style>{v1}"]:
            self.assertIsNone(co._translate_between_formulas(self.req, src))
        co.call.assert_not_called()

    def test_recovery_rejects_bad_fragments(self):
        for x in ['{v8}', '標記</style>', ' ', '不應出現2', '字\n字', '{ v13 }']:
            self.co.call = Mock(return_value=self.response(self.translated[:-1] + [x]))
            self.assertIsNone(self.co._translate_between_formulas(self.req, self.source))
            self.co.call.assert_called_once()

    def test_duplicate_and_coerced_ids_are_ambiguous(self):
        for key in [False, 0.25, '0.0', '00', None]:
            self.assertIsNone(b.parse_output(json.dumps([dict(id=key, output='錯')]), 1))
        self.assertIsNone(b.parse_output('[{"id":0,"output":"甲"},{"id":"0","output":"乙"}]', 1))

    def test_invalid_json_during_retry_cannot_replace_good_item_or_bypass_guard(self):
        self.co.call = Mock(side_effect=[self.response(['錯誤', '其他']), ('[]', 'stop'),
                                        ('[]', 'stop'), self.response(self.translated)])
        self.co._send([self.req])
        result = json.loads(self.req.future.result(timeout=0))
        self.assertEqual(result[1]['output'], '其他')
        self.assertEqual(b.PLACEHOLDER.findall(result[0]['output']), ['{v13}', '{v30}', '{v39}'])
        self.assertIn('類型', result[0]['output'])
        self.assertEqual(self.co.requests, 4)
        self.co.raw.assert_not_called()


if __name__ == '__main__':
    unittest.main()
