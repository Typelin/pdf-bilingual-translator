"""Document-wide glossary, built once per document instead of per paragraph.

The engine's own term extraction sends one request for every few paragraphs
and also picks up noise (state abbreviations, everyday words, garbled CID
text). Here the selected pages are read locally, split into a few large
chunks, and each chunk gets one request. Results are merged locally; only a
term that came back with different translations is asked about again, in one
request for all such terms. A term whose spelling has different meanings in
the paper is dropped rather than forced into one translation.

The glossary is stored per document, service and source language, so a
resumed or extended job only reads pages it has not seen.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import re
from pathlib import Path

import httpx
import pymupdf

import endpoints
from engine_patches import quota_error

logger = logging.getLogger(__name__)

GLOSSARY_TIMEOUT = 90
CHUNK_CHARS = 40000
MAX_TERMS_PER_CHUNK = 150
REFERENCE_LINE = re.compile(r"\[\d+\]|\bet al\.|\barXiv\b|\bvol\.|\bpp\.|\bdoi\b|\bProc\.|\(\d{4}\)|, \d{4}\.", re.I)
STATE_ABBR = re.compile(r"^[A-Z]{2}$")
LANG_NAMES = {"auto": "Auto-detect", "en": "English", "ja": "Japanese", "ko": "Korean",
              "zh-CN": "Simplified Chinese", "zh-TW": "Traditional Chinese",
              "de": "German", "fr": "French", "es": "Spanish"}

EXTRACT_PROMPT = """You are building a translation glossary for an academic paper that will be translated from {lang} into Traditional Chinese as used in Taiwan (zh-TW).
{title}
From the text below, list the technical terms whose translation must stay the same throughout the paper: domain-specific noun phrases, named methods, algorithms, models, datasets, metrics, and theorems.

Rules:
- Skip everyday words and generic academic nouns (for example: law, tea, model, method, result, approach, figure, table, case).
- Skip people's names, affiliations, venues, titles of cited works, variables, symbols, formulas, and garbled text.
- Use the form the paper uses, at most 6 words. List each term once.
- "tgt" is the standard Taiwan academic translation, written in Traditional Chinese characters. Keep names of models, datasets, software, and acronyms unchanged ("tgt" equal to "src") unless a well-established Chinese name exists.
- If the same spelling means different things in different parts of the text, leave it out.
- At most {limit} terms, most important first.

Output only a JSON array, no other text: [{{"src": "...", "tgt": "..."}}]

Text:
{text}
"""

RESOLVE_PROMPT = """The terms below were translated in different ways in different parts of the same academic paper{title}. For each term, decide on one Traditional Chinese (Taiwan) translation to use everywhere. If the excerpts show that the term means different things in different places, answer null so it is translated by context instead.

{items}

