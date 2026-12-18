"""Merge the engine's small concurrent translation prompts into a few large requests.

BabelDOC sends every 2-4 paragraphs as its own chat request, repeating the full
instructions and glossary each time. Its worker threads call
OpenAITranslator.do_llm_translate concurrently; the Coalescer collects those
calls, rewrites them into one prompt with a single copy of the instructions,
sends it, and hands each caller the answer in the format it asked for. A
batch whose answer cannot be matched back is split in half and retried; a
single prompt that still fails goes through the original upstream path.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

TITLE_ENV = "PDF_TRANSLATOR_DOC_TITLE"
CONCURRENCY_ENV = "PDF_TRANSLATOR_CONCURRENCY"
BATCH_CHARS_ENV = "PDF_TRANSLATOR_BATCH_CHARS"
CONSISTENCY_ENV = "PDF_TRANSLATOR_CONSISTENCY_FILE"

# Source characters per request. About 1,700 English tokens in and roughly
# 2,500-3,000 tokens of Chinese JSON out, inside the 4K default output limit
# some OpenAI-compatible endpoints still apply. An answer cut off at the limit
# (finish_reason "length") is split and resent.
DEFAULT_BATCH_CHARS = 6000
WINDOW = 0.4  # seconds to wait for more prompts before sending a partial batch

BATCH_MARK = "## Here is the input:"
SINGLE_MARK = "Now translate the following text:"
TABLE_ROW = re.compile(r"^\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*$", re.M)
SECTION = re.compile(r"most recent title is:[ \t]*(\S.*)")
FIRST_TITLE = re.compile(r"First title in (?:the )?full text:[ \t]*(\S.*)")
PLAIN_LABELS = {"", "text", "plain text"}


@dataclass
class Request:
    prompt: str
    kind: str  # "batch": answer is a JSON array with ids; "single": plain text
    items: list[tuple[object, str, str]]  # (upstream id, text, layout label)
    section: str | None
    title: str | None
    glossary: list[tuple[str, str]]
    future: Future = field(default_factory=Future)

    @property
    def size(self) -> int:
        return sum(len(t) for _, t, _ in self.items)


def _glossary(head: str) -> list[tuple[str, str]]:
    rows = []
    for src, tgt in TABLE_ROW.findall(head):
        if src == "Source Term" or set(src) <= {"-", ":", " "}:
            continue
        rows.append((src, tgt))
    return rows


def parse(prompt: str) -> Request | None:
    """Recognize BabelDOC's two translation prompt shapes; anything else passes through."""
    if not isinstance(prompt, str) or "terminologist" in prompt:
        return None
    if BATCH_MARK in prompt:
        head, _, tail = prompt.partition(BATCH_MARK)
        try:
            data = json.loads(tail.strip())
        except ValueError:
            return None
        if not isinstance(data, list) or not data:
            return None
        items = []
        for d in data:
            if not isinstance(d, dict) or "id" not in d or not isinstance(d.get("input"), str):
                return None
            items.append((d["id"], d["input"], str(d.get("layout_label") or "")))
        kind = "batch"
    elif SINGLE_MARK in prompt:
        head, _, tail = prompt.partition(SINGLE_MARK)
        text = tail[2:] if tail.startswith("\n\n") else tail.lstrip("\n")
        if not text.strip():
            return None
        items = [(0, text, "")]
        kind = "single"
    else:
        return None
    section = SECTION.search(head)
    title = FIRST_TITLE.search(head)
    return Request(prompt, kind, items, section.group(1).strip() if section else None,
                   title.group(1).strip() if title else None, _glossary(head))


