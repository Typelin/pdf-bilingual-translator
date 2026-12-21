"""Regression tests for app/batching.py (plain asserts, no pytest).

Run: runtime\\venv\\Scripts\\python.exe -I -X utf8 tests\\test_batching.py
"""

from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import batching  # noqa: E402
from batching import Coalescer, build_prompt, parse, parse_output  # noqa: E402

CACHE_DB = os.environ.get("PDF_TEST_PROMPT_CACHE")
TIMEOUT = 10


# ---------------------------------------------------------------- helpers

def batch_prompt(items, section=None, title=None, glossary=()):
    """Build a prompt in BabelDOC's batch shape. items: list of (id, text, label)."""
    hints = []
    if title:
        hints.append(f"1. First title in full text: {title}")
    if section:
        hints.append(f"2. The most recent title is: {section}")
    head = "You are a professional zh-TW native translator.\n\n"
    if hints:
        head += "## Contextual Hints for Better Translation\n" + "\n".join(hints) + "\n\n"
    if glossary:
        head += "## Glossary Tables\n\n| Source Term | Target Term |\n|-------------|-------------|\n"
        head += "".join(f"| {s} | {t} |\n" for s, t in glossary) + "\n"
    data = [{"id": i, "input": t, "layout_label": lab} for i, t, lab in items]
    return head + batching.BATCH_MARK + "\n\n" + json.dumps(data, ensure_ascii=False, indent=2)


def single_prompt(text, section=None):
    head = "You are a professional zh-TW native translator.\n\n"
    if section:
        head += f"2. The most recent title is: {section}\n\n"
    return head + batching.SINGLE_MARK + "\n\n" + text


def built_items(prompt):
    """Extract the JSON item list from a build_prompt() result."""
    _, _, tail = prompt.rpartition("\nInput:\n")
    return json.loads(tail)


def translate_answer(prompt, drop_last=False):
    items = built_items(prompt)
    out = [{"id": d["id"], "output": "譯:" + d["text"]} for d in items]
    if drop_last:
        out = out[:-1]
    return json.dumps(out, ensure_ascii=False)


class FakeCall:
    def __init__(self, fail_over=None, raise_exc=None, delay=0.0):
        self.fail_over = fail_over  # item count above which the answer drops an item
        self.raise_exc = raise_exc
        self.delay = delay
        self.lock = threading.Lock()
        self.calls = []  # item counts per call
        self.inflight = 0
        self.max_inflight = 0

    def __call__(self, prompt):
        with self.lock:
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            if self.delay:
                time.sleep(self.delay)
            n = len(built_items(prompt))
            with self.lock:
                self.calls.append(n)
            if self.raise_exc:
                raise self.raise_exc
            bad = self.fail_over is not None and n > self.fail_over
            return translate_answer(prompt, drop_last=bad), "stop"
        finally:
            with self.lock:
                self.inflight -= 1


class FakeRaw:
    def __init__(self):
        self.lock = threading.Lock()
        self.prompts = []

    def __call__(self, prompt):
        with self.lock:
            self.prompts.append(prompt)
        return "RAW"


def run_concurrently(co, prompts):
    """Submit all prompts at once (barrier) and return futures."""
    barrier = threading.Barrier(len(prompts))

    def go(p):
        barrier.wait(TIMEOUT)
        return co.submit(p)

    pool = ThreadPoolExecutor(max_workers=len(prompts))
    futures = [pool.submit(go, p) for p in prompts]
    pool.shutdown(wait=False)
    return futures


def expect_batch_result(result, items):
    data = json.loads(result)
    assert [d["id"] for d in data] == [i for i, _, _ in items], (data, items)
    assert [d["output"] for d in data] == ["譯:" + t for _, t, _ in items], data


# ---------------------------------------------------------------- 1. real prompts

