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

import fixes
import word_boundaries
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass, field, replace

logger = logging.getLogger(__name__)

TITLE_ENV = "PDF_TRANSLATOR_DOC_TITLE"
CONCURRENCY_ENV = "PDF_TRANSLATOR_CONCURRENCY"
BATCH_CHARS_ENV = "PDF_TRANSLATOR_BATCH_CHARS"
CONSISTENCY_ENV = "PDF_TRANSLATOR_CONSISTENCY_FILE"
MODE_ENV = "PDF_TRANSLATOR_ZH_MODE"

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
# BabelDOC replaces each inline formula with {v<n>} and puts the formula back
# by that number; a placeholder lost, or moved into another item, loses or
# misplaces the formula.
PLACEHOLDER = re.compile(r"\{v\d+\}")
# Initial request plus this many resends for an item whose formulas changed.
PLACEHOLDER_RETRIES = 2
PLACEHOLDER_ATTEMPTS = PLACEHOLDER_RETRIES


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
1. Translate every item on its own. Keep the number of items and every "id" unchanged. Do not merge, split, drop, or move content between items; an item may be only part of a sentence. A heading or caption item is structurally separate from the following body item: never append body words to it or prepend them to the body.
2. Keep tags such as <style id='1'>...</style>, <b>, <code> and placeholders such as {{v1}}, {{name}}, %s, %d, [[...]], %%...%% exactly as written and in place. Translate readable text inside tags, except inside <code>...</code>. Each numbered formula placeholder must occur exactly as many times as in its input item: never repeat a placeholder to restate a formula in parentheses, and never merge or omit two different placeholders. Preserve every Arabic number (e.g. 22, 2553, 6049) verbatim without dropping or altering digits. Do NOT translate, split, add spaces inside, or rewrite code identifiers or [[ID0]], [[ID1]], ... tokens: keep every letter, dot, underscore and hyphen unchanged.
3. If an item is only code, a formula, a symbol, a reference entry, or a proper name that is normally left untranslated, return it unchanged. However, translate ordinary English technical terms even when they appear alone as a single word (for example, "key" -> "金鑰", "party" -> "參與方").
4. "section" is the heading the following items belong to; "type" marks titles, captions, headers and other non-body text. Both are context only and must not appear in the output. If an item has a non-body type, preserve its own boundary and do not combine it with adjacent items.
5. Whenever a glossary source term appears, use its target term exactly. Translate other terms naturally and keep them consistent across all items.
6. Use Taiwan terminology and full-width Chinese punctuation in Chinese sentences. Preserve English abbreviations, formulas, variables and algorithm names verbatim.
{glossary}
Output only a JSON array with one object per input item, in the same order:
[{{"id": 0, "output": "..."}}]
No other text and no code fences.

