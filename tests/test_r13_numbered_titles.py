import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import batching
import word_boundaries as wb


class NumberedTitles(unittest.TestCase):
    def payload(self, *lines):
        with tempfile.TemporaryDirectory() as tmp, fitz.open() as doc:
            for line in lines:
                doc.new_page().insert_text((40, 80), line)
            path = Path(tmp) / 'original.pdf'
            doc.save(path)
            return wb.collect(path, range(1, len(doc)+1))

    def build(self, payload, text, label='title'):
        with patch.dict(os.environ, {wb.ENV: payload}):
            request = batching.Request('', 'batch', [(1, text, label)], None, None, [])
            prompt, _ = batching.build_prompt([request], None)
            return json.loads(prompt.rsplit('Input:\n', 1)[1])[0]['text']

    def test_restore_missing_spaces_only_in_matching_numbered_title(self):
        raw = '4.1 Why Smoothed Prolongation FailsNear Singularities'
        expected = raw.replace('FailsNear', 'Fails Near')
        hints = self.payload(expected.replace('4.1 ', '4.1\n'), '3 Discrete Formulation and Local SPD Geometry')
        self.assertEqual(self.build(hints, raw), expected)
        self.assertEqual(self.build(hints, '3 Discrete Formulation and LocalSPDGeometry'),
                         '3 Discrete Formulation and Local SPD Geometry')
        for label in ['code', 'text', 'caption', 'table']:
            self.assertEqual(self.build(hints, raw, label), raw)
        for other in [raw.replace('4.1', '4.2'), raw+' More', raw+'{v1}', raw.lower(),
                      raw.replace('Why', 'W hy'), raw.replace('FailsNear', 'Fails_Near')]:
            self.assertEqual(self.build(hints, other), other)

    def test_conflicting_source_and_invalid_payload(self):
        t = '2 Extract ResultsNow'
        for hints in [self.payload('2 Extract Results Now', t), '{}', '{"titles":[42]}',
                      '{"titles":["2 Extract Results Now{v3}"]}', '{"titles":"bad"}']:
            self.assertEqual(self.build(hints, t), t)

    def test_exact_spacing_is_idempotent(self):
        t = '5.2 Text Mining, Tokenization and DataBase Systems'
        hints = self.payload(t)
        self.assertEqual(self.build(hints, t.replace(', Tokenization and ', ',Tokenizationand')), t)
        self.assertEqual(self.build(hints, t), t)