def test_parse_real_prompts():
    if not CACHE_DB:
        # Portable samples in the upstream batch, single and terminology formats.
        # An explicitly requested database must exist and contain all three.
        head = ("First title in the full text: Sample Paper\nThe most recent title is: Results\n"
                "## Glossary Tables\n\n| Source Term | Target Term |\n|-------------|-------------|\n| GPU | GPU |\n\n")
        batch_rows = [(head + '## Here is the input:\n[{"id":0,"input":"GPU time","layout_label":"plain text"}]',
                       '[{"id":0,"output":"GPU 時間"}]')]
        single_rows = [(head + "Now translate the following text:\n\nElapsed time", "耗時")]
        term_rows = [("You are an expert multilingual terminologist. Extract key terms.", "[]")]
    else:
        con = sqlite3.connect(f"file:{CACHE_DB}?mode=ro", uri=True)
        rng = random.Random(20261217)

        def sample(pattern, k):
            rows = con.execute("SELECT original_text, translation FROM _translationcache "
                               "WHERE original_text LIKE ?", (f"%{pattern}%",)).fetchall()
            return rng.sample(rows, min(k, len(rows)))

        batch_rows = sample(batching.BATCH_MARK, 30)
        single_rows = sample(batching.SINGLE_MARK, 30)
        term_rows = sample("terminologist", 5)
        con.close()
    assert batch_rows and single_rows and term_rows, "cache DB has no matching prompts"

    stats = {"glossary": 0, "section": 0, "title": 0, "answers": 0}

    def check_context(req, text):
        head = text.partition(batching.BATCH_MARK if req.kind == "batch" else batching.SINGLE_MARK)[0]
        m = re.search(r"most recent title is:[ \t]*(.+)", head)
        if m:
            assert req.section == m.group(1).strip(), (req.section, m.group(1))
            stats["section"] += 1
        else:
            assert req.section is None
        m = re.search(r"First title in (?:the )?full text:[ \t]*(.+)", head)
        if m:
            assert req.title == m.group(1).strip(), (req.title, m.group(1))
            stats["title"] += 1
        elif "First title in" in head:
            raise AssertionError("title hint present but not recognized: "
                                 + head[head.find("First title in"):][:80])
        # Glossary rows: every table body row under "## Glossary Tables".
        if "## Glossary Tables" in head:
            table = head.partition("## Glossary Tables")[2]
            rows = [ln for ln in table.splitlines() if ln.strip().startswith("|")]
            body = [ln for ln in rows
                    if "Source Term" not in ln and not set(ln) <= set("|-: \t")]
            expect = [tuple(c.strip() for c in ln.strip().strip("|").split("|")) for ln in body]
            expect = [e for e in expect if len(e) == 2]
            assert req.glossary == expect, (req.glossary[:5], expect[:5])
            if expect:
                stats["glossary"] += 1

    for text, translation in batch_rows:
        req = parse(text)
        assert req is not None and req.kind == "batch", text[:200]
        data = json.loads(text.partition(batching.BATCH_MARK)[2].strip())
        assert len(req.items) == len(data)
        assert [i for i, _, _ in req.items] == [d["id"] for d in data]
        assert [t for _, t, _ in req.items] == [d["input"] for d in data]
        check_context(req, text)
        # The cached answer to a batch prompt must be readable by parse_output.
        try:
            answer = json.loads(translation)
        except (TypeError, ValueError):
            answer = None
        ids = [d["id"] for d in data]
        if isinstance(answer, list) and ids == list(range(len(ids))):
            outs = parse_output(translation, len(ids))
            assert outs is not None, translation[:200]
            stats["answers"] += 1

    for text, _ in single_rows:
        req = parse(text)
        assert req is not None and req.kind == "single", text[-200:]
        tail = text.partition(batching.SINGLE_MARK)[2]
        assert tail.startswith("\n\n")
        assert req.items == [(0, tail[2:], "")]
        check_context(req, text)

    for text, _ in term_rows:
        assert parse(text) is None

    print(f"  {'cache' if CACHE_DB else 'fixed'} prompts: {len(batch_rows)} batch, {len(single_rows)} single, "
          f"{len(term_rows)} terminologist; with glossary={stats['glossary']}, "
          f"section={stats['section']}, title={stats['title']}, "
          f"cached answers parsed={stats['answers']}")


# ---------------------------------------------------------------- 2. build / parse_output