INSTRUCTIONS = """You are a professional translator of academic papers. Translate each item into Traditional Chinese as used in Taiwan (zh-TW).

{title}Rules:
1. Translate every item on its own. Keep the number of items and every "id" unchanged. Do not merge, split, drop, or move content between items; an item may be only part of a sentence.
2. Keep tags such as <style id='1'>...</style>, <b>, <code> and placeholders such as {{v1}}, {{name}}, %s, %d, [[...]], %%...%% exactly as written and in place. Translate readable text inside tags, except inside <code>...</code>.
3. If an item is only code, a formula, a symbol, a reference entry, or a proper name that is normally left untranslated, return it unchanged. However, translate ordinary English technical terms even when they appear alone as a single word (for example, "key" -> "金鑰", "party" -> "參與方").
4. "section" is the heading the following items belong to; "type" marks titles, captions, headers and other non-body text. Both are context only and must not appear in the output.
5. Whenever a glossary source term appears, use its target term exactly. Translate other terms naturally and keep them consistent across all items.
6. Use Taiwan terminology and full-width Chinese punctuation in Chinese sentences. Preserve English abbreviations, formulas, variables and algorithm names verbatim.
{glossary}
Output only a JSON array with one object per input item, in the same order:
[{{"id": 0, "output": "..."}}]
No other text and no code fences.

Input:
"""


_SPACE_RUN = re.compile(r"<style id='\d+'>\s+</style>")


def build_prompt(batch: list[Request], doc_title: str | None) -> tuple[str, int]:
    title = doc_title or next((r.title for r in batch if r.title), None)
    # The engine matches glossary terms as case-insensitive substrings, so
    # "IR" also arrives for "their". Keep only terms that occur as words.
    terms: dict[str, str] = {}
    for r in batch:
        for src, tgt in r.glossary:
            if src not in terms and any(_mentions(text, src) for _, text, _ in r.items):
                terms[src] = tgt
    glossary = ("\nGlossary (source => target):\n" + "\n".join(f"- {s} => {t}" for s, t in terms.items()) + "\n") if terms else ""
    items, last_section, n = [], None, 0
    for r in batch:
        for _, text, label in r.items:
            item: dict = {"id": n}
            if r.section and r.section != last_section:
                item["section"] = r.section
                last_section = r.section
            if label.lower() not in PLAIN_LABELS:
                item["type"] = label
            # A style run holding only the space between two words makes the
            # model keep that space in the Chinese output ("金鑰封裝 機制").
            item["text"] = _SPACE_RUN.sub(" ", text)
            items.append(item)
            n += 1
    head = INSTRUCTIONS.format(title=f"Paper title: {title}\n\n" if title else "", glossary=glossary)
    return head + json.dumps(items, ensure_ascii=False, indent=0), n


def parse_output(content: str, count: int) -> list[str] | None:
    s = (content or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    start, end = s.find("["), s.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(s[start:end + 1])
    except ValueError:
        return None
    out: dict[int, str] = {}
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict):
            return None
        try:
            key = int(d.get("id"))
        except (TypeError, ValueError):
            return None
        value = d.get("output", d.get("text"))
        if not isinstance(value, str):
            return None
        out[key] = value
    if set(out) != set(range(count)):
        return None
    return [out[i] for i in range(count)]