Output only a JSON array, no other text: [{{"src": "...", "tgt": "... or null"}}]
"""


# ---- local text --------------------------------------------------------------
def _garbled(line: str) -> bool:
    tokens = line.split()
    if len(tokens) >= 4 and sum(len(t) for t in tokens) / len(tokens) < 1.8:
        return True  # CID fonts without a ToUnicode map: " * 3 7  & R G H ["
    letters = sum(ch.isalpha() for ch in line)
    return letters < len(line) * 0.4


def page_texts(original: Path, pages: list[int]) -> dict[int, str]:
    out = {}
    with pymupdf.open(original) as doc:
        for n in pages:
            lines = [ln.strip() for ln in doc[n - 1].get_text().splitlines()]
            lines = [ln for ln in lines if len(ln) > 2 and not _garbled(ln)]
            if lines and sum(bool(REFERENCE_LINE.search(ln)) for ln in lines) > len(lines) * 0.4:
                continue  # reference list pages: titles of other papers, not this paper's terms
            out[n] = re.sub(r"-\n(?=[a-z])", "", "\n".join(lines))
    return out


def paper_title(original: Path) -> str:
    """The largest text on the first page, usually the paper title."""
    try:
        with pymupdf.open(original) as doc:
            if not len(doc):
                return ""
            spans = [s for b in doc[0].get_text("dict")["blocks"] for ln in b.get("lines", [])
                     for s in ln["spans"] if len(s["text"].strip()) > 1]
            if not spans:
                return (doc.metadata or {}).get("title", "").strip()
            top = max(s["size"] for s in spans)
            title = " ".join(s["text"].strip() for s in spans if s["size"] >= top - 0.5)
            title = re.sub(r"\s+", " ", title).strip()
            if 8 <= len(title) <= 300 and not _garbled(title):
                return title
            return (doc.metadata or {}).get("title", "").strip()
    except Exception:  # noqa: BLE001 - the title is only a hint
        return ""


def chunks(texts: dict[int, str], size: int = CHUNK_CHARS) -> list[str]:
    out, cur = [], ""
    for n in sorted(texts):
        t = texts[n]
        if cur and len(cur) + len(t) > size:
            out.append(cur)
            cur = ""
        cur += t + "\n\n"
    if cur.strip():
        out.append(cur)
    return out


# ---- service calls -----------------------------------------------------------
class Service:
    def __init__(self, base_url: str, api_key: str | None, model: str, effort: str | None, concurrency: int):
        self.base_url = base_url.rstrip("/")
        self.model = endpoints.normalize_model(base_url, model)
        self.extra = endpoints.effort_fields(base_url, effort)
        self.headers = {"User-Agent": "pdf-bilingual-translator/1.0", **endpoints.auth_headers(base_url, api_key)}
        self.concurrency = max(1, min(concurrency, 8))
        self.usage = {"total": 0, "prompt": 0, "completion": 0, "cache_hit_prompt": 0}
        self.requests = 0

    async def ask(self, client: httpx.AsyncClient, prompt: str) -> str:
        body = {"model": self.model, "messages": [{"role": "user", "content": prompt}], **self.extra}
        delay = 2.0
        for attempt in range(5):
            try:
                self.requests += 1
                resp = await client.post("/chat/completions", json=body)
            except httpx.HTTPError as exc:
                if attempt == 4:
                    raise RuntimeError(f"連不上翻譯服務（{exc.__class__.__name__}），術語表沒有建立。") from None
                await asyncio.sleep(delay)
                delay *= 2
                continue
            if resp.status_code == 200:
                data = resp.json()
                self._count(data.get("usage") or {})
                content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
                return re.sub(r"(?s)^\s*<think>.*?</think>", "", content).strip()
            try:
                payload = resp.json()
            except ValueError:
                payload = {"message": resp.text[:300]}
            if resp.status_code == 429 and (problem := quota_error(payload)):
                raise RuntimeError(problem)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                await asyncio.sleep(delay)
                delay *= 2
                continue
            from providers import _error_text, explain_http
            raise RuntimeError(explain_http(resp.status_code, _error_text(resp)))
        raise RuntimeError("翻譯服務一直沒有回應，術語表沒有建立。")

    def _count(self, u: dict) -> None:
        self.usage["prompt"] += int(u.get("prompt_tokens") or 0)
        self.usage["completion"] += int(u.get("completion_tokens") or 0)
        self.usage["total"] += int(u.get("total_tokens") or 0)
        cached = u.get("prompt_cache_hit_tokens")
        if cached is None:
            cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
        self.usage["cache_hit_prompt"] += int(cached or 0)


def _json_list(content: str) -> list:
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    start, end = s.find("["), s.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(s[start:end + 1])
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def _clean(src, tgt) -> tuple[str, str] | None:
    if not isinstance(src, str) or not isinstance(tgt, str):
        return None
    src, tgt = re.sub(r"\s+", " ", src).strip(), re.sub(r"\s+", " ", tgt).strip()
    if len(src) < 2 or len(src) > 80 or not tgt or len(tgt) > 80:
        return None
    if not any(ch.isalpha() for ch in src) or _garbled(src):
        return None
    if STATE_ABBR.match(src) and tgt.endswith("州"):
        return None
    return src, tgt


def _key(src: str) -> str:
    return src.casefold()


def _context(text: str, term: str, limit: int = 2) -> list[str]:
    out = []
    for m in re.finditer(re.escape(term), text, re.I):
        out.append(re.sub(r"\s+", " ", text[max(0, m.start() - 120):m.end() + 120]).strip())
        if len(out) >= limit:
            break
    return out


async def _build(client, service: Service, texts: dict[int, str], title: str, lang_in: str,
          known: dict[str, tuple[str, str]], on_progress=None) -> dict[str, tuple[str, str]]:
    """Return {casefolded src: (src, tgt)}; entries in known always win."""
    parts = chunks(texts)
    if not parts:
        return dict(known)
    title_line = f"Paper title: {title}\n" if title else ""
    prompts = [EXTRACT_PROMPT.format(lang=LANG_NAMES.get(lang_in, lang_in), title=title_line,
                                     limit=MAX_TERMS_PER_CHUNK, text=p) for p in parts]
    done = 0
    limit = asyncio.Semaphore(service.concurrency)
    if on_progress:
        on_progress(0, len(prompts))

    async def run(prompt: str) -> list:
        nonlocal done
        async with limit:
            result = _json_list(await service.ask(client, prompt))
            done += 1
            if on_progress:
                on_progress(done, len(prompts))
            return result

    tasks = [asyncio.create_task(run(prompt)) for prompt in prompts]
    try:
        answers = await asyncio.gather(*tasks)
    finally:
        # Also drain siblings on the first failure, before closing the HTTP pool.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    seen: dict[str, dict[str, str]] = {}  # key -> {tgt: src}
    for answer in answers:
        for item in answer:
            if not isinstance(item, dict):
                continue
            pair = _clean(item.get("src"), item.get("tgt"))
            if pair:
                seen.setdefault(_key(pair[0]), {}).setdefault(pair[1], pair[0])
    merged = dict(known)
    conflicts = {}
    for key, options in seen.items():
        if key in merged:
            continue
        if len(options) == 1:
            tgt, src = next(iter(options.items()))
            merged[key] = (src, tgt)
        else:
            conflicts[key] = options
    if conflicts:
        if on_progress:
            on_progress(0, 0)  # resolving conflicting translations
        merged.update(await _resolve(client, service, conflicts, "\n".join(texts.values()), title))
    return merged


async def _resolve(client, service: Service, conflicts: dict[str, dict[str, str]], text: str, title: str) -> dict:
    items, sources = [], {}
    for key, options in list(conflicts.items())[:200]:
        src = next(iter(options.values()))
        sources[key] = src
        lines = [f"Term: {src}", "Translations seen: " + " / ".join(options)]
        lines += [f"Excerpt: {c}" for c in _context(text, src)]
        items.append("\n".join(lines))
    prompt = RESOLVE_PROMPT.format(title=f" ({title})" if title else "", items="\n\n".join(items))
    out = {}
    for item in _json_list(await service.ask(client, prompt)):
        if not isinstance(item, dict) or not isinstance(item.get("src"), str):
            continue
        key = _key(item["src"].strip())
        if key not in sources or item.get("tgt") is None:
            continue
        pair = _clean(sources[key], item.get("tgt"))
        if pair:
            out[key] = pair
    return out


async def build(service: Service, texts, title, lang_in, known, on_progress=None):
    async with httpx.AsyncClient(base_url=service.base_url, headers=service.headers,
                                 timeout=60) as client:
        return await _build(client, service, texts, title, lang_in, known, on_progress)


# ---- storage -----------------------------------------------------------------
def store_path(doc_dir: Path, profile_id: str, lang_in: str, model: str) -> Path:
    model_id = hashlib.sha256(model.encode()).hexdigest()[:16]
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", f"{profile_id}_{lang_in}_{model_id}")
    return doc_dir / "glossary" / f"{safe}.json"


def load(path: Path) -> tuple[set[int], dict[str, tuple[str, str]], str]:
    try:
        data = json.loads(path.read_text("utf-8"))
        return (set(data.get("pages") or []), {_key(s): (s, t) for s, t in data.get("entries") or []},
                data.get("title") or "")
    except (OSError, ValueError, TypeError):
        return set(), {}, ""


def save(path: Path, pages: set[int], entries: dict[str, tuple[str, str]], title: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pages": sorted(pages), "title": title,
                               "entries": sorted(entries.values(), key=lambda e: e[0].casefold())},
                              ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path)
    csv_path = path.with_suffix(".csv")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["source", "target", "tgt_lng"])
    for src, tgt in sorted(entries.values(), key=lambda e: e[0].casefold()):
        w.writerow([src, tgt, "zh-TW"])
    csv_path.write_text(buf.getvalue(), "utf-8")
    return csv_path