def test_parse_synthetic():
    p = batch_prompt([(5, "Hello", "title"), (6, "World", "plain text")],
                     section="2 Method", title="My Paper", glossary=[("GPU", "GPU"), ("kernel", "核心")])
    req = parse(p)
    assert req.kind == "batch"
    assert req.items == [(5, "Hello", "title"), (6, "World", "plain text")]
    assert req.section == "2 Method" and req.title == "My Paper"
    assert req.glossary == [("GPU", "GPU"), ("kernel", "核心")]
    assert req.size == 10

    s = parse(single_prompt("Some text\nline 2", section="Intro"))
    assert s.kind == "single" and s.items == [(0, "Some text\nline 2", "")] and s.section == "Intro"

    assert parse(single_prompt("   ")) is None
    assert parse("no marker here") is None
    assert parse(None) is None
    assert parse(batching.BATCH_MARK + "\n\nnot json") is None
    assert parse(batching.BATCH_MARK + "\n\n[]") is None
    assert parse(batching.BATCH_MARK + '\n\n[{"id": 0, "input": 3}]') is None
    assert parse(batching.BATCH_MARK + '\n\n[{"input": "x"}]') is None
    assert parse("You are an expert multilingual terminologist.\n" + single_prompt("x")) is None


def test_build_prompt():
    r1 = parse(batch_prompt([(10, "a A", "title"), (11, "b B", "text")], section="S1",
                            glossary=[("A", "甲"), ("B", "乙"), ("IR", "資訊檢索")], title="T"))
    r2 = parse(batch_prompt([(0, "c A C their", "plain text")], section="S1", glossary=[("A", "另一個"), ("C", "丙"), ("IR", "資訊檢索")]))
    r3 = parse(single_prompt("d", section="S2"))
    r4 = parse(batch_prompt([(3, "e", "")], section=None))
    prompt, n = build_prompt([r1, r2, r3, r4], None)
    items = built_items(prompt)
    assert n == 5 == len(items)
    assert [d["id"] for d in items] == [0, 1, 2, 3, 4]
    assert [d["text"] for d in items] == ["a A", "b B", "c A C their", "d", "e"]
    # section only when it changes; None never resets it
    assert [d.get("section") for d in items] == ["S1", None, None, "S2", None]
    # plain labels are dropped, others become "type"
    assert [d.get("type") for d in items] == ["title", None, None, None, None]
    assert "Paper title: T" in prompt
    assert "A heading or caption item is structurally separate" in prompt
    assert "If an item has a non-body type, preserve its own boundary" in prompt
    # glossary deduplicated, first target wins; "IR" only matched inside "their" is dropped
    gl = re.findall(r"^- (.+?) => (.+)$", prompt, re.M)
    assert gl == [("A", "甲"), ("B", "乙"), ("C", "丙")], gl
    # explicit doc title wins
    prompt2, _ = build_prompt([r1], "Doc Title")
    assert "Paper title: Doc Title" in prompt2 and "Paper title: T" not in prompt2
    # no glossary / no title
    prompt3, _ = build_prompt([r4], None)
    assert "Glossary" not in prompt3 and "Paper title" not in prompt3


def test_space_style_runs():
    text = "<style id='1'>Key</style><style id='2'> </style><style id='3'>Encapsulation</style>"
    r = parse(batch_prompt([(0, text, "text")], section=None))
    prompt, _ = build_prompt([r], None)
    assert built_items(prompt)[0]["text"] == "<style id='1'>Key</style> <style id='3'>Encapsulation</style>"
    # a styled run with real text is kept
    keep = "<style id='4'>ML-KEM</style> uses <style id='5'>K-PKE</style>"
    r2 = parse(batch_prompt([(0, keep, "text")], section=None))
    assert built_items(build_prompt([r2], None)[0])[0]["text"] == keep


def test_parse_output():
    ok = '[{"id": 0, "output": "甲"}, {"id": 1, "output": "乙"}]'
    assert parse_output(ok, 2) == ["甲", "乙"]
    assert parse_output("```json\n" + ok + "\n```", 2) == ["甲", "乙"]
    assert parse_output("```\n" + ok + "\n```", 2) == ["甲", "乙"]
    assert parse_output("Here you go:\n" + ok + "\nDone.", 2) == ["甲", "乙"]
    # out of order and string ids are fine
    assert parse_output('[{"id": "1", "output": "乙"}, {"id": 0, "output": "甲"}]', 2) == ["甲", "乙"]
    assert parse_output('[{"id": 0, "output": "甲"}]', 2) is None  # missing id
    assert parse_output(ok, 1) is None  # extra id
    assert parse_output('[{"id": 0, "output": "甲"}, {"id": 2, "output": "乙"}]', 2) is None
    assert parse_output('[{"id": 0, "output": 1}, {"id": 1, "output": "乙"}]', 2) is None
    assert parse_output('[{"id": 0, "output": null}, {"id": 1, "output": "乙"}]', 2) is None
    assert parse_output('[{"id": 0}, {"id": 1, "output": "乙"}]', 2) is None
    assert parse_output('[{"id": "x", "output": "甲"}]', 1) is None
    assert parse_output('["甲"]', 1) is None
    assert parse_output('{"id": 0, "output": "甲"}', 1) is None
    assert parse_output("not json", 1) is None
    assert parse_output("[broken", 1) is None
    assert parse_output("", 1) is None
    assert parse_output(None, 1) is None