class Coalescer:
    """Collects concurrent prompts and sends them as a few large requests.

    call(prompt) -> (content, finish_reason) sends one request (with retry and
    fatal-error handling); raw(prompt) -> str is the unmodified upstream path.
    """

    def __init__(self, call, raw, concurrency: int, batch_chars: int, doc_title: str | None):
        self.call = call
        self.raw = raw
        self.batch_chars = max(1000, batch_chars)
        self.doc_title = doc_title
        self.slots = threading.BoundedSemaphore(max(1, concurrency))
        self.cond = threading.Condition()
        self.pending: list[Request] = []
        self.requests = 0
        self.misses: list[tuple[str, str]] = []
        threading.Thread(target=self._loop, name="coalescer", daemon=True).start()

    def submit(self, prompt: str) -> str:
        req = parse(prompt)
        if req is None:
            _log_request("raw", 1, None)
            return self.raw(_SPACE_RUN.sub(" ", prompt))
        with self.cond:
            self.pending.append(req)
            self.cond.notify_all()
        return req.future.result()

    def _take(self) -> list[Request]:
        with self.cond:
            while not self.pending:
                self.cond.wait()
            deadline = time.monotonic() + WINDOW
            while sum(r.size for r in self.pending) < self.batch_chars:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            batch, size = [], 0
            while self.pending and (not batch or size + self.pending[0].size <= self.batch_chars):
                r = self.pending.pop(0)
                batch.append(r)
                size += r.size
            return batch

    def _loop(self) -> None:
        while True:
            self.slots.acquire()
            try:
                batch = self._take()
            except BaseException:
                self.slots.release()
                raise
            threading.Thread(target=self._run, args=(batch,), daemon=True).start()

    def _run(self, batch: list[Request]) -> None:
        try:
            self._send(batch)
        except BaseException as exc:  # never leave a caller waiting
            for r in batch:
                if not r.future.done():
                    r.future.set_exception(exc)
        finally:
            self.slots.release()

    def _send(self, batch: list[Request]) -> None:
        prompt, count = build_prompt(batch, self.doc_title)
        try:
            self.requests += 1
            content, finish = self.call(prompt)
            _log_request("merged", count, finish)
        except Exception as exc:
            for r in batch:
                r.future.set_exception(exc)
            return
        outs = None if finish == "length" else parse_output(content, count)
        if outs is None:
            logger.warning("batch of %d prompts could not be matched back (finish=%s); splitting",
                           len(batch), finish)
            if len(batch) > 1:
                mid = len(batch) // 2
                self._send(batch[:mid])
                self._send(batch[mid:])
                return
            r = batch[0]
            try:
                _log_request("raw", len(r.items), None)
                r.future.set_result(self.raw(_SPACE_RUN.sub(" ", r.prompt)))
            except Exception as exc:
                r.future.set_exception(exc)
            return
        i = 0
        for r in batch:
            texts = outs[i:i + len(r.items)]
            i += len(r.items)
            self._check_terms(r, texts)
            if r.kind == "single":
                r.future.set_result(texts[0])
            else:
                r.future.set_result(json.dumps(
                    [{"id": key, "output": t} for (key, _, _), t in zip(r.items, texts)],
                    ensure_ascii=False))

    def _check_terms(self, r: Request, texts: list[str]) -> None:
        """Local consistency check: a glossary term in the source should appear in the output."""
        found = []
        for (_, text, _), out in zip(r.items, texts):
            for src, tgt in r.glossary:
                if tgt and tgt != src and tgt not in out and _mentions(text, src):
                    found.append((src, tgt))
        if not found:
            return
        self.misses.extend(found)
        path = os.environ.get(CONSISTENCY_ENV)
        if path:
            try:
                with open(path, "a", encoding="utf-8") as f:
                    for src, tgt in found:
                        f.write(json.dumps({"src": src, "tgt": tgt}, ensure_ascii=False) + "\n")
            except OSError:
                pass


def _mentions(text: str, term: str) -> bool:
    """Whole-word match; terms with capitals (IR, DROP, ToM) must match case too."""
    flags = 0 if any(ch.isupper() for ch in term) else re.I
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, flags) is not None


def _log_request(kind: str, items: int, finish) -> None:
    """One line per request sent, next to the job folder, so a run can be counted."""
    path = os.environ.get(CONSISTENCY_ENV)
    if not path:
        return
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(path)), "requests.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time(), 1), "kind": kind, "items": items, "finish": finish}) + "\n")
    except OSError:
        pass


def settings_from_env() -> tuple[int, int, str | None]:
    def number(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name) or default)
        except ValueError:
            return default
    return (number(CONCURRENCY_ENV, 8), number(BATCH_CHARS_ENV, DEFAULT_BATCH_CHARS),
            os.environ.get(TITLE_ENV) or None)
