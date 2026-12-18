"""Offline regression tests. Run with runtime/venv/Scripts/python.exe -I tests/test_regressions.py."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from library import Library, JobManager, parse_pages, set_to_spec, spec_to_set
from storage import publish
import endpoints
import engine_patches
import providers
import pdf_style

VERTEX = "https://aiplatform.googleapis.com/v1/projects/1/locations/global/endpoints/openapi"


class PairedSearchTests(unittest.TestCase):
    def test_bidirectional_local_search_respects_words_pages_and_glossary(self):
        import pymupdf as fitz
        from search import SearchService

        with tempfile.TemporaryDirectory() as tmp:
            sources = []
            for kind, labels in (("orig", ["Keyboard monkey key", "KEY", "vector", "key"]),
                                 ("trans", ["金鑰", "金鑰", "向量", "金鑰"])):
                path = Path(tmp) / (kind + ".pdf")
                with fitz.open() as doc:
                    page = doc.new_page()
                    for i, label in enumerate(labels):
                        if i == 3:
                            page = doc.new_page()
                        page.insert_text((65, 100 + 80*i), label, fontname="china-t" if kind == "trans" else "helv")
                    doc.save(path)
                sources.append((kind, path, {1} if kind == "trans" else None))
            search = SearchService()
            hits = search.search(sources, "key")["hits"]
            self.assertEqual([h["page"] for h in hits], [1, 1, 2])
            self.assertNotIn("peer", hits[-1])
            self.assertEqual([h["peer"]["snippet"]["match"] for h in hits[:2]], ["金鑰", "金鑰"])
            self.assertNotEqual(hits[0]["peer"]["rects"], hits[1]["peer"]["rects"])
            reverse = search.search(sources, "金鑰")["hits"]
            self.assertEqual([h["peer"]["snippet"]["match"] for h in reverse], ["key", "KEY"])
            pair = search.search(sources, "vector", [("vector", "向量")])["hits"][0]
            self.assertEqual(pair["peer"]["snippet"]["match"], "向量")
            self.assertNotIn("peer", search.search(sources[:1], "key")["hits"][0])


class LinkPlacementTests(unittest.TestCase):
    def test_missing_reference_leaves_no_invisible_hotspot(self):
        import pymupdf as fitz
        with fitz.open() as original, fitz.open() as translated:
            src, dst = original.new_page(), translated.new_page()
            src.insert_text((70, 90), "[57, 99, 259] and [534]")
            dst.insert_text((80, 150), "[57, 99,,259] and 534")
            labels = ["57", "99", "259", "534"]
            links = [{"from": src.search_for(label)[0]} for label in labels]
            boxes = pdf_style._translated_boxes(src, dst, links)
            self.assertIsNone(boxes[-1])
            for label, box in zip(labels[:3], boxes):
                glyph = dst.search_for(label)[0]
                self.assertIn((glyph.tl + glyph.br) / 2, box)

    def test_reflowed_citations_in_both_exports(self):
        import pymupdf as fitz
        from pdf_merge import assemble

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, x in (("original", 60), ("chunk", 245)):
                with fitz.open() as doc:
                    for _ in range(3):
                        doc.new_page()
                    page = doc[0]
                    page.insert_text((45, 40), "5 and [15] are not the citation.")
                    page.insert_text((x, 90), "[5] and [5]")
                    page.insert_text((x, 145), "[6,")
                    page.insert_text((x, 170), "7]")
                    if name == "original":
                        for label, target in (("[5]", 1), ("6", 1), ("7", 2)):
                            for box in page.search_for(label):
                                page.insert_link(dict(kind=fitz.LINK_GOTO, page=target,
                                                      to=fitz.Point(25, 110), **{"from": box}))
                        doc.set_toc([[1, "References", 2]])
                    doc.save(folder / (name + ".pdf"))
            assemble(folder / "original.pdf", folder / "chunk.pdf", None, None,
                     "auto", [1], folder, True)
            for name, copies in (("translated", 1), ("bilingual", 2), ("raw", 1), ("raw_bilingual", 2)):
                with fitz.open(folder / (name + ".pdf")) as doc:
                    p = doc[0]
                    links = p.get_links()
                    self.assertEqual(len(links), 4 * copies)
                    self.assertEqual(doc.get_toc(), [[1, "References", 2]])
                    for label, target in (("[5]", 1), ("6", 1), ("7", 2), ("[15]", None)):
                        hits = p.search_for(label)
                        self.assertEqual(len(hits), copies * (2 if label == "[5]" else 1))
                        for box in hits:
                            center = (box.tl + box.br) / 2
                            actual = [l for l in links if center in l["from"]]
                            self.assertEqual([l["page"] for l in actual], [] if target is None else [target])
                            for link in actual:
                                self.assertAlmostEqual(link["to"].y, 110, places=2)
                                self.assertAlmostEqual(link["to"].x, 25 + (595 if center.x > 595 else 0), places=2)


class TypographyTests(unittest.TestCase):
    @unittest.skipUnless((pdf_style.FONT_DIR / "kaiu.ttf").is_file(), "DFKai-SB not installed")
    def test_kai_unicode_run_survives_pdf_round_trip(self):
        import pymupdf as fitz
        text = "翻譯品質評估這個句子是粗體。國家重要研究底線"
        face = pdf_style.TextFace("kaiu.ttf", 0, set(map(ord, text)))
        show, width = face.shape(text)
        self.assertEqual(width, len(text))
        with fitz.open() as doc:
            page = doc.new_page(width=1200, height=160)
            face.install(page, "ZhBody")
            ref = doc.get_new_xref()
            doc.update_object(ref, "<<>>")
            doc.update_stream(ref, b"BT /ZhBody 40 Tf 20 80 Td " + show + b" ET")
            page.set_contents(ref)
            pdf = doc.tobytes(garbage=3, deflate=True)
        with fitz.open(stream=pdf, filetype="pdf") as doc:
            self.assertEqual(doc[0].get_text().strip(), text)
            chars = doc[0].get_texttrace()[0]["chars"]
            self.assertEqual(len(chars), len(text))
            for i, (_, _, (x, y), _) in enumerate(chars):
                self.assertAlmostEqual(x, 20 + i * 40, places=3)
                self.assertAlmostEqual(y, 80, places=3)

    def test_unicode_cmap_has_utf16_surrogates_and_searchable_characters(self):
        import pymupdf as fitz
        with fitz.open() as doc:
            first, cmap = doc.get_new_xref(), doc.get_new_xref()
            doc.update_object(first, f"<< /ToUnicode {cmap} 0 R >>")
            doc.update_object(cmap, "<<>>")
            doc.update_stream(cmap, b"1 beginbfrange\n<0001> <0002> <20000>\nendbfrange\n"
                                    b"2 beginbfchar\n<0003> <f906>\n<0004> <2f8b2>\nendbfchar")
            self.assertTrue(pdf_style.canonicalize_engine_map(doc, first))
            data = doc.xref_stream(cmap)
            self.assertIn(b"<0001> <d840dc00>", data)
            self.assertIn(b"<0002> <d840dc01>", data)
            self.assertIn(b"<0003> <53e5>", data)
            self.assertIn(b"<0004> <6210>", data)

    def test_tight_table_labels_follow_original_baselines(self):
        import pymupdf as fitz
        with fitz.open() as src, fitz.open() as doc:
            a, b = src.new_page(), doc.new_page()
            for y in (115, 140):
                b.draw_line((40, y), (400, y))
            for i, word in enumerate(("Sequential", "Operations")):
                a.insert_text((50, 125 + 11*i), word, fontsize=10)
                b.insert_text((50, 128 + 11*i), ("序列", "操作")[i], fontname="china-t", fontsize=10)
            rows = pdf_style.label_rows(a, b)
            for y in (128, 139):
                self.assertAlmostEqual(pdf_style.row_offset(rows, 50, b.rect.height-y), 2.4, places=2)


QA = Path(__file__).resolve().parents[1] / ".qa" / "fix1218" / "layout"


class GlossaryLayoutTests(unittest.TestCase):
    """Two-column definition lists (term | prose definition) must not be typeset
    as a table, and their short terms must keep a readable size."""

    GLOSSARY = [
        (72, 100, 140, 112, "key\n", 0, 0),
        (160, 100, 540, 136, "A string of bits that is used by a cryptographic algorithm\nto transform plaintext or ciphertext in a way that is secret.\n", 1, 0),
        (72, 150, 140, 162, "hash function\n", 2, 0),
        (160, 150, 540, 186, "A function that maps a bit string of arbitrary length to a\nfixed length bit string with properties that make it useful.\n", 3, 0),
        (72, 200, 140, 212, "party\n", 4, 0),
        (160, 200, 540, 236, "An individual person or organization or device or process that\ntakes part in the protocol and exchanges messages with others.\n", 5, 0),
    ]
    TABLE = [
        (72, 100, 140, 112, "Model\n", 0, 0), (160, 100, 220, 112, "Params\n", 1, 0),
        (72, 120, 140, 132, "Base\n", 2, 0), (160, 120, 220, 132, "110M 12 768\n", 3, 0),
        (72, 140, 140, 152, "Large\n", 4, 0), (160, 140, 220, 152, "340M 24 1024\n", 5, 0),
    ]

    def test_definition_list_becomes_text(self):
        import layout_fix
        box = (60, 90, 560, 250)
        self.assertEqual(len(layout_fix.definition_blocks(self.GLOSSARY, box)), 6)
        boxes = [(tuple((64, v) for v in box), 0.9, "table")]
        out = layout_fix.correct(boxes, self.GLOSSARY)
        self.assertEqual({name for _, _, name in out}, {"plain text"})

    def test_real_table_is_kept(self):
        import layout_fix
        box = (60, 90, 560, 160)
        self.assertIsNone(layout_fix.definition_blocks(self.TABLE, box))
        boxes = [(tuple((64, v) for v in box), 0.9, "table")]
        self.assertEqual(layout_fix.correct(boxes, self.TABLE), boxes)

    def test_table_of_contents_rows_are_split(self):
        import layout_fix
        lines = []
        for i, (title, page) in enumerate([("2.1 Terms and Definitions", "2"), ("2.2 Acronyms", "4"),
                                           ("2.3 Mathematical Symbols", "5"), ("2.4.1 Data Types", "7")]):
            y = 100 + 20 * i
            lines += [(95, y, 95 + 7 * len(title), y + 16, title), (528.5, y, 537.6, y + 16, page)]
        cells = layout_fix.row_list_cells(lines, (90, 95, 540, 185))
        self.assertEqual(len(cells), 8)
        titles = [box for box, keep in cells if box[0] < 100]
        self.assertTrue(all(box[2] >= 520 for box in titles))   # title cell reaches the page number
        self.assertEqual([keep for box, keep in cells if box[0] > 500], [True] * 4)  # numbers stay as printed

    def test_symbol_list_rows_are_split(self):
        import layout_fix
        lines, y = [], 100
        for sym, text in [("n", ["Denotes the integer 256 throughout this document."]),
                          ("q", ["Denotes the prime integer 3329 throughout this document."]),
                          ("Zm", ["The ring of integers modulo m equipped with the", "operations of addition and multiplication."]),
                          ("B", ["The set of unsigned 8-bit integers (bytes)."])]:
            lines.append((95, y, 105, y + 16, sym))
            for k, t in enumerate(text):
                lines.append((173, y + 14 * k, 173 + 6 * len(t), y + 14 * k + 16, t))
            y += 14 * len(text) + 8
        cells = layout_fix.row_list_cells(lines, (90, 95, 540, y))
        self.assertEqual(len(cells), 8)
        self.assertEqual(sum(box[0] >= 170 for box, _ in cells), 4)
        # Symbols are kept as printed; descriptions are translated.
        self.assertEqual([keep for box, keep in cells], [True, False] * 4)

    def test_prose_paragraph_is_not_a_list(self):
        import layout_fix
        words = "This section outlines the conventions of the pseudocode used in this standard and"
        lines = [(77, 100 + 14 * i, 538, 116 + 14 * i, words) for i in range(6)]
        self.assertIsNone(layout_fix.row_list_cells(lines, (70, 95, 540, 200)))
        # A real table with several numeric columns is left alone, too.
        rows = [("Model", "110M", "12", "768"), ("Large", "340M", "24", "1024"), ("Huge", "1.2B", "48", "2048")]
        table = [(x, 100 + 16 * i, x + 30, 112 + 16 * i, t) for i, r in enumerate(rows) for x, t in zip((80, 160, 240, 320), r)]
        self.assertIsNone(layout_fix.row_list_cells(table, (70, 95, 400, 160), 5.0))
        # Numbered bibliography entries ([1] Author...) are not definition lists.
        refs = []
        for i, key in enumerate(("[1]", "[2]", "[3]", "[4]")):
            y = 100 + 24 * i
            refs += [(50, y, 72, y + 14, key), (84, y, 510, y + 14, "A. Author, A paper title in proceedings of a conference, 2024.")]
        self.assertIsNone(layout_fix.row_list_cells(refs, (45, 95, 520, 210)))

    def test_keep_uses_isolate_formula_and_no_overlap(self):
        import layout_fix
        lines = [
            (92, 70, 150, 86, "public-key"), (197, 70, 520, 86, "A set of three cryptographic algorithms"),
            (92, 84, 185, 100, "encryption scheme"), (197, 84, 520, 100, "that can be used by two parties"),
            (92, 98, 118, 114, "(PKE)"), (197, 98, 440, 114, "Also known as an asymmetric scheme."),
            (92, 120, 140, 136, "AES"), (197, 120, 350, 136, "Advanced Encryption Standard"),
            (92, 142, 116, 158, "XOF"), (197, 142, 350, 158, "Extendable-Output Function"),
            (92, 164, 180, 180, "ML-KEM.Decaps(dk, c)"), (197, 164, 380, 180, "Decapsulation algorithm entry"),
        ]
        box = (88, 65, 540, 190)
        cells = layout_fix.row_list_cells(lines, box)
        # 4 entries (wrapped PKE merged into 1) => 8 cells.
        self.assertEqual(len(cells), 8)
        # PKE entry translates; AES, XOF, and ML-KEM.Decaps(dk, c) stay untouched.
        self.assertEqual([keep for b, keep in cells if b[0] < 150], [False, True, True, True])
        # Consecutive entries must not overlap vertically.
        left_boxes = [b for b, _ in cells if b[0] < 150]
        for a, b in zip(left_boxes, left_boxes[1:]):
            self.assertLess(a[3], b[1])
        # correct() emits "isolate_formula" for kept cells, never "abandon".
        out = layout_fix.correct([(tuple((64, float(v)) for v in box), 0.9, "plain text")], [], lines)
        self.assertEqual({name for _, _, name in out}, {"plain text", "isolate_formula"})

    def test_inline_dot_leader_toc_and_named_colorspace_glyph(self):
        import pymupdf as fitz
        import layout_fix
        with fitz.open() as doc:
            page = doc.new_page(width=600, height=400)
            for i, line in enumerate((
                "1 Features....................................1",
                "2 Applications................................2",
                "3 Description.................................3",
            )):
                page.insert_text((55, 80 + 18 * i), line, fontsize=10)
            lines = layout_fix.page_lines(page)
            cells = layout_fix.row_list_cells(lines, (50, 60, 560, 160))
            self.assertIsNotNone(cells)
            # Each row splits into title (translate), dot leader (keep), page number (keep).
            self.assertEqual(len(cells), 9)
            self.assertEqual(sum(keep for _, keep in cells), 6)
        # Named colorspace operators (cs/scn) must still match pdf_style.GLYPH.
        sample = b"q /c1 cs .8 .1 .3 scn BT/SourceHanSerifTW-Regular.ttf 12 Tf 72 700 TD <0041> Tj ET Q"
        self.assertIsNotNone(pdf_style.GLYPH.search(sample))
        # Combining accents after ')' (e.g. MultiplyNTTs(f^, g^)) still count as signatures.
        self.assertTrue(layout_fix._is_keep([(0, 0, 100, 12, "MultiplyNTTs(f\u0302, g)\u0302")], "MultiplyNTTs(f\u0302, g)\u0302"))
        # Word-joiner U+2060 before page numbers (AsciiDoc PDFs) is stripped cleanly.
        class FakePage:
            def get_text(self, mode):
                return {"blocks": [{"lines": [
                    {"dir": (1, 0), "bbox": (519.9, 123.6, 524.4, 131.6),
                     "spans": [{"chars": [{"c": "\u2060", "bbox": (519.9, 123.6, 519.9, 131.6)},
                                          {"c": "4", "bbox": (519.9, 123.6, 524.4, 131.6)}]}]},
                ]}]}
        self.assertEqual([ln[4] for ln in layout_fix.page_lines(FakePage())], ["4"])

    @unittest.skipUnless((QA / "trial6" / "sample.zh-TW.mono.pdf").is_file(), "glossary sample not present")
    def test_squeezed_terms_restored_with_every_font(self):
        import pymupdf as fitz
        src, mono = QA / "sample.pdf", QA / "trial6" / "sample.zh-TW.mono.pdf"
        with fitz.open(src) as s, fitz.open(mono) as m:
            moves = pdf_style.squeezed_terms(s[1], m[1])
            self.assertTrue(moves)
            # Restored terms are set at no less than 0.7 of the source size.
            self.assertTrue(all(size >= 7 for _, _, size in moves.values()))
            # Pages without a glossary are left alone.
            self.assertEqual(pdf_style.squeezed_terms(s[0], m[0]), {})
        for font in pdf_style.choices():
            if not font["available"]:
                continue
            with self.subTest(font=font["id"]), tempfile.TemporaryDirectory() as tmp:
                stats = pdf_style.render(str(src), str(mono), Path(tmp), font["id"], None)
                self.assertGreater(stats["term_glyphs"], 0)


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lib = Library(Path(temp.name))
        self.ids = ["a" * 12, "b" * 12]
        for doc in self.ids:
            self.lib.dir(doc).mkdir()
            self.lib.docs[doc] = {"id": doc, "job": None}
        self.manager = JobManager(self.lib, None, asyncio.Event(), None)
        self.profile = {"id": "test", "name": "test"}

    async def asyncTearDown(self):
        if self.manager.worker:
            self.manager.worker.cancel()
            await asyncio.gather(self.manager.worker, return_exceptions=True)

    async def test_resubmit_does_not_reuse_cancelled_position(self):
        mgr = self.manager
        a, b = self.ids
        mgr.submit(a, "1", self.profile, "en")
        mgr.cancel(a)
        mgr.submit(b, "2", self.profile, "en")
        mgr.submit(a, "3", self.profile, "en")
        order = []
        async def simulate(doc):
            job = self.lib.get(doc)["job"]
            order.append((doc, job["pages"]))
            mgr._set_job(doc, progress=45)
            self.assertIs(job, self.lib.get(doc)["job"])
            job.update(status="done", progress=100)
            self.lib.save(doc)
        mgr._translate = simulate
        mgr.start()
        await asyncio.wait_for(mgr.queue.join(), 3)
        self.assertEqual(order, [(b, "2"), (a, "3")])
        self.assertEqual(Library(self.lib.root).get(a)["job"]["progress"], 100)

    async def test_submit_failure_is_resubmittable(self):
        a = self.ids[0]
        with patch.object(self.lib, "save", side_effect=PermissionError):
            with self.assertRaises(ValueError):
                self.manager.submit(a, None, self.profile, "en")
        self.manager.submit(a, "2", self.profile, "en")
        self.assertEqual(self.manager.queue.qsize(), 1)

    async def test_persistent_file_lock_does_not_kill_worker(self):
        mgr = self.manager
        a, b = self.ids
        for doc in self.ids:
            mgr.submit(doc, None, self.profile, "en")
        async def simulate(doc):
            if doc == a:
                raise PermissionError()
            mgr._set_job(doc, status="done")
        mgr._translate = simulate
        original = self.lib.save
        def save(doc):
            if doc == a:
                raise PermissionError()
            original(doc)
        with self.assertLogs("library", "ERROR"), patch.object(self.lib, "save", side_effect=save):
            mgr.start()
            await asyncio.wait_for(mgr.queue.join(), 3)
        self.assertEqual(self.lib.get(a)["job"]["status"], "error")
        self.assertEqual(self.lib.get(b)["job"]["status"], "done")

    def test_transient_file_lock(self):
        with patch("storage.os.replace", side_effect=[PermissionError(), None]) as swap:
            publish("tmp", "meta")
        self.assertEqual(swap.call_count, 2)

    def test_ranges(self):
        self.assertEqual(set_to_spec(spec_to_set("1-3", 7) | spec_to_set("5-6", 7), 7), "1-3,5-6")
        self.assertIsNone(set_to_spec(spec_to_set("1-5", 5), 5))
        with self.assertRaises(ValueError):
            parse_pages("1-6", 5)

    def test_openai_model_list(self):
        def reply(request):
            self.assertEqual(request.url.path, "/v1/models")
            self.assertEqual(request.headers["authorization"], "Bearer sample")
            return httpx.Response(200, json={"object": "list", "data": [
                {"id": "gpt-5-mini"}, {"id": "gpt-5-mini"}, {"id": "tts-1"},
                {"id": "provider/model", "name": "Flash 1214"}, {"id": None}]})
        original = httpx.Client
        with patch("providers.httpx.Client", side_effect=lambda **kw: original(transport=httpx.MockTransport(reply), **kw)):
            result = providers.list_models("https://api.openai.com/v1/", "sample")
        self.assertEqual(result["models"], ["gpt-5-mini", "provider/model"])
        self.assertIn("tts-1", result["all_models"])
        self.assertEqual(result["names"]["provider/model"], "Flash 1214")

    def test_quota_vs_rate_limit(self):
        for code, fatal in [("insufficient_quota", True), ("project_spend_limit_exceeded", True), ("rate_limit_exceeded", False)]:
            with patch("providers._chat", return_value=httpx.Response(429, json={"error": {"message": "busy", "code": code}})):
                self.assertEqual(bool(providers.preflight("http://localhost/v1", None, "test", None)), fatal)

    def test_retired_model_is_not_reported_as_bad_url(self):
        resp = httpx.Response(404, json={"error": {"message": "The model `gpt-5-mini` has been deprecated", "code": "model_not_found"}})
        with patch("providers._chat", return_value=resp):
            problem = providers.preflight("https://api.openai.com/v1", "k", "gpt-5-mini", None)
        self.assertIn("找不到這個模型", problem)
        self.assertNotIn("/v1 結尾", problem)

    def test_endpoint_headers_and_thinking_fields(self):
        oc = endpoints.auth_headers("https://opencode.ai/inference/go/openai/v1", "k")
        self.assertEqual(oc["Authorization"], "Bearer k")
        self.assertIn("x-opencode-session", oc)
        self.assertEqual(endpoints.auth_headers(VERTEX, "AQ.k"), {"x-goog-api-key": "AQ.k"})
        self.assertEqual(endpoints.effort_fields("https://api.openai.com/v1", "none"), {"reasoning_effort": "none"})
        self.assertEqual(endpoints.effort_fields("https://api.openai.com/v1", "off"), {})
        google_off = endpoints.effort_fields(endpoints.AI_STUDIO_BASE, "none")
        # Google reads a literal "extra_body" JSON field; the SDK flattens its own extra_body, hence two levels.
        self.assertEqual(google_off, {"extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}})
        self.assertEqual(endpoints.sdk_options(google_off), {"extra_body": google_off})
        self.assertEqual(endpoints.normalize_model(VERTEX, "gemini-3.8-flash"), "google/gemini-3.8-flash")
        self.assertEqual(endpoints.normalize_model(endpoints.AI_STUDIO_BASE, "models/gemini-3.8-flash"), "gemini-3.8-flash")

    def test_gemini_key_picks_endpoint(self):
        self.assertEqual(providers.resolve_base(endpoints.AI_STUDIO_BASE, "AIzaX"), (endpoints.AI_STUDIO_BASE, None))
        probe = httpx.Response(404, json={"error": {"message": "Publisher model `projects/42/locations/asia-southeast1/publishers/google/models/__probe__` was not found"}})
        with patch("providers.httpx.post", return_value=probe):
            base, problem = providers.resolve_base(endpoints.AI_STUDIO_BASE, "AQ.x")
        self.assertIsNone(problem)
        self.assertEqual(base, "https://aiplatform.googleapis.com/v1/projects/42/locations/global/endpoints/openapi")

    def test_engine_request_uses_endpoint_quirks(self):
        import openai
        from types import SimpleNamespace
        seen = {}

        def reply(request):
            seen["headers"], seen["body"] = request.headers, json.loads(request.read())
            return httpx.Response(200, json={"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "好"}}]})

        t = SimpleNamespace(options={"reasoning_effort": "none"}, model="gemini-3.8-flash", add_cache_impact_parameters=lambda *a: None)
        engine_patches.configure_translator(t, SimpleNamespace(openai_base_url=VERTEX, openai_api_key="AQ.secret"))
        client = openai.OpenAI(base_url=VERTEX, api_key="AQ.secret", http_client=httpx.Client(transport=httpx.MockTransport(reply)))
        client.chat.completions.create(model=t.model, messages=[{"role": "user", "content": "hi"}], **t.options)
        self.assertNotIn("authorization", seen["headers"])
        self.assertEqual(seen["headers"]["x-goog-api-key"], "AQ.secret")
        self.assertEqual(seen["body"]["model"], "google/gemini-3.8-flash")
        self.assertEqual(seen["body"]["extra_body"], {"google": {"thinking_config": {"thinking_budget": 0}}})
        self.assertNotIn("reasoning_effort", seen["body"])

    def test_toc_dot_leader_buffer_and_wrapped_prefix(self):
        import layout_fix
        # Touching dot leader: x1 of title == x0 of dots; plus wrapped 2-line entry "10 Mechanical..."
        lines = [
            (56.7, 103.2, 101.7, 113.3, "1 Features"),
            (101.7, 103.2, 291.9, 113.3, "........................................"),
            (292.0, 103.2, 297.0, 113.3, "1"),
            (56.7, 114.0, 118.2, 124.1, "9 Revision History"),
            (118.2, 114.0, 290.8, 124.1, "...................................."),
            (292.0, 114.0, 297.0, 124.1, "19"),
            (56.7, 124.8, 220.0, 134.9, "10 Mechanical, Packaging, and Orderable"),
            (65.7, 135.6, 115.0, 145.7, "Information"),
            (115.0, 135.6, 290.8, 145.7, "......................................"),
            (292.0, 135.6, 297.0, 145.7, "20"),
        ]
        cells = layout_fix.row_list_cells(lines, (50, 100, 300, 150))
        self.assertIsNotNone(cells)
        # First entry title box must NOT touch dot leader box (buffer >= 1.5pt)
        title_box, keep0 = cells[0]
        dot_box, keep1 = cells[1]
        self.assertFalse(keep0)
        self.assertTrue(keep1)
        self.assertGreaterEqual(dot_box[0] - title_box[2], 1.5)
        # Wrapped entry 10 extends past Information's dot leader, so it gets its own
        # non-overlapping title box above entry 10's second line (never into entry 9's dot leader).
        entry9_dot, keep9d = cells[4]
        self.assertTrue(keep9d)
        self.assertGreater(entry9_dot[0], 118.2)
        entry10_line1, keep10a = cells[6]
        entry10_line2, keep10b = cells[7]
        self.assertFalse(keep10a)
        self.assertFalse(keep10b)
        self.assertLess(entry10_line1[3], entry10_line2[1])

    def test_bold_font_name_detection(self):
        import pdf_style
        # LaTeX CMBX12 omits PDF bold flag (flags=4)
        self.assertTrue(pdf_style._is_bold_line([{"font": "CMBX12", "flags": 4, "char_flags": 16, "text": "Title"}]))
        self.assertTrue(pdf_style._is_bold_line([
            {"font": "CMBX12", "flags": 4, "char_flags": 16, "text": "series of Cu"},
            {"font": "CMR10", "flags": 4, "char_flags": 16, "text": "2"},
            {"font": "CMBX12", "flags": 4, "char_flags": 16, "text": "O"},
        ]))
        self.assertFalse(pdf_style._is_bold_line([{"font": "CMR12", "flags": 4, "char_flags": 16, "text": "Body text"}]))

    def test_free_fallback_does_not_hijack_active_api(self):
        from config_store import ConfigStore
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td))
            with patch.object(cfg.secrets, "set"), patch.object(cfg.secrets, "get", return_value="sk-fake-12345678"):
                api_p = cfg.upsert_profile({"kind": "api", "base_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini", "api_key": "sk-fake-12345678"})
                self.assertEqual(cfg.data["active_profile"], api_p["id"])
                free_p = cfg.upsert_profile({"kind": "free", "engine": "google"})
                self.assertEqual(cfg.data["active_profile"], api_p["id"])
                self.assertNotEqual(cfg.data["active_profile"], free_p["id"])

    def test_usage_summary_7d_30d_all_local_dates(self):
        from datetime import datetime, timedelta
        with tempfile.TemporaryDirectory() as td:
            lib = Library(Path(td) / "library")
            now = datetime.now()
            today_mid = now.replace(hour=0, minute=0, second=0, microsecond=0)
            rows = [
                # today (inside 7d, 30d, all)
                {"at": now.timestamp() - 5, "profile_name": "P1", "model": "m1", "total": 100, "prompt": 60, "completion": 40, "cache_hit": 10},
                # 6 days ago midnight (inclusive 7d, 30d, all)
                {"at": (today_mid - timedelta(days=6)).timestamp() + 1, "profile_name": "P1", "model": "m1", "total": 200, "prompt": 120, "completion": 80, "cache_hit": 0},
                # 7 days ago (outside 7d, inside 30d, all)
                {"at": (today_mid - timedelta(days=7)).timestamp() + 3600, "profile_name": "P1", "model": "m1", "total": 400, "prompt": 250, "completion": 150, "cache_hit": 0},
                # 29 days ago midnight (inclusive 30d, all)
                {"at": (today_mid - timedelta(days=29)).timestamp() + 1, "profile_name": "P2", "model": "m2", "total": 800, "prompt": 500, "completion": 300, "cache_hit": 0},
                # 30 days ago (outside 30d, inside all only)
                {"at": (today_mid - timedelta(days=30)).timestamp() + 3600, "profile_name": "P2", "model": "m2", "total": 1600, "prompt": 1000, "completion": 600, "cache_hit": 0},
                # future timestamp (excluded)
                {"at": now.timestamp() + 3600, "profile_name": "P1", "model": "m1", "total": 9999, "prompt": 9999, "completion": 0, "cache_hit": 0},
            ]
            (Path(td) / "usage.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            u = lib.usage_report()
            self.assertEqual(u["totals"]["days7"]["total"], 300)
            self.assertEqual(u["totals"]["days7"]["jobs"], 2)
            self.assertEqual(u["totals"]["days30"]["total"], 1500)
            self.assertEqual(u["totals"]["days30"]["jobs"], 4)
            self.assertEqual(u["totals"]["all"]["total"], 3100)
            self.assertEqual(u["totals"]["all"]["jobs"], 5)
            by_p = {g["profile_name"]: g for g in u["groups"]}
            self.assertEqual(by_p["P1"]["days7"]["total"], 300)
            self.assertEqual(by_p["P1"]["days30"]["total"], 700)
            self.assertEqual(by_p["P2"]["days7"]["total"], 0)
            self.assertEqual(by_p["P2"]["days30"]["total"], 800)
            self.assertEqual(by_p["P2"]["all"]["total"], 2400)

    def test_multicol_table_not_flattened_and_allcaps_toc_translated(self):
        import layout_fix
        # 4-column boot config table must NOT match 2-column pairs mode
        rows = layout_fix._rows([
            (119.5, 522.4, 124.8, 534.3, "0"), (198.2, 522.4, 203.5, 534.3, "0"),
            (309.6, 522.4, 338.6, 534.3, "UART1"), (428.1, 522.4, 507.2, 534.3, "Serial port 1 starts"),
            (119.5, 538.4, 124.8, 550.3, "0"), (198.2, 538.4, 203.5, 550.3, "1"),
            (313.2, 538.4, 335.1, 550.3, "Flash"), (416.9, 538.4, 518.3, 550.3, "Flash startup in module"),
            (119.5, 562.0, 124.8, 573.9, "1"), (198.2, 562.0, 203.5, 573.9, "0"),
            (315.8, 562.0, 332.4, 573.9, "IIC0"), (420.8, 562.0, 514.5, 573.9, "Not supported"),
            (119.5, 585.7, 124.8, 597.5, "1"), (198.2, 585.7, 203.5, 597.5, "1"),
            (309.6, 585.7, 338.6, 597.5, "Debug"), (416.0, 585.7, 519.5, 597.5, "For software debugging"),
        ])
        self.assertIsNone(layout_fix._detect(rows))
        # All-caps TOC headings must be translated (keep=False); short acronyms stay kept (keep=True)
        dummy = [(54.0, 163.6, 260.5, 182.1, "1. PRODUCT INTRODUCTION")]
        self.assertFalse(layout_fix._is_keep(dummy, "1. PRODUCT INTRODUCTION"))
        self.assertFalse(layout_fix._is_keep(dummy, "4.1 FUNCTION PARAMETERS"))
        self.assertFalse(layout_fix._is_keep(dummy, "SPECIFICATIONS"))
        for acr in ("AES", "XOF", "KEM", "FIPS 203", "SHAKE128", "ML-KEM", "UART0"):
            self.assertTrue(layout_fix._is_keep([(54.0, 100.0, 90.0, 112.0, acr)], acr), acr)

    # FIPS 203 page 26 (Algorithm 9 NTT): rules at 71.3 / 87.8 / 359.0.
    ALG_LINES = [
        (77.0, 68.9, 179.5, 86.0, "Algorithm 9 NTT(f)"),
        (77.4, 90.6, 390.0, 104.0, "Computes the NTT representation f of the given polynomial f in Rq."),
        (77.4, 108.4, 230.0, 120.0, "Input: array f in Z256."),
        (77.4, 122.4, 260.0, 134.0, "Output: array f in Z256."),
        (84.0, 140.0, 160.0, 152.0, "1: f <- f"),
        (300.0, 140.0, 534.0, 152.0, "> will compute NTT in-place on a copy of input array"),
        (84.0, 154.0, 130.0, 166.0, "2: i <- 1"),
        (79.0, 330.0, 140.0, 342.0, "15: return f"),
        (77.4, 380.0, 534.0, 394.0, "The inverse of the NTT is given by Algorithm 10 below and is also computed."),
    ]
    ALG_RULES = [(77.4, 71.3, 534.6), (77.4, 87.8, 534.6), (77.4, 359.0, 534.6)]

    def test_ruled_algorithm_block_is_kept_as_printed(self):
        import layout_fix
        box = lambda b, name: (tuple((64, float(v)) for v in b), 0.5, name)
        boxes = [box((76.4, 72.4, 179.5, 86.3), "title"),
                 box((75.4, 78.1, 538.4, 360.3), "plain text"),
                 box((75.4, 78.1, 538.4, 360.3), "table"),
                 box((76.4, 376.0, 536.0, 396.0), "plain text"),
                 box((299.5, 728.0, 312.8, 738.4), "abandon")]
        out = layout_fix.correct(boxes, [], self.ALG_LINES, self.ALG_RULES)
        got = sorted((b[2], tuple(round(c[1], 1) for c in b[0])) for b in out)
        self.assertEqual(got, sorted([
            ("isolate_formula", (77.4, 71.8, 534.6, 87.3)),      # title row
            ("plain text", (77.4, 88.3, 534.6, 107.9)),          # description is translated
            ("isolate_formula", (77.4, 108.0, 534.6, 358.5)),    # input/output and steps as printed
            ("plain text", (76.4, 376.0, 536.0, 396.0)),         # prose below the block untouched
            ("abandon", (299.5, 728.0, 312.8, 738.4)),
        ]))

    def test_algorithm_list_without_rules_is_untouched(self):
        import layout_fix
        # Table of contents "List of Algorithms": no rules, no numbered steps.
        lines = [(90.0, 100.0 + 14 * i, 300.0, 112.0 + 14 * i, f"Algorithm {i + 1} ForExample") for i in range(6)]
        lines += [(530.0, 100.0 + 14 * i, 536.0, 112.0 + 14 * i, str(9 + i)) for i in range(6)]
        self.assertEqual(layout_fix.algorithm_regions(lines, []), [])
        # Rules (a table) but no numbered steps between them: not an algorithm.
        rules = [(77.4, 95.0, 534.6), (77.4, 113.0, 534.6), (77.4, 200.0, 534.6)]
        self.assertEqual(layout_fix.algorithm_regions(lines, rules), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