# ---------------------------------------------------------------- 3. Coalescer

def make_batches(count, per, tag):
    return [[(k * 10 + j, f"{tag}{k}-{j} text", "plain text") for j in range(per)] for k in range(count)]


def test_coalesce_many():
    call, raw = FakeCall(), FakeRaw()
    co = Coalescer(call, raw, concurrency=8, batch_chars=100000, doc_title=None)
    groups = make_batches(20, 3, "a")
    futures = run_concurrently(co, [batch_prompt(g, section=f"S{k % 3}") for k, g in enumerate(groups)])
    for f, g in zip(futures, groups):
        expect_batch_result(f.result(TIMEOUT), g)
    assert 1 <= len(call.calls) <= 3, call.calls
    assert sum(call.calls) == 60
    assert not raw.prompts
    print(f"  coalesce: 20 prompts -> {len(call.calls)} call(s) {call.calls}")


def test_split_and_raw():
    call, raw = FakeCall(fail_over=3), FakeRaw()
    co = Coalescer(call, raw, concurrency=8, batch_chars=100000, doc_title=None)
    groups = make_batches(6, 2, "b")
    big = [(k, f"big{k}", "text") for k in range(4)]  # > fail_over on its own
    prompts = [batch_prompt(g) for g in groups] + [batch_prompt(big)]
    futures = run_concurrently(co, prompts)
    for f, g in zip(futures[:-1], groups):
        expect_batch_result(f.result(TIMEOUT), g)
    assert futures[-1].result(TIMEOUT) == "RAW"
    assert raw.prompts == [prompts[-1]], len(raw.prompts)
    assert len(call.calls) > 1 and any(n > 3 for n in call.calls), call.calls
    print(f"  split: call item counts {call.calls}, raw calls {len(raw.prompts)}")


def test_length_finish_splits():
    raw = FakeRaw()
    seen = []

    def call(prompt):
        n = len(built_items(prompt))
        seen.append(n)
        return translate_answer(prompt), ("length" if n > 2 else "stop")

    co = Coalescer(call, raw, concurrency=4, batch_chars=100000, doc_title=None)
    groups = make_batches(4, 1, "L")
    futures = run_concurrently(co, [batch_prompt(g) for g in groups])
    for f, g in zip(futures, groups):
        expect_batch_result(f.result(TIMEOUT), g)
    assert seen[0] == 4 and not raw.prompts, seen


def test_call_exception():
    call, raw = FakeCall(raise_exc=RuntimeError("upstream down")), FakeRaw()
    co = Coalescer(call, raw, concurrency=4, batch_chars=100000, doc_title=None)
    groups = make_batches(5, 2, "c")
    futures = run_concurrently(co, [batch_prompt(g) for g in groups])
    for f in futures:
        try:
            f.result(TIMEOUT)
        except RuntimeError as exc:
            assert str(exc) == "upstream down"
        else:
            raise AssertionError("expected RuntimeError")
    assert not raw.prompts
    # the Coalescer keeps working afterwards
    call.raise_exc = None
    g = [(0, "after", "text")]
    expect_batch_result(run_concurrently(co, [batch_prompt(g)])[0].result(TIMEOUT), g)


def test_unknown_goes_raw():
    call, raw = FakeCall(), FakeRaw()
    co = Coalescer(call, raw, concurrency=2, batch_chars=100000, doc_title=None)
    term = "You are an expert multilingual terminologist. Extract key terms.\n\nText: hello"
    assert co.submit(term) == "RAW"
    assert co.submit("random prompt") == "RAW"
    assert raw.prompts == [term, "random prompt"] and not call.calls