Input:
"""


_SPACE_RUN = re.compile(r"<style id='\d+'>\s+</style>")
_MARKUP_OR_SPACE = re.compile(r"(<[^>]+>|\s+|\S)", re.S)
_TAG_ONLY_SPACE = re.compile(r"<style\b[^>]*>\s+</style\s*>", re.I)
_OPENERS = "（〔［｛「『《〈【“‘"
_CLOSERS = "，。、；：？！）〕］｝」』》〉】”’"


def _no_space(left: str, right: str) -> bool:
    """Whether a gap between two visible characters is spurious in zh-TW text."""
    if right in _CLOSERS or left in _OPENERS:
        return True
    return bool(_CJK_RANGE.match(left) and _CJK_RANGE.match(right))


_CJK_RANGE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff01-\uff60]")


_ANY_TAG = re.compile(r"</?([^\s>/=]+)(?:\s[^>]*)?>")
_SAFE_TAGS = {"style", "b", "i", "u", "code", "sup", "sub", "br", "em", "strong"}


_STYLE_OPEN_WS = re.compile(r"(<style)[\s\xa0\u2002-\u200b\u3000]+(id\s*=)", re.I)
_MARKUP_TAG_SPLIT = re.compile(r"(<[^>]+>)")
_LONG_URL = re.compile(r"((?:https?://|www\.)?(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(/[^\s<>\"'`]+)", re.I)
_URL_SEP = re.compile(r"([/\-?&=#_])(?!$)")
_URL_CONT = re.compile(r"^[\w./?%#&+~=_:-]+")


def soft_break_urls(text: str) -> str:
    """Insert zero-width break points inside long inline URLs outside markup.

    Keeping URLs unpinned lets them flow inline with the surrounding Chinese
    prose at uniform font size instead of forcing the preceding text into a
    narrow leftover width (which shrank the CJK font and opened wide gaps).
    The scheme (`https://`) stays intact; breaks are only allowed after path
    and query separators (`/`, `-`, `?`, `&`, `=`, `#`, `_`).
    """
    plain = _MARKUP_TAG_SPLIT.sub("", text or "")
    if not plain or not ("http" in plain.lower() or re.search(r"\bwww\.[A-Za-z0-9-]+\.[A-Za-z]{2,}/", plain, re.I) or re.search(r"\b[A-Za-z0-9-]{3,}\.(?:com|org|gov|edu|net|int|mil)/", plain, re.I)):
        return text
    parts = _MARKUP_TAG_SPLIT.split(text)
    in_code = False
    in_url = False
    pending_host = ""
    out = []
    for part in parts:
        if not part:
            continue
        if part.startswith("<"):
            low = part.lower()
            if low.startswith("<code"):
                in_code = True
            elif low.startswith("</code"):
                in_code = False
            out.append(part)
            continue
        if in_code:
            out.append(part)
            in_url = False
            pending_host = ""
            continue
        if pending_host and re.match(r"\.[A-Za-z]{2,}/", part, re.I):
            in_url = True
            pending_host = ""
        elif re.fullmatch(r"[A-Za-z0-9-]{1,30}", part) and not in_url:
            pending_host = (pending_host + part)[-30:]
        elif part.startswith(".") and pending_host:
            pending_host += part
        elif not in_url:
            pending_host = ""
        if in_url:
            m = _URL_CONT.match(part)
            if m:
                seg = m.group(0)
                rest = part[len(seg):]
                seg_brk = _URL_SEP.sub("\\1\u200b", seg)
                in_url = (not rest) and seg.endswith(("/", "-", "?", "&", "=", "#", "_"))
                part = seg_brk + rest
            else:
                in_url = False
        url_hit = None
        def _rep(m: re.Match) -> str:
            nonlocal url_hit
            url_hit = m.end()
            return m.group(1) + _URL_SEP.sub("\\1\u200b", m.group(2))
        new_part = _LONG_URL.sub(_rep, part)
        if url_hit is not None and url_hit == len(part):
            in_url = True
        out.append(new_part)
    return "".join(out)


def strip_unknown_tags(source: str, output: str) -> str:
    """Remove invented markup tags (e.g. `<全形>類型</全形>`) that were not in source.

    Preserves all text inside the tag and keeps every tag name that appeared in
    the source item or belongs to the small standard inline whitelist. Also
    normalizes non-ASCII whitespace inside `<style id=...>` so the engine parses
    and strips it cleanly instead of leaking literal tags into the PDF.
    """
    if not output or "<" not in output:
        return output
    output = _STYLE_OPEN_WS.sub(r"\1 \2", output)
    allowed = {m.group(1).lower() for m in _ANY_TAG.finditer(source or "")} | _SAFE_TAGS

    def _keep(m: re.Match) -> str:
        name = m.group(1)
        return m.group(0) if name.lower() in allowed else ""

    return _ANY_TAG.sub(_keep, output)


_STYLE_SPAN = re.compile(r"(<style\b[^>]*>)(.*?)(</style\s*>)", re.I | re.S)


def unwrap_style_placeholders(source: str, output: str) -> str:
    """Move formula placeholders out of <style> tags when source kept them outside.

    BabelDOC can silently drop `{vN}` when the LLM moves it inside a `<style>`
    span that originally wrapped prose (e.g. `<style id='22'>{v21}</style>`).
    """
    if not output or "{v" not in output or "<style" not in output.lower():
        return output
    in_style: set[str] = set()
    for m in _STYLE_SPAN.finditer(source or ""):
        in_style.update(PLACEHOLDER.findall(m.group(2)))

    def _fix(m: re.Match) -> str:
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        found = PLACEHOLDER.findall(body)
        if not found or all(tok in in_style for tok in found):
            return m.group(0)
        parts: list[str] = []
        pos = 0
        for pm in PLACEHOLDER.finditer(body):
            tok = pm.group(0)
            if tok in in_style:
                continue
            before = body[pos:pm.start()]
            if before:
                parts.append(f"{open_tag}{before}{close_tag}")
            parts.append(tok)
            pos = pm.end()
        tail = body[pos:]
        if tail:
            parts.append(f"{open_tag}{tail}{close_tag}")
        return "".join(parts)

    return _STYLE_SPAN.sub(_fix, output)


_DUP_CIT_PUNCT = re.compile(r"(\[\s*\d+(?:\s*[,;–—-]+\s*\d+)*\s*\],)((?:\s|<[^>]+>)*)[，、]+")
_DUP_PH_PUNCT = re.compile(r"(\{v\d+\})((?:\s|<[^>]+>)*)[，、]{2,}")
_LATIN_APOSTROPHE = re.compile(r"(?<=[A-Za-z])\u2019(?=[A-Za-z])")
_CAPTION_DOT_CJK = re.compile(
    r"^((?:<[^>]+>|\s)*(?:表|圖)[\s\xa0]*\d+(?:\.\d+)*\.)((?:</[^>]+>)*(?:<[^>]+>)*)([\u3400-\u9fff])"
)
_CAPTION_FULL_STOP = re.compile(
    r"^((?:<[^>]+>|\s)*(?:表|圖)[\s\xa0]*\d+(?:\.\d+)*)。((?:</?[^>]+>)*)\s*(?=\S)"
)
_CODE_SPAN = re.compile(r"(<code\b[^>]*>.*?</code>)", re.I | re.S)


def clean_output_punctuation(source: str, output: str) -> str:
    """Fix duplicate comma/pause marks after citations and add caption spacing.

    - Keeps source citation punctuation such as `[1],` without appending a
      second CJK comma/enumeration comma (`[1], 、` or `[1], ，`).
    - Ensures one space between a leading figure/table label period and CJK
      text (`表 1.使用` -> `表 1. 使用`, `圖 2.說明` -> `圖 2. 說明`), also
      when the model wrote a full stop there (`表 1。使用`).
    - Leaves `<code>...</code>`, URLs, decimals, and inline numbers untouched.
    """
    if not output:
        return output
    chunks = _CODE_SPAN.split(output) if "<code" in output.lower() else [output]
    for idx in range(0, len(chunks), 2):
        seg = chunks[idx]
        if not seg:
            continue
        # The Chinese font sets a curly apostrophe one em wide: `Noah’ s`.
        seg = _LATIN_APOSTROPHE.sub("'", seg)
        seg = _DUP_CIT_PUNCT.sub(r"\1\2", seg)
        seg = _DUP_PH_PUNCT.sub(r"\1\2，", seg)
        if idx == 0:
            seg = _CAPTION_FULL_STOP.sub(r"\1.\2 ", seg)
            seg = _CAPTION_DOT_CJK.sub(r"\1\2 \3", seg)
        chunks[idx] = seg
    return "".join(chunks)


def tighten_cjk_spaces(text: str) -> str:
    """Drop model-inserted spaces between Chinese words and around CJK punctuation.

    BabelDOC wraps each source word in its own style tag. After translation the
    model often leaves a literal space between those tags, which becomes a
    visible gap between every Chinese word (and before full-width punctuation).
    Only whitespace that is not part of a tag is considered. A gap between
    two CJK characters, after an opening mark or before a closing mark is
    removed; spaces around Latin words, formulas and placeholders are kept.
    """
    if not text or "<" not in text:
        return text
    # A model may wrap an original inter-word space in its own style tag.
    text = _TAG_ONLY_SPACE.sub(" ", text)
    tokens = _MARKUP_OR_SPACE.findall(text)
    out = []
    last = None
    for i, tok in enumerate(tokens):
        if tok.isspace():
            nxt = None
            for later in tokens[i + 1:]:
                if later.startswith("<") or later.isspace():
                    continue
                nxt = later[0]
                break
            if last is not None and nxt is not None and _no_space(last, nxt):
                continue
            out.append(" ")
            continue
        out.append(tok)
        if not tok.startswith("<"):
            last = tok[-1]
    return "".join(out)


def build_prompt(batch: list[Request], doc_title: str | None, strict: bool = False,
                 retry_note: str | None = None,
                 masks: list[dict[str, str]] | None = None,
                 suppress_section: set[int] | None = None) -> tuple[str, int]:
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
            low_label = label.lower()
            plain = _MARKUP_TAG_SPLIT.sub("", text or "").strip()
            skip_sec = (
                (suppress_section is not None and n in suppress_section)
                or low_label in _NO_SECTION_LABELS
                or (len(plain) <= 45 and plain.endswith(":"))
            )
            if r.section and r.section != last_section and not skip_sec:
                item["section"] = r.section
                last_section = r.section
            if low_label not in PLAIN_LABELS:
                item["type"] = label
            # A style run holding only the space between two words makes the
            # model keep that space in the Chinese output ("金鑰封裝 機制").
            if low_label in PLAIN_LABELS:
                text = word_boundaries.repair_sentences(word_boundaries.repair(text))
            elif low_label == 'title':
                text = word_boundaries.repair_title(text)
            cleaned = _SPACE_RUN.sub(" ", text)
            if masks is not None:
                cleaned, mapping = mask_identifiers(cleaned)
                masks.append(mapping)
            item["text"] = cleaned
            items.append(item)
            n += 1
    head = INSTRUCTIONS.format(title=f"Paper title: {title}\n\n" if title else "", glossary=glossary)
    zh_mode = os.environ.get(MODE_ENV, "").strip()
    if zh_mode in ("zh-mixed", "zh-hans"):
        marker = "Input:\n"
        note = (
            "CHINESE SOURCE MODE (mixed Traditional/Simplified): Preserve existing Traditional Chinese wording and "
            "sentence structure as-is; only convert stray Simplified characters and Mainland terms to standard Taiwan "
            "Traditional Chinese (zh-TW).\n\n"
            if zh_mode == "zh-mixed"
            else "CHINESE SOURCE MODE (Simplified to Traditional): Convert Simplified Chinese characters and Mainland "
                 "terminology to standard Taiwan Traditional Chinese (zh-TW), preserving sentence structure, facts, "
                 "and punctuation accurately.\n\n"
        )
        head = head[: -len(marker)] + note + marker
    if strict:
        marker = "Input:\n"
        reminder = (retry_note or (
            "RETRY CHECK: Your previous reply changed, repeated or dropped a formula placeholder. "
            "For every item below, each placeholder must appear exactly as many times as in that item's input. "
            "Do not repeat a placeholder in a parenthetical explanation."
        )) + "\n\n"
        head = head[: -len(marker)] + reminder + marker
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
        key = d.get('id')
        if isinstance(key, str) and re.fullmatch(r'0|[1-9][0-9]{0,8}', key):
            key = int(key)
        if type(key) is not int or key in out:
            return None
        value = d.get("output", d.get("text"))
        if not isinstance(value, str):
            return None
        out[key] = value
    if set(out) != set(range(count)):
        return None
    return [out[i] for i in range(count)]


_SLOT_TOKEN = re.compile(r"(\{v\d+\}|<style id=(?:'\d+'|\"\d+\")>|</style>)")


def _formula_parts(source: str) -> list[str] | None:
    """Even slots are prose; odd slots are immutable original markup or math."""
    parts = _SLOT_TOKEN.split(source)
    seen = set()
    opened = False
    for i in range(1, len(parts), 2):
        token = parts[i]
        if token.startswith('{'):
            continue
        if re.search(r'[A-Za-z]$', parts[i-1]) and re.match(r'[A-Za-z]', parts[i+1]):
            return None  # a tag inside a word or identifier
        if token == '</style>':
            if not opened:
                return None
            opened = False
        else:
            number = re.search(r'\d+', token).group()
            if opened or number in seen:
                return None
            seen.add(number)
            opened = True
    if opened or any(re.search(r'[<>{}]', s) for s in parts[::2]):
        return None
    return parts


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

    def _send(self, batch: list[Request], attempt: int = 0, accepted=None,
              retry_reasons: dict | None = None) -> None:
        # The provider sees dense ids for the remaining items only. Retain the
        # caller's original order, ids and future across retries and splits.
        if accepted is None:
            accepted = {}
        pending = batch if not accepted else [
            replace(r, items=[item for j, item in enumerate(r.items) if (r.future, j) not in accepted])
            for r in batch]
        masks: list[dict[str, str]] = []
        suppress_sec: set[int] = set()
        if retry_reasons:
            idx_map = 0
            for r in pending:
                for j in range(len(r.items)):
                    if "section" in retry_reasons.get((r.future, j), ()):
                        suppress_sec.add(idx_map)
                    idx_map += 1
        retry_note = None
        if attempt > 0 and retry_reasons:
            parts = []
            if any("placeholder" in rs for rs in retry_reasons.values()):
                parts.append("keep every {vN} formula placeholder exactly as many times as in its input")
            if any("id" in rs for rs in retry_reasons.values()):
                parts.append("keep every [[ID0]], [[ID1]], [[URL0]], ... identifier/URL token verbatim with no spaces or edits")
            miss_nums = sorted({m for rs in retry_reasons.values() for m in rs.get("numbers", ())})
            if miss_nums:
                parts.append("preserve every Arabic number verbatim (missing: " + ", ".join(miss_nums[:12]) + ")")
            if any("section" in rs for rs in retry_reasons.values()):
                parts.append("do NOT output section heading context as the translation of an item")
            if parts:
                retry_note = "RETRY CHECK: Your previous reply had validation errors. Fix all of the following: " + "; ".join(parts) + "."
        prompt, count = build_prompt(pending, self.doc_title, strict=attempt > 0,
                                     retry_note=retry_note, masks=masks, suppress_section=suppress_sec)
        try:
            self.requests += 1
            content, finish = self.call(prompt)
            _log_request("merged", count, finish)
        except Exception as exc:
            for r in batch:
                r.future.set_exception(exc)
            return
        outs = None if finish == "length" else parse_output(content, count)
        if outs is not None:
            if fixes.on("tighten"):
                outs = [tighten_cjk_spaces(out) for out in outs]
        check = fixes.on('placeholder')
        if outs is None:
            logger.warning("batch of %d prompts could not be matched back (finish=%s); splitting",
                           len(batch), finish)
            if len(batch) > 1:
                mid = len(batch) // 2
                self._send(batch[:mid], attempt, accepted, retry_reasons)
                self._send(batch[mid:], attempt, accepted, retry_reasons)
                return
            r = batch[0]
            if not (check and (attempt or any(PLACEHOLDER.search(t) for _, t, _ in r.items))):
                try:
                    _log_request("raw", len(r.items), None)
                    r.future.set_result(self.raw(_SPACE_RUN.sub(" ", r.prompt)))
                except Exception as exc:
                    r.future.set_exception(exc)
                return
            # An unparsed raw response would bypass formula validation.
            outs = [None] * count
        # Pair each raw output with its identifier mask before validation/unmasking.
        restored_outs: list[str | None] = []
        id_ok: list[bool] = []
        for out, mapping in zip(outs, masks):
            if out is None:
                restored_outs.append(None)
                id_ok.append(not mapping)
            else:
                fixed, ok = restore_identifiers(out, mapping)
                restored_outs.append(fixed)
                id_ok.append(ok)
        replies = iter(zip(restored_outs, id_ok))
        again: list[Request] = []
        next_reasons: dict = dict(retry_reasons or {})
        for r in batch:
            pairs = [((accepted[r.future, j], True) if (r.future, j) in accepted else next(replies))
                     for j in range(len(r.items))]
            pairs = [(restore_model_spacing(source, out) if out else out, ok)
                     for (_, source, _), (out, ok) in zip(r.items, pairs)]
            if attempt < PLACEHOLDER_ATTEMPTS:
                item_reasons: list[dict] = []
                for (_, text, label), (out, ok_id) in zip(r.items, pairs):
                    rs: dict = {}
                    if out is None:
                        if check:
                            rs["placeholder"] = True
                    else:
                        if check and not placeholders_match(text, out):
                            rs["placeholder"] = True
                        if not ok_id:
                            rs["id"] = True
                        miss = missing_numbers(text, out)
                        if miss:
                            rs["numbers"] = miss
                        if section_leaked(text, r.section, label, out):
                            rs["section"] = True
                    item_reasons.append(rs)
                if any(item_reasons):
                    for j, ((_, text, _), (out, _), rs) in enumerate(zip(r.items, pairs, item_reasons)):
                        if out is not None and not rs:
                            accepted[r.future, j] = out
                            next_reasons.pop((r.future, j), None)
                        else:
                            next_reasons[(r.future, j)] = rs
                    again.append(r)
                    continue
            settled = []
            for j, ((key, source, _), (out, ok_id)) in enumerate(zip(r.items, pairs)):
                if out is None and not PLACEHOLDER.search(source):
                    r.future.set_exception(ValueError('unmatched translation response'))
                    break
                out = strip_unknown_tags(source, out or '')
                out = unwrap_style_placeholders(source, out)
                out = clean_output_punctuation(source, out)
                out = soft_break_urls(out)
                if not ok_id:
                    logger.warning("item %s: code identifier token lost after %d attempts; left untranslated",
                                   key, attempt + 1)
                    settled.append(source)
                    continue
                miss = missing_numbers(source, out)
                if miss:
                    logger.warning("item %s: numbers %s still missing after %d attempts; keeping best reply",
                                   key, miss, attempt + 1)
                if not check and not placeholders_match(source, out):
                    logger.warning("item %s: formula placeholders differ; accepted (check off)", key)
                if not check or placeholders_match(source, out):
                    settled.append(out)
                    continue
                try:
                    recovered = self._translate_between_formulas(r, source)
                except Exception as exc:
                    # The optional request belongs only to this caller. Other
                    # completed items in the merged response remain valid.
                    r.future.set_exception(exc)
                    break
                if recovered is not None:
                    settled.append(recovered)
                    continue
                # A formula was repeated, dropped or moved to another item
                # and resending did not fix it. Guessing a position could
                # silently put a formula in the wrong part of a sentence, so
                # keep this item's source text: every formula stays in its
                # true place and nothing is presented as a finished
                # translation with an invented layout.
                logger.warning("item %s: formula placeholders differ after %d attempts; left untranslated",
                               key, attempt + 1)
                settled.append(source)
            if r.future.done():
                continue
            self._check_terms(r, settled)
            texts = settled
            if r.kind == "single":
                r.future.set_result(texts[0])
            else:
                r.future.set_result(json.dumps(
                    [{"id": key, "output": t} for (key, _, _), t in zip(r.items, texts)],
                    ensure_ascii=False))
        if again:
            logger.warning("%d prompts failed validation guards; resending (attempt %d)",
                           len(again), attempt + 2)
            self._send(again, attempt + 1, accepted, next_reasons)

    def _translate_between_formulas(self, request, source):
        """Keep math in immutable slots. Only send the intervening prose.

        This last attempt is bounded and never re-enters the batching queue.
        Untranslatable symbols, whitespace and markup are not rebuilt by guessing.
        """
        if not PLACEHOLDER.search(source):
            return None
        # Use the same whitespace-only style normalization as build_prompt.
        # Otherwise each word can become its own translation request item.
        parts = _formula_parts(_SPACE_RUN.sub(' ', source))
        if not parts:
            return None
        prose = ' '.join(parts[::2])
        if (not re.search(r'[A-Za-z][a-z]{3,}', prose)
                or re.search(r'://|[\r\n`_]|\b\w+\([\x22\x27]|\)\s*:|:=|=>|::|\b(?:def|fn|class)\s+\w+', prose)):
            return None
        slots = [i for i in range(0, len(parts), 2) if re.search(r'[A-Za-z]{2,}', parts[i])]
        if not slots or len(slots) > 48:
            return None
        items = [(j, parts[i].strip(), 'text') for j, i in enumerate(slots)]
        req = Request('', 'batch', items, request.section, request.title, request.glossary)
        prompt, count = build_prompt([req], self.doc_title)
        prompt = prompt.replace('Input:\n', 'These consecutive fragments have immutable equations between them. '
                                'Translate only the fragments, preserving punctuation. Do not insert variables, '
                                'join fragments or invent explanations.\n\nInput:\n', 1)
        self.requests += 1
        content, finish = self.call(prompt)
        _log_request('formula-slots', count, finish)
        outs = None if finish == 'length' else parse_output(content, count)
        if not outs:
            return None
        for i, out in zip(slots, outs):
            raw, out = parts[i], out.strip()
            if (not out or re.search(r'[<>{}\r\n]', out)
                    or len(out) > 3*len(raw)+8 or re.findall(r'\d+', raw) != re.findall(r'\d+', out)):
                return None
            parts[i] = raw[:len(raw)-len(raw.lstrip())] + out + raw[len(raw.rstrip()):]
        result = ''.join(parts)
        if (PLACEHOLDER.findall(result) != PLACEHOLDER.findall(source)
                or not re.search(r'[\u3400-\u9fff]', result)):
            return None
        if fixes.on('tighten'):
            result = tighten_cjk_spaces(result)
        return soft_break_urls(result)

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


_NO_SECTION_LABELS = {
    "table", "table_body", "table_caption", "table_footnote",
    "figure", "figure_caption", "header", "footer",
    "page_header", "page_footer", "abandon", "formula",
}
_URL_SPAN_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>\"'`]+|\b[A-Za-z0-9-]{2,}\.(?:com|org|gov|edu|net|int|mil|io|ai)/[^\s<>\"'`]*",
    re.I,
)
_ABBREV_DOT = {
    "e.g", "i.e", "i.i.d", "w.r.t", "s.t", "a.m", "p.m", "u.s", "u.k",
    "et.al", "ph.d", "b.s", "m.s", "v.s", "u.s.c", "c.f.r", "p.l",
}
_URL_TLDS = {"com", "org", "gov", "edu", "net", "int", "mil", "io", "ai", "aspx", "htm", "html", "pdf", "xml", "php"}
_PROSE_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "for", "nor", "of", "to", "in", "on", "at", "by",
    "with", "from", "that", "this", "these", "those", "is", "are", "was", "were", "be", "been",
    "as", "if", "it", "its", "we", "our", "not", "can", "may", "has", "have", "had", "into",
}
_ID_CAND_RE = re.compile(
    r"(?<![A-Za-z0-9_@/-])("
    r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z][A-Za-z0-9-]*)*_[A-Za-z0-9_.-]*[A-Za-z0-9]"
    r"|[A-Za-z0-9]+_[A-Za-z0-9_]*[A-Za-z][A-Za-z0-9_]*"
    r"|[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_]*)+"
    r")(?![A-Za-z0-9_/-])"
)
# Matches identifiers whose underscore/operator was tokenized into {vN} by BabelDOC
# (e.g., igl.slim{v9}precompute, slim{v10}solve, flip{v11}patch, 2d{v13}simple).
# Prefix must be >=2 chars so single-letter prefixes like C{v8} (C++) are left outside.
_PH_JOIN_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_@/-])("
    r"(?:[A-Za-z][A-Za-z0-9_-]*\.)?[A-Za-z0-9][A-Za-z0-9_-]+"
    r"(?:\{v\d+\}[A-Za-z0-9][A-Za-z0-9_-]*)+"
    r")(?![A-Za-z0-9_/-])"
)
_ID_TOKEN_SPACE = re.compile(r"\[\[\s*(ID|URL)\s*(\d+)\s*\]\]")
_TAG_NAME_RE = re.compile(r"<(/?)style\b[^>]*>", re.I)
_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(\d{1,3}(?:,\d{3})+|\d{2,})(?!(?:st|nd|rd|th)\b|[A-Za-z0-9_])", re.I)
_SECTION_KW_RE = re.compile(r"^(part|section|chapter)\b", re.I)
_ZH_SECTION_OUT_RE = re.compile(r"^\s*第\s*(?:[IVXLCDM]+|[一二三四五六七八九十百\d]+)\s*(部分|節|章)")


def _balanced_style_tags(snippet: str, prefix: str) -> bool:
    """True when replacing `snippet` with a plain token keeps <style> tags balanced."""
    outer_depth = 0
    for m in _TAG_NAME_RE.finditer(prefix):
        outer_depth += -1 if m.group(1) else 1
    depth = 0
    min_depth = 0
    for m in _TAG_NAME_RE.finditer(snippet):
        depth += -1 if m.group(1) else 1
        if depth < min_depth:
            min_depth = depth
    return depth == 0 and outer_depth + min_depth >= 0


def _edge_tags_for_token(raw_slice: str, key: str) -> tuple[str, str] | None:
    """Build a tag-balanced replacement when an identifier crosses <style> tags.

    Unmatched opening <style> tags inside `raw_slice` are moved after `key` and
    unmatched closing </style> tags are moved before `key`, while `mapping[key]`
    still stores the exact `raw_slice` for verbatim restoration.
    """
    if "<" not in raw_slice:
        return key, raw_slice
    if re.search(r"<(?!/?style\b)", raw_slice, re.I):
        return None
    opens: list[str] = []
    close_before = 0
    for m in _TAG_NAME_RE.finditer(raw_slice):
        if m.group(1):
            if opens:
                opens.pop()
            else:
                close_before += 1
        else:
            opens.append(m.group(0))
    return ("</style>" * close_before) + key + "".join(opens), raw_slice


def _is_ph_joined_identifier(tok: str) -> bool:
    parts = [p for p in re.split(r"\{v\d+\}", tok) if p]
    if len(parts) < 2:
        return False
    # Dotted prefix (e.g., igl.slim{v9}precompute) is unambiguously code.
    if "." in tok:
        return True
    # When source PDF underscore evidence is available, only mask non-dotted
    # `{vN}`-joined tokens whose adjacent parts actually appeared joined by `_`
    # in the source document (prevents masking prose like `residual{v23}still`).
    ev = word_boundaries.has_underscore_pair(parts[0], parts[1])
    if ev is not None:
        return all(word_boundaries.has_underscore_pair(a, b) is True for a, b in zip(parts, parts[1:]))
    # Require both sides to look like identifier tokens (not bare stopword prose or all-digits).
    if any(p.lower() in _PROSE_STOPWORDS for p in parts):
        return False
    if not all(re.search(r"[A-Za-z]", p) and len(p) >= 2 for p in parts):
        return False
    # Skip prose-sized capitalized words joined solely by an operator/symbol unless
    # the suffix starts lowercase or contains digits/underscores (camel/snake/indexed id).
    if len(parts) == 2 and parts[0][:1].isupper() and parts[0][1:].islower() and parts[1][:1].isupper() and parts[1][1:].islower():
        return False
    return True


def _is_code_identifier(tok: str) -> bool:
    if "_" in tok:
        return True
    parts = tok.split(".")
    if len(parts) < 2:
        return False
    low = tok.lower()
    if low in _ABBREV_DOT or parts[-1].lower() in _URL_TLDS:
        return False
    if all(len(p) == 1 for p in parts):
        return False
    # Skip initials/section references like "Sec.2" or "v.3".
    if all(p.isdigit() for p in parts[1:]):
        return False
    return True


def mask_identifiers(text: str) -> tuple[str, dict[str, str]]:
    """Replace URLs, code identifiers, and {vN}-joined identifiers with reversible tokens.

    Preserves exact <style> markup balance on replacement and restores the exact
    original slice (including internal tags and {vN} placeholders) verbatim.
    """
    if not text or ("_" not in text and "." not in text and "{v" not in text and "http" not in text.lower() and "www." not in text.lower()):
        return text, {}
    plain_chars: list[str] = []
    pos_map: list[tuple[int, int]] = []
    protected: list[bool] = []
    in_code = False
    offset = 0
    for part in _MARKUP_TAG_SPLIT.split(text):
        if not part:
            continue
        if part.startswith("<"):
            low = part.lower()
            if low.startswith("<code"):
                in_code = True
            elif low.startswith("</code"):
                in_code = False
            offset += len(part)
            continue
        for i, ch in enumerate(part):
            plain_chars.append(ch)
            pos_map.append((offset + i, offset + i + 1))
            protected.append(in_code)
        offset += len(part)
    plain = "".join(plain_chars)
    candidates: list[tuple[int, int, str]] = []
    occupied = [False] * len(plain)

    def _claim(s: int, e: int, prefix: str) -> None:
        if any(protected[i] or occupied[i] for i in range(s, e)):
            return
        candidates.append((s, e, prefix))
        for i in range(s, e):
            occupied[i] = True

    # 1. URLs (strip trailing sentence punctuation so prose periods stay outside).
    for m in _URL_SPAN_RE.finditer(plain):
        s, e = m.start(), m.end()
        while e > s and plain[e - 1] in ".,;:!?)":
            if plain[e - 1] == ")" and plain[s:e].count("(") >= plain[s:e].count(")"):
                break
            e -= 1
        if e - s >= 6:
            _claim(s, e, "URL")
    # 2. Identifiers whose underscore/delimiter was split into {vN} by BabelDOC.
    if "{v" in plain:
        for m in _PH_JOIN_ID_RE.finditer(plain):
            tok = m.group(1)
            # If preceded by a single uppercase letter + {vN} (e.g. "C{v8}igl.slim{v9}precompute"),
            # start after the first {vN} so the C++ operator stays separate from the identifier.
            s, e = m.start(1), m.end(1)
            head_m = re.match(r"^([A-Za-z]\{v\d+\})", tok)
            if head_m:
                s += head_m.end(1)
                tok = plain[s:e]
            if _is_ph_joined_identifier(tok):
                _claim(s, e, "ID")
    # Protect remaining {vN} placeholders from _ID_CAND_RE.
    for m in PLACEHOLDER.finditer(plain):
        for i in range(m.start(), m.end()):
            protected[i] = True
    # 3. Standard underscore/dotted code identifiers.
    for m in _ID_CAND_RE.finditer(plain):
        tok = m.group(1)
        if not _is_code_identifier(tok):
            continue
        _claim(m.start(1), m.end(1), "ID")
    if not candidates:
        return text, {}
    candidates.sort(key=lambda c: c[0])
    repls: list[tuple[int, int, str]] = []
    mapping: dict[str, str] = {}
    used = {"ID": 0, "URL": 0}
    for s, e, kind in candidates:
        raw_start = pos_map[s][0]
        raw_end = pos_map[e - 1][1]
        # Absorb immediately adjacent matching edge <style>/</style> tags so
        # masked tokens stay balanced without duplicating tags on restore.
        while True:
            raw_slice = text[raw_start:raw_end]
            opens_bal: list[str] = []
            unmatched_close = 0
            for tm in _TAG_NAME_RE.finditer(raw_slice):
                if tm.group(1):
                    if opens_bal:
                        opens_bal.pop()
                    else:
                        unmatched_close += 1
                else:
                    opens_bal.append(tm.group(0))
            grew = False
            if opens_bal and text[raw_end:].lower().startswith("</style>"):
                raw_end += len("</style>")
                grew = True
            elif unmatched_close:
                m_pre = re.search(r"<style\b[^>]*>$", text[:raw_start], re.I)
                if m_pre:
                    raw_start = m_pre.start()
                    grew = True
            if not grew:
                break
        raw_slice = text[raw_start:raw_end]
        key = f"[[{kind}{used[kind]}]]"
        while key in text or key in mapping:
            used[kind] += 1
            key = f"[[{kind}{used[kind]}]]"
        used[kind] += 1
        packed = _edge_tags_for_token(raw_slice, key)
        if packed is None:
            continue
        replacement, orig = packed
        mapping[key] = orig
        repls.append((raw_start, raw_end, replacement))
    if not repls:
        return text, {}
    out = []
    at = 0
    for s, e, rep in repls:
        out.append(text[at:s])
        out.append(rep)
        at = e
    out.append(text[at:])
    return "".join(out), mapping


def restore_identifiers(output: str, mapping: dict[str, str]) -> tuple[str, bool]:
    """Restore [[IDn]] and [[URLn]] placeholders back to their exact original source slices."""
    if not mapping:
        return output, True
    def _norm(m: re.Match) -> str:
        k = f"[[{m.group(1)}{m.group(2)}]]"
        return k if k in mapping else m.group(0)
    out = _ID_TOKEN_SPACE.sub(_norm, output or "")
    ok = True
    for key, raw_slice in mapping.items():
        if key not in out:
            ok = False
            continue
        # If mask_identifiers moved unmatched edge <style> tags outside key,
        # remove those moved copies when restoring raw_slice verbatim.
        if "<" in raw_slice:
            opens: list[str] = []
            close_before = 0
            for tm in _TAG_NAME_RE.finditer(raw_slice):
                if tm.group(1):
                    if opens:
                        opens.pop()
                    else:
                        close_before += 1
                else:
                    opens.append(tm.group(0))
            if close_before:
                pat = r"(?:</style>){1," + str(close_before) + r"}" + re.escape(key)
                out = re.sub(pat, key, out, count=1, flags=re.I)
            if opens:
                suf = "".join(opens)
                out = out.replace(key + suf, key, 1)
        out = out.replace(key, raw_slice)
    return out, ok


def restore_model_spacing(source: str, output: str) -> str:
    """Separate a model number and size only when the source proves the split."""
    if not re.search(r"\d{2,}(?:\.\d+)?[A-Z]", output):
        return output
    plain = _MARKUP_TAG_SPLIT.sub("", source).replace("‑", "-").replace("‐", "-")
    plain = word_boundaries.repair(plain)
    choices = {}
    for name, size in word_boundaries.MODEL_SIZE.findall(plain):
        joined = name + size
        if joined in plain:
            continue
        choices.setdefault(joined, set()).add(len(name))
    for joined, offsets in choices.items():
        if len(offsets) != 1:
            continue
        cut = next(iter(offsets))
        token = re.escape(joined).replace(r"\-", "[-‑‐]")
        output = re.sub(r"(?<![A-Za-z0-9_./-])" + token + r"(?![A-Za-z0-9_/])",
                        lambda m: m[0][:cut] + " " + m[0][cut:], output)
    return output


def missing_numbers(source: str, output: str) -> list[str]:
    """Return multi-digit Arabic numbers present in source prose but absent in output."""
    if not source:
        return []
    def _strip_noise(s: str) -> str:
        s = _MARKUP_TAG_SPLIT.sub("", s or "")
        s = PLACEHOLDER.sub(" ", s)
        s = _ID_TOKEN_SPACE.sub(" ", s)
        s = _URL_SPAN_RE.sub(" ", s)
        return s.replace("\u00a0", " ").replace("\u2011", "-")
    src_plain = _strip_noise(source)
    out_norm = _strip_noise(output).replace(",", "")
    miss = []
    seen = set()
    for m in _NUM_TOKEN_RE.finditer(src_plain):
        raw = m.group(1).replace(",", "")
        if len(raw) < 2 or raw in seen:
            continue
        seen.add(raw)
        if not re.search(r"(?<!\d)" + re.escape(raw) + r"(?!\d)", out_norm):
            miss.append(raw)
    return miss


def section_leaked(source: str, section: str | None, label: str, output: str) -> bool:
    """Detect when a short item falsely echoes its section heading context."""
    if not section or not output:
        return False
    m_sec = _SECTION_KW_RE.match(section.strip())
    if not m_sec:
        return False
    plain_src = _MARKUP_TAG_SPLIT.sub("", source or "").strip()
    if len(plain_src) > 80:
        return False
    if re.search(r"\b(?:part|section|chapter)\b", plain_src, re.I):
        return False
    plain_out = _MARKUP_TAG_SPLIT.sub("", output or "").strip()
    return bool(_ZH_SECTION_OUT_RE.match(plain_out))


def _mentions(text: str, term: str) -> bool:
    """Whole-word match; terms with capitals (IR, DROP, ToM) must match case too."""
    flags = 0 if any(ch.isupper() for ch in term) else re.I
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, flags) is not None


def placeholders_match(source: str, output: str) -> bool:
    """Every source formula placeholder appears once per occurrence, none extra.

    Word order may differ: Chinese often moves a formula with its phrase, so
    the same placeholders in another order are accepted. Multiplicity is not
    optional; a duplicated or dropped formula is a translation error.
    """
    return Counter(PLACEHOLDER.findall(source)) == Counter(PLACEHOLDER.findall(output))


def repair_placeholders(source: str, output: str) -> str:
    """Last resort after a resend still returned the wrong placeholders.

    Keep the first correct occurrence of each formula, remove foreign and
    surplus copies, and put any formula the answer omitted at the end so no
    glyph is silently lost. Order of the kept placeholders is left alone.
    """
    own_counts = Counter(PLACEHOLDER.findall(source))
    if own_counts == Counter(PLACEHOLDER.findall(output)):
        return output
    remaining = Counter(own_counts)

    def keep(match):
        value = match.group(0)
        if remaining[value] > 0:
            remaining[value] -= 1
            return value
        return ""

    out = PLACEHOLDER.sub(keep, output)
    missing = list(remaining.elements())
    if missing:
        out = out.rstrip() + " " + " ".join(missing)
    return out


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
