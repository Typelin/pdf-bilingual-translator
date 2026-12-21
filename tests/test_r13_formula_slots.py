import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import batching as b


class FormulaSlots(unittest.TestCase):
    def setUp(self):
        self.co = object.__new__(b.Coalescer)
        self.co.requests = 0
        self.co.doc_title = None
        self.req = b.Request('', 'single', [], None, None, [])
        self.source = 'Compare {v1} and {v1} with {v3}.'

    def recovered(self, outs):
        self.co.call = Mock(return_value=(json.dumps([{'id': i, 'output': v} for i,v in enumerate(outs)]), 'stop'))
        return self.co._translate_between_formulas(self.req, self.source)

    def test_slots_not_reassigned(self):
        result = self.recovered(['比較', '及', '與'])
        self.assertEqual(b.PLACEHOLDER.findall(result), ['{v1}', '{v1}', '{v3}'])
        self.assertEqual(result.replace(' ', ''), '比較{v1}及{v1}與{v3}.')
        payload = json.loads(self.co.call.call_args.args[0].rsplit('Input:\n', 1)[1])
        self.assertEqual([r['text'] for r in payload], ['Compare','and','with'])

    def test_ambiguous_output_rejected(self):
        for outs in [['比較'], ['比較','及','與{v2}'],['比較','及','與4'],['比較','及','<i>'],['比較','','與']]:
            self.assertIsNone(self.recovered(outs))

    def test_failed_slot_call_does_not_poison_next_request(self):
        req = b.Request('', 'single', [(0,self.source,'text')], None, None, [])
        other = b.Request('', 'single', [(1,'second item','text')], None, None, [])
        failed = json.dumps([{'id': 0, 'output':'比較'}, {'id':1,'output':'另項'}])
        self.co.call = Mock(side_effect=[(failed,'stop'), TimeoutError('slot timeout')])
        self.co._send([req,other], attempt=b.PLACEHOLDER_ATTEMPTS)
        with self.assertRaisesRegex(TimeoutError, 'slot timeout'):
            req.future.result(timeout=0)
        self.assertEqual(other.future.result(timeout=0), '另項')

    def test_skip_code_urls_and_caps(self):
        for self.source in ['API {v1} HTTP {v2} XML', 'print("before {v1} and {v2}")',
                            'def compose(x): return x + {v1}', 'https://example.org/path/{v1}']:
            self.assertIsNone(self.recovered([]))
            self.co.call.assert_not_called()

    def test_no_extra_calls_for_math_or_style(self):
        for self.source in ['{v1} = {v2}', 'text <b>before</b> {v1}', 'test{v1}'*55]:
            self.assertIsNone(self.recovered([]))
            self.co.call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