def test_single_plain_text():
    call, raw = FakeCall(), FakeRaw()
    co = Coalescer(call, raw, concurrency=2, batch_chars=100000, doc_title=None)
    texts = ["First paragraph.", "Second <b>bold</b> {v1}"]
    g = [(7, "batch item", "text")]
    futures = run_concurrently(co, [single_prompt(t, section="Intro") for t in texts] + [batch_prompt(g)])
    assert futures[0].result(TIMEOUT) == "譯:First paragraph."
    assert futures[1].result(TIMEOUT) == "譯:Second <b>bold</b> {v1}"
    expect_batch_result(futures[2].result(TIMEOUT), g)
    assert not raw.prompts


def test_concurrency_limit():
    call, raw = FakeCall(delay=0.3), FakeRaw()
    co = Coalescer(call, raw, concurrency=2, batch_chars=1000, doc_title=None)
    groups = [[(0, f"{k}" + "x" * 700, "text")] for k in range(6)]  # one prompt per batch
    futures = run_concurrently(co, [batch_prompt(g) for g in groups])
    for f, g in zip(futures, groups):
        expect_batch_result(f.result(TIMEOUT), g)
    assert len(call.calls) == 6, call.calls
    assert call.max_inflight == 2, call.max_inflight
    print(f"  concurrency: 6 calls, max in flight {call.max_inflight}")


def test_formula_placeholders():
    from batching import placeholders_match, repair_placeholders
    assert placeholders_match("if {v1}and {v2}", "若 {v1} 且 {v2}")
    # Chinese word order may move a formula with its phrase.
    assert placeholders_match("if {v1}and {v2}", "若 {v2} 則 {v1}")
    # A duplicated or dropped formula is not accepted, even if every id occurs.
    assert not placeholders_match("if {v1}and {v2}", "若 {v1} 且 {v1} 和 {v2} {v2}")
    assert not placeholders_match("if {v1}and {v2}", "若 {v1}")
    assert not placeholders_match("the matrix {v1}", "矩陣 {v7}")
    assert repair_placeholders("the matrix {v1} is", "矩陣 {v7} 為") == "矩陣  為 {v1}"
    assert repair_placeholders("x {v1}", "x {v1}") == "x {v1}"
    assert repair_placeholders("{v1} a {v2}", "{v1} 甲 {v1}") == "{v1} 甲 {v2}"
    assert repair_placeholders("{v1} a {v2}", "{v1} 甲 {v2} {v2}") == "{v1} 甲 {v2} "
    # The same id twice in the source needs only the one occurrence that is missing.
    fixed = repair_placeholders("x {v1}, y {v1}", "甲 {v1}，乙")
    assert fixed == "甲 {v1}，乙 {v1}", fixed
    assert placeholders_match("x {v1}, y {v1}", fixed)

    class Moving(FakeCall):
        # The first answer moves {v2} into the wrong item; the resend is right.
        def __call__(self, prompt):
            content, finish = super().__call__(prompt)
            if len(self.calls) == 1:
                content = content.replace("{v2}", "").replace("b{v3}", "b{v3}{v2}")
            return content, finish
    call, raw = Moving(), FakeRaw()
    co = Coalescer(call, raw, concurrency=2, batch_chars=100000, doc_title=None)
    good = [(0, "plain text", "text")]
    bad = [(0, "a{v2}", "text"), (1, "b{v3}", "text")]
    futures = run_concurrently(co, [batch_prompt(good), batch_prompt(bad)])
    expect_batch_result(futures[0].result(TIMEOUT), good)
    expect_batch_result(futures[1].result(TIMEOUT), bad)
    assert call.calls == [3, 2], call.calls

    class Forgetful(FakeCall):
        # Drops a formula on every attempt, including the resend.
        def __call__(self, prompt):
            content, finish = super().__call__(prompt)
            return content.replace("{v2}", ""), finish
    call, raw = Forgetful(), FakeRaw()
    co = Coalescer(call, raw, concurrency=2, batch_chars=100000, doc_title=None)
    src = [(0, "a{v1} b{v2}", "text")]
    result = json.loads(run_concurrently(co, [batch_prompt(src)])[0].result(TIMEOUT))
    # Never guess where the lost formula belongs: the untranslated source keeps
    # every formula in its real position instead of appending one at the end.
    assert result[0]["output"] == "a{v1} b{v2}", result
    assert call.calls == [1, 1, 1], call.calls

    class Stutter(FakeCall):
        # Repeats a formula but keeps the real one where it was written.
        def __call__(self, prompt):
            content, finish = super().__call__(prompt)
            return content.replace("b{v3}", "b{v3}{v3}"), finish
    call, raw = Stutter(), FakeRaw()
    co = Coalescer(call, raw, concurrency=2, batch_chars=100000, doc_title=None)
    src = [(0, "a{v2} b{v3}", "text")]
    result = json.loads(run_concurrently(co, [batch_prompt(src)])[0].result(TIMEOUT))
    # A repeated formula is not silently trimmed either: it might be the
    # model restating the wrong variable. Source text is the safe fallback.
    assert result[0]["output"] == "a{v2} b{v3}", result
    assert call.calls == [1, 1, 1], call.calls
    print(f"  placeholders: calls {call.calls}")


