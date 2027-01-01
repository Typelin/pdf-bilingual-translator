"""Offline regression cases for short pages, bilingual search and selective replacement."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import library
import search
import zh_policy


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.search = search.SearchService().search

    def pdf(self, *texts, rotation=0):
        path = self.root / f"{len(list(self.root.iterdir()))}.pdf"
        with pymupdf.open() as doc:
            for text in texts:
                page = doc.new_page(width=600, height=800)
                page.insert_text((40, 610 if rotation else 30), text, fontsize=8,
                                 fontname="helv" if text.isascii() else "china-t")
                page.set_rotation(rotation)
            doc.save(path)
        return path

    def test_wrapped_prefix_requires_source(self):
        from reflow import _wrapped_prefix as prefix
        self.assertEqual(prefix("在 GPT‑3\xa0175", "B 模型", "GPT-3 175B"), "GPT‑3\xa0175")
        self.assertEqual(prefix("SWAG（113", "K 個", "113K"), "（113")
        self.assertEqual(prefix("波長 1.", "5273µm", "1.5273 µm"), "1.")
        self.assertEqual(prefix("波長 1.52", "73µm", "1.5273 µm"), "1.52")
        self.assertEqual(prefix("第 1.", "5273", "11.5273"), "")
        self.assertEqual(prefix("容量 1.5", "GB。", "1.5GB"), "1.5")
        self.assertEqual(prefix("參見[ABC", "18]。", "[ABC18]"), "[ABC")
        for left, right, src in [("模型 175", "B", "1175B"), ("容量 18", "MBps", "18MB"),
                                 ("path/175", "B", "175B"), ("[ABC", "18]", "[ABC19]")]:
            self.assertEqual(prefix(left, right, src), "")

    def test_wrapped_runs_respect_column_and_are_idempotent(self):
        import reflow
        def replay(left, right, original):
            with pymupdf.open(self.pdf(original)) as src, pymupdf.open() as doc:
                page = doc.new_page(width=240, height=180)
                page.insert_font(fontname="cour")
                stream = []
                for y, line in [(120, left), (106, right)]:
                    for i, ch in enumerate(line):
                        stream.append(f"BT /cour 10 Tf {40+i*6} {y} TD <{ord(ch):02x}> Tj ET")
                ref = doc.get_new_xref()
                doc.update_object(ref, "<<>>")
                doc.update_stream(ref, "\n".join(stream).encode())
                page.set_contents(ref)
                count = reflow._rejoin_wrapped_tokens(src[0], doc[0])
                self.assertEqual(reflow._rejoin_wrapped_tokens(src[0], doc[0]), 0)
                return count, doc[0].get_text()
        self.assertIn("GPT-3 175B", replay("Model is GPT-3 175", "B.", "GPT-3 175B")[1])
        self.assertIn("[ABC18]", replay("Result [ABC", "18]end", "Result [ABC18] and more text")[1])
        self.assertEqual(replay("Some 175", "B long continuation", "175B")[0], 0)
        self.assertEqual(replay("Some 175", "B", "175 B")[0], 0)

    def test_dimension_label_inside_ruled_row(self):
        import layout_fix
        page = SimpleNamespace()
        row = (25, 21, 110, 28, "average pool, 1000-d fc, softmax")
        with patch.object(layout_fix, "page_rules", return_value=[(10,20,130), (10,29,130)]):
            boxes = layout_fix._protect_dimension_labels(page, [], [row])
            self.assertEqual([b[2] for b in boxes], ["isolate_formula"])
            self.assertFalse(layout_fix._protect_dimension_labels(page, [], [(25,50,110,57,row[4])]))
            self.assertFalse(layout_fix._protect_dimension_labels(page, [], [(*row[:4], "one, two, three")]))

    def test_math_strokes_need_consistent_glyph_geometry(self):
        import tex_marks
        pairs = [((10, 27, 8), (50, 18.5, 6)), ((11, 34, 8), (50.75, 23.75, 6)),
                 ((15, 34, 8), (53.75, 23.75, 6))]
        self.assertEqual(tex_marks._project(10, 30, 12, pairs), (50, 20.75, .75))
        self.assertIsNone(tex_marks._project(10, 30, 12, pairs[:1]))
        self.assertIsNone(tex_marks._project(10, 30, 12, pairs + [((14, 34, 8), (16, 35, 6))]))
        self.assertIsNone(tex_marks._project(10, 30, 12, [(a,a) for a,b in pairs]))

    def test_ring_requires_original_overprint(self):
        import tex_marks, reflow
        def mark(c, x, y):
            return dict(char=c, x=x, y=y, size=10, right=x+7)
        trace = [dict(chars=[(ord("˚"),)])]
        src = [mark("˚",10,18),mark("A",10,20)]
        dst = [mark("A",30,20),mark("˚",38,18)]
        page = SimpleNamespace(rect=SimpleNamespace(height=100))
        data = b"q BT /F 10 Tf 30 80 TD (A) Tj ET Q q BT /F 10 Tf 38 82 TD (x) Tj ET Q"
        with patch.object(reflow, "_glyphs", side_effect=[src,dst,dst,dst]):
            result, count = tex_marks.rings(page,page,data,trace)
            self.assertEqual(count, 2)
            self.assertEqual(result.count(b"34 "), 2)
            self.assertEqual(tex_marks.rings(page,page,data,trace), (data,0))
        self.assertEqual(tex_marks.rings(page,page,data,[dict(chars=[(176,)])]), (data,0))

    def test_latexit_only_removes_microscopic_invisible_text(self):
        import font_unshare
        prefix = b"q 3 Tr q 1 0 0 1 45 12 cm "
        obj = (b"BT 0.0001 Tc 0.000001 0 0 0.000001 0 0 Tm /TT1 1 Tf "
               b'(<latexit sha1_base64="YWJj">ZGVm</latexit>) Tj ET')
        stream = prefix + obj + b" Q Q"
        self.assertEqual(font_unshare.clean_latexit(stream), prefix + b" Q Q")
        for original in (stream.replace(b"3 Tr", b"0 Tr"), stream.replace(b"0.000001", b"1"),
                         stream.replace(b"latexit", b"ordinary")):
            self.assertEqual(font_unshare.clean_latexit(original), original)

    def test_rotated_plot_requires_vector_paths_and_text(self):
        from native_figures import _axis
        matrix = b"q 0.000001 0.125 -0.125 0.000001 22 34 cm BT /F 10 Tf (Axis) Tj ET Q"
        marks = b"10 20 m 20 30 l S " * 24
        self.assertTrue(_axis(marks + matrix))
        self.assertFalse(_axis(matrix))
        self.assertFalse(_axis(marks + matrix.replace(b'cm BT', b'cm /Im1 Do')))
        self.assertFalse(_axis(marks + b"1 0 0 1 0 0 cm BT /F 10 Tf (x) Tj ET"))

    def test_citation_name_escapes_fragment_parameters(self):
        from pdf_style import _destination
        class Source:
            def __len__(self):
                return 2
            def resolve_link(self, name):
                return (1, 45, 80) if name == "#nameddest=cite.A%26A%23x" else (-1,0,0)
        target = _destination(Source(), dict(kind=pymupdf.LINK_NAMED, nameddest="cite.A&A#x"))
        self.assertEqual(target["page"], 1)
        self.assertEqual(tuple(target["to"]), (45,80))

    def test_coincident_acute_and_letter_move_once(self):
        import reflow, tex_marks
        def glyphs(gap):
            return [dict(char=c,x=x,right=x+5,y=20,size=10)
                    for c,x in zip("M´a", [10,15+gap,15+gap])]
        page = SimpleNamespace(rect=SimpleNamespace(height=100))
        trace = [dict(chars=[(180,)])]
        data = b"q BT /F 10 Tf 21 80 TD (x) Tj ET Q " * 2
        with patch.object(reflow, "_glyphs", side_effect=[glyphs(0),glyphs(6)]):
            updated,count = tex_marks.acute_words(page,page,data,trace)
            self.assertEqual(count, 2)
            self.assertEqual(updated.count(b"15 80 TD"), 2)

    def test_inline_citation_does_not_consume_formula_caption(self):
        import layout_fix
        def box(kind, coords):
            return tuple((64, v) for v in coords), .9, kind
        prose = box('plain text', (300,260,552,345))
        inline = box('formula_caption', (537,263,551,274))
        tag = box('formula_caption', (537,225,551,236))
        lines = [(510,263,517,273,'in'), (538,263,552,273,'(1),')]
        check = layout_fix._inline_equation_references
        self.assertEqual(check([prose,inline,tag], lines), [prose,tag])
        self.assertEqual(check([prose,inline], lines[1:]), [prose,inline])
        self.assertEqual(check([inline], lines), [inline])

    def test_type3_glyph_width_precedes_graphics_save(self):
        import native_figures
        with pymupdf.open() as doc:
            page = doc.new_page()
            refs = []
            for data in [b" q 333 0 -2 0 300 400 d1 10 20 m f Q", b"q 20 0 d0 f Q",
                         b"q 12 0 d1 f Q", b"q 50 0 d0 f Q"]:
                ref = doc.get_new_xref()
                refs.append(ref)
                doc.update_object(ref, "<<>>")
                doc.update_stream(ref, data)
            font = doc.get_new_xref()
            doc.update_object(font, f"<< /Type /Font /Subtype /Type3 /CharProcs "
                                    f"<< /a {refs[0]} 0 R /b {refs[1]} 0 R /c {refs[2]} 0 R >> >>")
            doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F {font} 0 R >> >>")
            self.assertEqual(native_figures.restore_type3(doc, [1]), 2)
            self.assertEqual(native_figures.restore_type3(doc, [1]), 0)
            self.assertEqual(doc.xref_stream(refs[0]), b"333 0 -2 0 300 400 d1 q 10 20 m f Q")
            self.assertEqual(doc.xref_stream(refs[1]), b"20 0 d0 q f Q")
            self.assertEqual(doc.xref_stream(refs[2]), b"q 12 0 d1 f Q")
            self.assertEqual(doc.xref_stream(refs[3]), b"q 50 0 d0 f Q")

    def test_progress_reserves_completion_for_publication(self):
        for start in (0., 5.):
            values = [library._chunk_progress(start, before, weight, step)
                      for before, weight in ((0, 1/3), (1/3, 2/3))
                      for step in (0, .45, .9, .97)]
            self.assertEqual(values, sorted(values))
            self.assertGreater(values[-1], values[-2])
            self.assertLess(max(values), 99.5)
        self.assertEqual(library._chunk_progress(5, .9999, .0001, .97), 99.)

    def test_sentence_spacing_before_identifier_mask(self):
        import word_boundaries as wb
        import batching
        path = self.pdf("the release. Some researchers traced",
                        "from app reviews. Unlike these authors, the",
                        "release notes.\nIn this step")
        wb.write_sentence_source(path, [1, 2, 3], self.root)
        with patch.dict(os.environ, {'PDF_TRANSLATOR_GLYPH_DIR': str(self.root)}):
            sample = "release.Someresearchers fromappreviews.Unliketheseauthors notes.In"
            clean = wb.repair_sentences(sample)
            self.assertEqual(clean, "release. Some researchers from app reviews. Unlike these authors notes. In")
            self.assertEqual(batching.mask_identifiers(clean)[1], {})
            styled = "<style id='1'>release notes.</style>In this step"
            fixed = wb.repair_sentences(styled)
            self.assertEqual(fixed, styled.replace("</style>In", "</style> In"))
            self.assertEqual(batching.mask_identifiers(fixed)[1], {})
            for token in ("https://notes.In", "foo@notes.In", "release.Someresearchers()",
                          "pkg.notes.In", "notes.In/x", "<code>notes.In</code>", "unknown.This"):
                self.assertEqual(wb.repair_sentences(token), token)

    def test_sentence_spacing_abstains_on_source_conflict(self):
        import word_boundaries as wb
        path = self.pdf("release notes. This step", "notes.This", "from app reviews. Unlike",
                        "fromapp reviews. Unlike")
        wb.write_sentence_source(path, [1, 2, 3, 4], self.root)
        with patch.dict(os.environ, {'PDF_TRANSLATOR_GLYPH_DIR': str(self.root)}):
            sample = "notes.This fromappreviews.Unlike"
            self.assertEqual(wb.repair_sentences(sample), sample)

    def test_font_cache_needs_both_nonempty_pdfs(self):
        for name in ('', 'style-test'):
            folder = self.root / name
            folder.mkdir(exist_ok=True)
            entry = dict(layout=library.LAYOUT_VERSION, variant=name)
            (folder/'translated.pdf').write_bytes(b'mono')
            self.assertFalse(library.Library._variant_ok(self.root, entry))
            (folder/'bilingual.pdf').touch()
            self.assertFalse(library.Library._variant_ok(self.root, entry))
            (folder/'bilingual.pdf').write_bytes(b'dual')
            self.assertTrue(library.Library._variant_ok(self.root, entry))

    def test_font_save_error_preserves_existing_files_only(self):
        async def scenario():
            lib = library.Library(self.root)
            doc = '012345abcdef'
            root = lib.dir(doc)
            root.mkdir()
            old = dict(variant='style-old', layout=-1, stats={})
            result = dict(has_mono=True, version=1, font='auto', font_cache={'kai': old})
            lib.docs[doc] = dict(id=doc, result=result)
            previous = root / old['variant']
            previous.mkdir()
            fresh = root / 'style-new'

            async def render(doc_id, font):
                fresh.mkdir()
                return dict(variant=fresh.name, layout=library.LAYOUT_VERSION, stats={})

            lib._render_font = render
            with patch.object(library, 'choices', return_value=[dict(id='kai', available=True)]), \
                    patch.object(lib, 'save', side_effect=OSError('disk full')):
                await lib._warm(doc)
                self.assertIs(lib.docs[doc]['result'], result)
                self.assertTrue(previous.exists())
                self.assertFalse(fresh.exists())
                with self.assertRaises(OSError):
                    await lib.change_font(doc, 'kai')
                self.assertIs(lib.docs[doc]['result'], result)
                self.assertFalse(fresh.exists())
                self.assertTrue(previous.exists())
                for name in ('translated.pdf', 'bilingual.pdf'):
                    (previous / name).write_bytes(b'x')
                old['layout'] = library.LAYOUT_VERSION
                with self.assertRaises(OSError):
                    await lib.change_font(doc, 'kai')
                self.assertTrue(previous.exists())
        asyncio.run(scenario())

    def test_user_font_preempts_remaining_warmup(self):
        async def scenario():
            lib = library.Library(self.root)
            doc = '012345abcdef'
            lib.dir(doc).mkdir()
            lib.docs[doc] = dict(id=doc, result=dict(has_mono=True, font='auto',version=1))
            order = []
            started = asyncio.Event()
            async def render(doc_id, font):
                order.append(font)
                started.set()
                await asyncio.sleep(0)
                folder = lib.dir(doc_id) / ('style-' + font)
                folder.mkdir()
                for f in ['translated.pdf', 'bilingual.pdf']:
                    (folder/f).write_bytes(b'x')
                return dict(variant=folder.name, layout=library.LAYOUT_VERSION,
                            stats={'layout': library.LAYOUT_VERSION})
            lib._render_font = render
            with patch.object(library, 'choices', return_value=[
                    dict(id=f,available=True) for f in ['kai','ming','jhenghei']]):
                lib.warm_fonts(doc)
                await started.wait()
                await lib.change_font(doc,'jhenghei')
                await lib.warming[doc]
            self.assertEqual(order, ['kai','jhenghei','ming'])
        asyncio.run(scenario())

    def test_short_heading_but_not_page_number(self):
        path = self.pdf("這是一份繁體中文說明書與設計圖", "Overview", "Page 3", "", "4")
        self.assertEqual(zh_policy.resolve_lang("auto", path, [1, 2]), ("translate", "en"))
        self.assertEqual(zh_policy.resolve_lang("auto", path, [1, 3, 4, 5])[0], "passthrough")

    def test_scan_guard_is_conservative(self):
        path = self.pdf("Overview", "", "a" * 50 + "\n" + ("b" * 50 + "\n") * 5)
        self.assertTrue(library.short_text_pages(path, [1]))
        for pages in ([1, 2], [3], []):
            self.assertFalse(library.short_text_pages(path, pages))
        with pymupdf.open(path) as doc:
            doc[0].insert_image(pymupdf.Rect(0, 0, 100, 100), pixmap=doc[1].get_pixmap())
            doc[1].insert_text((20, 40), "Invisible OCR", render_mode=3)
            doc.saveIncr()
        for pages in ([1], [2]):
            self.assertFalse(library.short_text_pages(path, pages))

    def test_rotated_highlights(self):
        for angle in (0, 90, 180, 270):
            path = self.pdf("Alpha", rotation=angle)
            box = self.search([("orig", path, None)], "Alpha")["hits"][0]["rects"][0]
            with pymupdf.open(path) as doc:
                p = doc[0]
                rect = p.search_for("Alpha")[0] * p.rotation_matrix
                for actual, value, size in zip(box, rect, [p.rect.width, p.rect.height] * 2):
                    self.assertAlmostEqual(actual, value / size, delta=0.00001)

    def test_independent_limits_and_empty_scope(self):
        orig = self.pdf(("CPU " * 10 + "\n") * 40)
        trans = self.pdf("CPU")
        sources = [("orig", orig, None), ("trans", trans, None)]
        result = self.search(sources, "CPU")
        self.assertEqual(len(result["hits"]), 401)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["hits"][-1]["kind"], "trans")
        self.assertFalse(self.search([("orig", orig, set())], "CPU")["hits"])
        with patch.object(search, "MAX_HITS", 3):
            result = self.search(sources, "CPU")
            self.assertEqual(len(result["hits"]), 4)
            self.assertTrue(result["truncated"])

    def test_missing_initial(self):
        result = self.search([("orig", self.pdf("lgorithm"), None)], "algorithm")
        self.assertTrue(result["approx"])

    def test_typo_candidates_match_exhaustive_scan(self):
        for query, text, k in (("notes", "xontesy", 1), ("translation", "xrtanslatony", 2),
                               ("telephone", "xelephoney", 2), ("weather", "xweaathery", 1)):
            distances = [search._osa(text[i:i+size], query, k)
                         for size in range(len(query)-k, len(query)+k+1)
                         for i in range(len(text)-size+1)]
            start, end = search.DocIndex._typo(text, query, k)
            self.assertEqual(search._osa(text[start:end], query, k), min(distances))

    def test_term_boundaries(self):
        path = self.pdf("monkey keyboard", "superalgorithmic")
        for query in ("key", "algorithm"):
            self.assertFalse(self.search([("orig", path, None)], query)["hits"])

    def test_conservative_author_grid(self):
        import layout_fix
        page = SimpleNamespace(rect=pymupdf.Rect(0, 0, 600, 800))
        lines = [(x, y, x+100, y+10, name)
                 for y in (140, 165)
                 for x, name in zip((100, 250, 400), ("Mary Doe∗", "John Lee", "Ana Cox"))]
        abstract = (250, 250, 350, 260, "Abstract")
        box = ([(64, v) for v in (90, 130, 510, 190)], .95, "plain text")
        pin = lambda ls: layout_fix.protect_author_grid(page, [box], ls)
        self.assertEqual([b[2] for b in pin(lines+[abstract])], ["isolate_formula"]*2)
        self.assertEqual(pin(lines), [box])
        self.assertEqual(pin(lines[:3]+[abstract]), [box])
        self.assertEqual(pin(lines+[abstract, (140, 180, 400, 189, "University")]), [box])

    def test_model_size_needs_unambiguous_source_evidence(self):
        from batching import restore_model_spacing as repair
        self.assertEqual(repair("GPT-3 175B and GPT-3 175B", "在 GPT‑3175B 與 GPT-3 175B"),
                         "在 GPT‑3 175B 與 GPT-3 175B")
        self.assertEqual(repair("Model-4 1.5GHz", "Model-41.5GHz"), "Model-4 1.5GHz")
        for source in ("GPT-3175B", "GPT-3 175B or GPT-3175B", "GPT-31 75B / GPT-3 175B"):
            self.assertEqual(repair(source, "GPT-3175B"), "GPT-3175B")
        self.assertEqual(repair("GPT-3 175B", "/GPT-3175B"), "/GPT-3175B")

    def test_pdf_gap_lost_before_model_request(self):
        import os, tempfile, word_boundaries
        from unittest.mock import patch
        from pathlib import Path
        from batching import restore_model_spacing
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "model.pdf"
            with pymupdf.open() as doc:
                for text in ("GPT-3 175B", "GPT-3175B"):
                    doc.new_page().insert_text((50, 50), text)
                doc.save(path)
            for pages, expected in [([1], "GPT-3 175B"), ([1, 2], "GPT-3175B")]:
                hints = word_boundaries.collect(path, pages)
                with patch.dict(os.environ, {word_boundaries.ENV: hints}):
                    self.assertEqual(restore_model_spacing("GPT-3175B", "GPT-3175B"), expected)

    def test_keep_table_citation_whole(self):
        import layout_fix
        table = ((0, 0, 300, 120), .99, "table")
        numbers = [(200, y, 218, y+10, "22.4") for y in range(10, 50, 10)]
        words = [(10, 10, 50, 20, "MyModel"), (54, 10, 95, 20, "(Tuned)"),
                 (98, 10, 143, 20, "[ABC+20]")]
        lines = [(10, 10, 143, 20, "MyModel (Tuned) [ABC+20]"), *numbers]
        result = layout_fix._pin_table_values([table], lines, words, lambda b: b[0],
                                               lambda r, label: (r, .99, label))
        self.assertTrue(any(kind == "plain text" and box[2] < 98 for box, _, kind in result))
        self.assertTrue(any(kind == "isolate_formula" and 95 < box[0] < 98 and box[2] > 143
                            for box, _, kind in result))

    def test_ledger_keeps_only_latest_snapshot_and_all_legacy_jobs(self):
        lib = library.Library(self.root / "library")
        meta = {"id": "sample"}
        lib.usage_file.write_text('{"at":1,"total":11}\n{"at":2,"total":9}\n', "utf8")
        job = dict(usage_id="first", pages=None, usage_pages="33-34")
        lib.record_usage(meta, job, {"main": {"total": 123}})
        loaded = library.Library(lib.root)
        self.assertEqual(loaded.usage_report()["totals"]["all"]["total"], 143)
        job["usage_pages"] = "33-38"
        loaded.record_usage(meta, job, {"main": {"total": 215}})
        loaded.record_usage(meta, dict(job, usage_id="second"), {"main": {"total": 50}})
        report = loaded.usage_report()
        self.assertEqual(report["totals"]["all"]["total"], 285)
        self.assertEqual(report["totals"]["all"]["jobs"], 4)
        self.assertEqual(report["recent"][1]["pages"], "33-38")

    def test_translated_table_header_requires_shared_rule(self):
        import reflow
        def glyph(ch, x, y):
            return dict(char=ch, x=x, right=x+10, y=y, size=10)

        def check(right, left_y=100):
            src = [glyph("A", 50, left_y), glyph("B", 120, 100)]
            dst = [glyph("宗", 50, 103), glyph("教", 60, 103), glyph("詞", 120, 100)]
            page = SimpleNamespace(rect=pymupdf.Rect(0, 0, 400, 600),
                                   get_drawings=lambda: [{"rect": pymupdf.Rect(40, 104, right, 104)}])
            with patch.object(reflow, "_glyphs", side_effect=[src, dst]), patch.object(
                    reflow, "_apply_glyph_moves", return_value=(b"moved", 2)):
                return reflow._align_table_row_baselines(b"BT", object(), page)[1]

        self.assertEqual(check(300), 2)
        self.assertEqual(check(90), 0)
        self.assertEqual(check(300, 103), 0)

    def test_replaced_page_has_one_uri_and_no_copied_launch(self):
        import pdf_merge, pdf_style
        path = self.pdf("www.example.org")
        with pymupdf.open(path) as src, pymupdf.open(path) as dest:
            rect = src[0].search_for("www.example.org")[0]
            src[0].insert_link({"kind": pymupdf.LINK_URI, "uri": "www.example.org", "from": rect})
            pdf_merge.replace_pages(dest, src, [1])
            self.assertFalse(dest[0].get_links())
            dest[0].insert_link({"kind": pymupdf.LINK_LAUNCH, "file": "www.example.org", "from": rect})
            pdf_style.restore_navigation(src, dest)
            with pymupdf.open(stream=dest.tobytes(), filetype="pdf") as check:
                link, = check[0].get_links()
                self.assertEqual(check.xref_get_key(link["xref"], "A/S")[1], "/URI")

    def test_prepare_selected_pages(self):
        import font_unshare
        path = self.pdf("A title", "B title", "C title")
        seen = []
        with patch("text_order.reorder_page", side_effect=lambda d, p: seen.append(p.number) or 0):
            out = font_unshare.engine_input(path, self.root / "work", {}, indices=[1])
        self.assertNotEqual(out, path)
        self.assertEqual(seen, [1])
        with pymupdf.open(out) as doc:
            self.assertEqual(len(doc), 3)
            self.assertEqual(doc[0].get_text().strip(), "A title")

    def test_cancel_waits_for_preparation_to_close(self):
        import threading
        import time
        started = threading.Event()
        closed = threading.Event()

        def prepare(*args, progress, **kwargs):
            try:
                for n in range(500):
                    progress("test", n, 500)
                    started.set()
                    time.sleep(.002)
            finally:
                closed.set()

        async def check():
            job = {}
            task = asyncio.create_task(library.JobManager._prepare_input(None, None, {}, [], job))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(closed.is_set())
            self.assertIn("test", job["stage"])

        with patch("font_unshare.engine_input", side_effect=prepare):
            asyncio.run(check())

    def test_polish_only_selected_pages(self):
        import pdf_merge
        import text_color
        path = self.pdf("One", "Two", "Three")
        with patch.object(text_color, "_fix_page", return_value=0) as fix:
            pdf_merge.polish(path, path, [1])
        self.assertEqual(fix.call_count, 1)

    def test_outline_extracts_each_page_only_once(self):
        path = self.pdf("Introduction\nConclusion")
        with pymupdf.open(path) as doc:
            doc.set_toc([[1, "Introduction", 1], [1, "Conclusion", 1]])
            doc.saveIncr()
        with patch.object(library, "_lines", wraps=library._lines) as lines:
            library.toc_details(path, None, None)
        self.assertEqual(lines.call_count, 1)

    def test_partial_refresh_checkpoint_survives_restart(self):
        lib = library.Library(self.root / "library")
        meta = lib.add("test.pdf", self.pdf("One", "Two", "Three", "Four", "Five"))
        doc = meta["id"]
        profile = dict(id="p", name="test", model="m")
        jobs = library.JobManager(lib, None, asyncio.Event(), None)
        meta["result"] = dict(pages=None, has_mono=True)
        jobs.submit(doc, None, profile, "en", True, "1-4", preserve_other_pages=True)
        job = meta["job"]
        state = dict(keep=True, done=set(), variant_dirs=[])

        async def fake_merge(*args):
            for name in ("translated.pdf", "bilingual.pdf", "raw.pdf"):
                (args[-2] / name).write_bytes(b"fixture")
            return {}

        with patch.object(library, "assemble_files", side_effect=fake_merge):
            asyncio.run(jobs._merge(doc, meta, job, [1, 2], self.root / "part.pdf",
                                    state, meta["result"], {}, last=False))
        restored = library.Library(self.root / "library").get(doc)
        self.assertEqual(restored["job"]["status"], "interrupted")
        self.assertEqual(restored["job"]["remaining_pages"], "3-4")
        self.assertIsNone(restored["result"]["pages"])

    def test_selective_retranslation_contract(self):
        self.enterContext(patch.dict(os.environ, PDF_TRANSLATOR_DATA=str(self.root)))
        import app_main as app
        lib = library.Library(self.root / "library")
        meta = lib.add("test.pdf", self.pdf("One", "Two", "Three"))
        doc = meta["id"]
        lib.path(doc, "mono").write_bytes(lib.path(doc, "original").read_bytes())
        meta["result"] = dict(profile_id="p", lang_in="en", model="m", has_mono=True, pages="1-2")
        self.enterContext(patch.object(app, "library", lib))
        self.enterContext(patch.object(app.config, "get_profile", return_value=dict(id="p", name="test", model="m")))
        jobs = library.JobManager(lib, None, asyncio.Event(), None)
        body = dict(profile_id="p", pages="2-3", ignore_cache=True, preserve_other_pages=True)
        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(jobs=jobs)),
                              json=AsyncMock(return_value=body))
        body["lang_in"] = "ja"
        with self.assertRaises(ValueError):
            asyncio.run(app.translate(doc, req))
        body["lang_in"] = "en"
        asyncio.run(app.translate(doc, req))
        self.assertTrue(meta["job"]["preserve_other_pages"])
        self.assertIsNone(meta["job"]["pages"])
        self.assertEqual(meta["job"]["requested"], "2-3")