def test_cjk_style_spaces():
    raw = ("<style id='1'>2.</style> <style id='5'>（封装</style> <style id='9'>金钥</style> "
           "<style id='13'>检查）</style> <style id='17'>依</style> <style id='22'>第</style> "
           "<style id='26'>7.2</style> <style id='30'>节</style> <style id='34'>所述</style> "
           "<style id='38'>检查</style> {v21}<style id='40'>。</style>")
    got = batching.tighten_cjk_spaces(raw)
    want = ("<style id='1'>2.</style> <style id='5'>（封装</style><style id='9'>金钥</style>"
            "<style id='13'>检查）</style><style id='17'>依</style><style id='22'>第</style> "
            "<style id='26'>7.2</style> <style id='30'>节</style><style id='34'>所述</style>"
            "<style id='38'>检查</style> {v21}<style id='40'>。</style>")
    assert got == want, got
    # Latin spacing and real placeholders are untouched.
    assert batching.tighten_cjk_spaces("run <style id='1'>ML-KEM</style> <style id='3'>now</style> {v1}") == "run <style id='1'>ML-KEM</style> <style id='3'>now</style> {v1}"
    assert batching.tighten_cjk_spaces("<style id='1'>检查</style> {v1} <style id='3'>。</style>") == "<style id='1'>检查</style> {v1}<style id='3'>。</style>"
    assert batching.tighten_cjk_spaces("檢查 <style id='1'> </style>，好") == "檢查，好"
    print("ok test_cjk_style_spaces")


def test_identifier_masking_and_guards():
    # Single, dotted, underscore, and split-<style> identifiers are masked and restored.
    s1 = "Run <style id='1'>ML-KEM.</style><style id='2'>Encaps_internal</style>(ek, m) and igl.slim_precompute / flip_patch."
    m1, mp1 = batching.mask_identifiers(s1)
    assert "[[ID0]]" in m1 and "[[ID1]]" in m1 and "[[ID2]]" in m1, (m1, mp1)
    assert "Encaps_internal" not in m1 and "slim_precompute" not in m1 and "flip_patch" not in m1
    # Adjacent style spans are retained as one reversible protected identifier.
    assert m1 == "Run [[ID0]](ek, m) and [[ID1]] / [[ID2]].", m1
    assert mp1["[[ID0]]"] == "<style id='1'>ML-KEM.</style><style id='2'>Encaps_internal</style>"
    r1, ok1 = batching.restore_identifiers(m1.replace("[[ID1]]", "[[ ID 1 ]]"), mp1)
    assert ok1 and r1 == s1, (ok1, r1)

    # Collision avoidance when source already contains [[ID0]].
    s2 = "keep [[ID0]] and run read_csv now"
    m2, mp2 = batching.mask_identifiers(s2)
    assert "[[ID0]]" in m2 and "[[ID1]]" in m2 and mp2 == {"[[ID1]]": "read_csv"}, (m2, mp2)
    assert batching.restore_identifiers(m2, mp2) == (s2, True)

    # URLs are protected; abbreviations, versions and code blocks remain literal.
    s3 = "See https://www.treasury.gov/a_b.aspx and IRS.gov/EIN, e.g. i.i.d. v.3 Sec.2 <code>foo_bar</code>."
    m3, mp3 = batching.mask_identifiers(s3)
    assert m3 == "See [[URL0]] and [[URL1]], e.g. i.i.d. v.3 Sec.2 <code>foo_bar</code>.", m3
    assert mp3 == {"[[URL0]]": "https://www.treasury.gov/a_b.aspx", "[[URL1]]": "IRS.gov/EIN"}
    assert batching.restore_identifiers(m3, mp3) == (s3, True)

    # Unbalanced non-style tag boundary must not be collapsed.
    s4 = "Run <b>foo_</b>bar here"
    m4, mp4 = batching.mask_identifiers(s4)
    assert m4 == s4 and mp4 == {}, (m4, mp4)

    # Missing numbers: catches 2553, 6049, 22; accepts comma normalization and ordinals/URLs.
    assert batching.missing_numbers("Form 8832 or 2553", "Form 8832 或公司") == ["2553"]
    assert batching.missing_numbers("section 1.6049-5(c)(1) and 22 U.S.C. 288", "法規第 288 條") == ["6049", "22"]
    assert batching.missing_numbers("1,042 items on the 2nd run https://x.gov/9999", "1042 項，第 2 次") == []
    assert batching.missing_numbers("foo {v1} bar", "甲 {v1} 乙") == []

    # Section leak: table/short colon labels omit section in prompt; echoed heading triggers retry.
    tbl = parse(batch_prompt([(0, "For this type of account:", "table")], section="Part II. Certification"))
    pr, _ = build_prompt([tbl], None)
    assert "section" not in built_items(pr)[0], built_items(pr)
    assert batching.section_leaked("For this type of account:", "Part II. Certification", "table", "第二部分. 證明")
    assert not batching.section_leaked("Part II. Certification", "Part II. Certification", "title", "第二部分. 證明")
    assert not batching.section_leaked("For this type of account:", "Part II. Certification", "table", "適用於此類帳戶：")

    # End-to-end Coalescer retry: dropped 2553 + mangled [[ID0]] + leaked section all retry cleanly.
    seen_prompts = []

    class GuardedCall:
        def __call__(self, prompt):
            seen_prompts.append(prompt)
            items = built_items(prompt)
            out = []
            for d in items:
                if len(seen_prompts) == 1:
                    if d["id"] == 0:
                        out.append({"id": 0, "output": "執行已遺失"})  # dropped [[ID0]]
                    elif d["id"] == 1:
                        out.append({"id": 1, "output": "申報 8832"})  # dropped 2553
                    else:
                        out.append({"id": 2, "output": "第二部分. 證明"})  # leaked section
                else:
                    if "[[ID0]]" in d["text"]:
                        out.append({"id": d["id"], "output": "執行 [[ID0]] 完成"})
                    elif "2553" in d["text"]:
                        out.append({"id": d["id"], "output": "申報 8832 或 2553"})
                    else:
                        out.append({"id": d["id"], "output": "適用於此類帳戶："})
            return json.dumps(out, ensure_ascii=False), "stop"

    co = Coalescer(GuardedCall(), FakeRaw(), concurrency=2, batch_chars=100000, doc_title=None)
    p = batch_prompt([
        (0, "Run flip_patch now", "text"),
        (1, "Form 8832 or 2553", "text"),
        (2, "For this type of account:", "text"),
    ], section="Part II. Certification")
    res = json.loads(run_concurrently(co, [p])[0].result(TIMEOUT))
    assert res[0]["output"] == "執行 flip_patch 完成", res
    assert res[1]["output"] == "申報 8832 或 2553", res
    assert res[2]["output"] == "適用於此類帳戶：", res
    assert len(seen_prompts) == 2 and "2553" in seen_prompts[1] and "section" in seen_prompts[1].lower()
    print("ok test_identifier_masking_and_guards")


TESTS = [
    test_parse_real_prompts,
    test_parse_synthetic,
    test_build_prompt,
    test_space_style_runs,
    test_parse_output,
    test_coalesce_many,
    test_split_and_raw,
    test_length_finish_splits,
    test_call_exception,
    test_unknown_goes_raw,
    test_single_plain_text,
    test_concurrency_limit,
    test_formula_placeholders,
    test_cjk_style_spaces,
    test_identifier_masking_and_guards,
]


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.ERROR)
    started = time.monotonic()
    for t in TESTS:
        t0 = time.monotonic()
        t()
        print(f"ok {t.__name__} ({time.monotonic() - t0:.2f}s)")
    print(f"total {time.monotonic() - started:.2f}s")
    print(f"{len(TESTS)}/{len(TESTS)} passed")
