"""Full-text search inside one document, original and translation.

Each page's characters are extracted with their boxes and normalised into a
"compact" string: NFKC, case-folded, all whitespace removed, a hyphen at a line
end dropped when a letter follows on the next line. Matching on that string
ignores line breaks, column breaks, spacing between CJK and Latin text and
full-width/half-width differences, and every compact character keeps its box
so hits can be highlighted on the page.

When the exact phrase is not found, a looser pass looks for blocks that
contain every word of the query (any order), allowing one typo in longer
Latin words. Those hits are reported as approximate.
"""
from __future__ import annotations

import re
from array import array
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

MAX_HITS = 400
MAX_CACHED_CHARS = 600_000
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]")
_TERM = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]+|[^\W_]+(?:[.\-'][^\W_]+)*")
_FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "‐": "-", "‑": "-",
                       "‒": "-", "–": "-", "—": "-", "−": "-", "­": None,
                       "ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"})


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text.translate(_FOLD)).casefold()


def compact_query(q: str) -> str:
    # Hyphens count as word breaks: "key encapsulation" finds "Key-Encapsulation" and back.
    return re.sub(r"[\s\-]+", "", fold(q))


def query_gaps(q: str) -> set[int]:
    """Positions in the compact query that follow a space between two non-CJK characters."""
    gaps, n, pending = set(), 0, False
    prev = ""
    for ch in fold(q):
        if ch.isspace() or ch == "-":
            pending = bool(prev)
            continue
        if pending and not (_CJK.match(prev) or _CJK.match(ch)):
            gaps.add(n)
        pending = False
        prev = ch
        n += 1
    return gaps


@dataclass
class Block:
    start: int  # range in the page's compact string
    end: int


@dataclass
class PageIndex:
    # Flat typed arrays: about 24 bytes per character instead of ~300 for tuples.
    text: str = ""                                               # compact, folded
    boxes: array = field(default_factory=lambda: array("f"))     # x0,y0,x1,y1 per compact char, 0..1
    lines: array = field(default_factory=lambda: array("i"))     # line id per compact char
    blocks: list[Block] = field(default_factory=list)
    display: str = ""                                            # readable text for snippets
    disp_at: array = field(default_factory=lambda: array("i"))   # compact index -> display index
    gap: bytearray = field(default_factory=bytearray)            # 1: a word break precedes this char


def _index_page(page: pymupdf.Page) -> PageIndex:
    w, h = page.rect.width or 1, page.rect.height or 1
    rotation = page.rotation_matrix if page.rotation else None
    idx = PageIndex()
    out: list[str] = []
    disp: list[str] = []
    raw = page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_MEDIABOX_CLIP)
    line_id = 0
    brk = False  # a word break (space or line end) since the last kept character
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        b_start = len(out)
        brk = True
        joined = False  # previous line ended in a dropped hyphen
        for line in block.get("lines", []):
            line_id += 1
            chars = [c for span in line.get("spans", []) for c in span.get("chars", [])]
            cut = len(chars) >= 2 and chars[-1]["c"] in "-\u2010\u00ad" and chars[-2]["c"].isalpha()
            if cut:
                chars = chars[:-1]
            if not joined:
                brk = True
            # Readable snippet text: a space between lines unless CJK or a split word.
            if disp and not disp[-1].isspace() and chars and not joined \
                    and not (_CJK.match(disp[-1]) or _CJK.match(chars[0]["c"])):
                disp.append(" ")
            for c in chars:
                ch = c["c"]
                if ch.isspace():
                    brk = True
                    if disp and not disp[-1].isspace():
                        disp.append(" ")
                    continue
                x0, y0, x1, y1 = c["bbox"]
                if rotation is not None:
                    x0, y0, x1, y1 = pymupdf.Rect(c["bbox"]) * rotation
                for f in fold(ch):
                    if f.isspace() or f == "-":
                        brk = True
                        continue
                    # Breaks next to CJK text are not word boundaries (CJK has no spaces).
                    idx.gap.append(1 if brk and out and not (_CJK.match(out[-1]) or _CJK.match(f)) else 0)
                    brk = False
                    out.append(f)
                    idx.boxes.extend((x0 / w, y0 / h, x1 / w, y1 / h))
                    idx.lines.append(line_id)
                    idx.disp_at.append(len(disp))
                disp.append(ch)
            joined = cut
        if len(out) > b_start:
            idx.blocks.append(Block(b_start, len(out)))
        if disp and not disp[-1].isspace():
            disp.append(" ")
    idx.text = "".join(out)
    idx.display = "".join(disp)
    return idx


def _merge_boxes(idx: PageIndex, start: int, end: int) -> list[list[float]]:
    """One rectangle per line segment of the match, rounded for transport."""
    rects: list[list[float]] = []
    cur_line = None
    for i in range(start, end):
        x0, y0, x1, y1 = idx.boxes[i * 4:i * 4 + 4]
        if idx.lines[i] == cur_line and rects:
            r = rects[-1]
            r[0], r[1], r[2], r[3] = min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1)
        else:
            rects.append([x0, y0, x1, y1])
            cur_line = idx.lines[i]
    return [[round(v, 5) for v in r] for r in rects]


def _snippet(idx: PageIndex, spans: list[tuple[int, int]]) -> dict[str, str]:
    s0 = idx.disp_at[spans[0][0]]
    s1 = idx.disp_at[spans[0][1] - 1] + 1
    a = max(0, s0 - 36)
    b = min(len(idx.display), s1 + 60)
    pre = idx.display[a:s0].lstrip()
    post = idx.display[s1:b].rstrip()
    return {"pre": ("…" if a > 0 else "") + pre, "match": idx.display[s0:s1], "post": post + ("…" if b < len(idx.display) else "")}


def _osa(a: str, b: str, k: int) -> int:
    """Optimal string alignment distance (a swapped pair is one edit); k+1 when above k."""
    if abs(len(a) - len(b)) > k:
        return k + 1
    n, m = len(a), len(b)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        row_best = d[i][0]
        for j in range(1, m + 1):
            cost = a[i - 1] != b[j - 1]
            v = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, d[i - 2][j - 2] + 1)
            d[i][j] = v
            row_best = min(row_best, v)
        if row_best > k:
            return k + 1
    return min(d[n][m], k + 1)


class DocIndex:
    def __init__(self, path: Path, pages: set[int] | None):
        self.pages: dict[int, PageIndex] = {}
        with pymupdf.open(path) as doc:
            for pno in range(doc.page_count):
                if pages is None or pno + 1 in pages:
                    self.pages[pno + 1] = _index_page(doc[pno])
        self.chars = sum(len(p.text) for p in self.pages.values())

    @staticmethod
    def _whole(idx: PageIndex, i: int, n: int, qgaps: set[int]) -> bool:
        return all(not idx.gap[i + k] or k in qgaps for k in range(1, n))

    @staticmethod
    def _boundary(idx: PageIndex, start: int, end: int) -> bool:
        return not (
            (start and not idx.gap[start] and idx.text[start-1].isascii() and idx.text[start-1].isalnum())
            or (end < len(idx.text) and not idx.gap[end] and idx.text[end].isascii() and idx.text[end].isalnum())
        )

    def exact(self, q: str, qgaps: set[int], kind: str, out: list[dict[str, Any]], *, whole_word=False) -> None:
        for pno, idx in self.pages.items():
            start = 0
            while len(out) <= MAX_HITS:
                i = idx.text.find(q, start)
                if i < 0:
                    break
                end = i + len(q)
                if whole_word and q.isascii() and not self._boundary(idx, i, end):
                    start = i + 1
                    continue
                if not self._whole(idx, i, len(q), qgaps):
                    start = i + 1
                    continue
                out.append({"page": pno, "kind": kind, "rects": _merge_boxes(idx, i, i + len(q)),
                            "snippet": _snippet(idx, [(i, i + len(q))])})
                start = i + len(q)

    def approx(self, terms: list[str], kind: str, out: list[dict[str, Any]], *, whole_word=False) -> None:
        for pno, idx in self.pages.items():
            for blk in idx.blocks:
                if len(out) > MAX_HITS:
                    return
                text = idx.text[blk.start:blk.end]
                spans: list[tuple[int, int]] = []
                for raw in terms:
                    t = compact_query(raw)
                    tg = query_gaps(raw)
                    found = [m.start() for m in re.finditer(re.escape(t), text)
                             if self._whole(idx, blk.start + m.start(), len(t), tg)
                             and (not whole_word or not t.isascii()
                                  or self._boundary(idx, blk.start + m.start(), blk.start + m.end()))]
                    if found:
                        spans += [(blk.start + f, blk.start + f + len(t)) for f in found[:3]]
                        continue
                    letters = sum(ch.isalpha() for ch in t)
                    if t.isascii() and letters >= 5:
                        k = 2 if letters >= 9 else 1
                        hit = self._typo(text, t, k, idx if whole_word else None, blk.start)
                        if hit is not None:
                            spans.append((blk.start + hit[0], blk.start + hit[1]))
                            continue
                    spans = []
                    break
                if not spans:
                    continue
                spans.sort()
                rects = [r for s, e in spans for r in _merge_boxes(idx, s, e)]
                out.append({"page": pno, "kind": kind, "rects": rects, "snippet": _snippet(idx, spans), "approx": True})

    @staticmethod
    def _typo(text: str, term: str, k: int, idx=None, offset=0) -> tuple[int, int] | None:
        """Closest window to term within k edits; ties prefer the window nearest in length."""
        n = len(term)
        sizes = sorted({n + d for d in range(-k, k + 1) if n + d >= 3}, key=lambda z: (abs(z - n), -z))
        best: tuple[int, int, int] | None = None  # (distance, start, size)
        # One of k+1 fragments must survive k edits. Leave a character
        # between fragments so a transposition cannot damage two at once.
        limit = len(text) - n + k + 1
        if limit <= 0:
            return None
        starts = set()
        for part in range(k + 1):
            lo = part * (n + 1) // (k + 1)
            hi = (part + 1) * (n + 1) // (k + 1) - 1
            fragment = term[lo:hi]
            if not fragment:
                starts = range(limit)
                break
            pos = text.find(fragment)
            while pos >= 0:
                starts.update(range(max(0, pos - lo - k), min(limit, pos - lo + k + 1)))
                pos = text.find(fragment, pos + 1)
        for i in sorted(starts):
            start = offset + i
            for size in sizes:
                piece = text[i:i + size]
                if len(piece) < size:
                    continue
                end = start + size
                if idx and not DocIndex._boundary(idx, start, end):
                    continue
                dist = _osa(piece, term, k)
                if dist <= k and (best is None or dist < best[0]):
                    best = (dist, i, size)
                    if dist == 0:
                        return i, i + size
        return (best[1], best[1] + best[2]) if best else None


# A document glossary takes precedence. These common terms also work when
# glossary extraction is disabled. Both words must actually occur on the page.
_COMMON_PAIRS = (
    ("key", "金鑰"), ("key", "密鑰"), ("keys", "金鑰"), ("keys", "密鑰"),
    ("public key", "公鑰"), ("private key", "私鑰"), ("secret key", "秘密金鑰"),
    ("ciphertext", "密文"), ("plaintext", "明文"), ("encryption", "加密"),
    ("decryption", "解密"), ("encapsulation", "封裝"), ("algorithm", "演算法"),
    ("hash function", "雜湊函式"), ("hash function", "雜湊函數"),
    ("shared secret", "共享秘密"), ("security", "安全"), ("lattice", "晶格"),
    ("model", "模型"), ("language model", "語言模型"), ("attention", "注意力"),
    ("training", "訓練"), ("inference", "推論"), ("parameter", "參數"),
    ("abstract", "摘要"), ("references", "參考文獻"), ("introduction", "緒論"),
)


def _counterparts(query, glossary):
    word = compact_query(query)
    for pairs in (glossary, _COMMON_PAIRS):
        found = []
        for src, dst in pairs:
            if compact_query(src) == word:
                found.append(("trans", dst))
            elif compact_query(dst) == word:
                found.append(("orig", src))
        if found:
            return list(dict.fromkeys(found))[:6]
    return []


def _pair_hits(hits, indexes, counterparts):
    # Match once per occurrence. Layout mostly preserves paragraphs but not
    # English word order. Prefer the same line and column, never another page.
    by_page = {}
    for side, term in counterparts:
        matches = []
        other = compact_query(term)
        if not other:
            continue
        indexes[side].exact(other, query_gaps(term), side, matches, whole_word=True)
        for h in matches:
            by_page.setdefault((side, h["page"]), {})[tuple(h["rects"][0])] = h
    edges = []
    for i, hit in enumerate(hits):
        x, y, *_ = hit["rects"][0]
        side = "trans" if hit["kind"] == "orig" else "orig"
        for (u, v, *_), other in by_page.get((side, hit["page"]), {}).items():
            if abs(y-v) <= 0.065 and abs(x-u) <= 0.42:
                edges.append((abs(y-v) + 0.07 * abs(x-u), i, other))
    used = set()
    for _, i, other in sorted(edges, key=lambda e: e[0]):
        if "peer" not in hits[i] and id(other) not in used:
            hits[i]["peer"] = other
            used.add(id(other))


class SearchService:
    """Caches page indexes per file version; small LRU keeps memory bounded."""

    def __init__(self, capacity: int = 8):
        self._cache: OrderedDict[tuple, DocIndex] = OrderedDict()
        self._lock = threading.Lock()
        self.capacity = capacity

    def _get(self, path: Path, pages: set[int] | None) -> DocIndex:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size, tuple(sorted(pages)) if pages is not None else None)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        index = DocIndex(path, pages)
        with self._lock:
            self._cache[key] = index
            # Bounded by count and by total characters (~100 bytes each in memory).
            while len(self._cache) > 1 and (len(self._cache) > self.capacity
                                            or sum(x.chars for x in self._cache.values()) > MAX_CACHED_CHARS):
                self._cache.popitem(last=False)
        return index

    def search(self, sources: list[tuple[str, Path, set[int] | None]], query: str, glossary=()) -> dict[str, Any]:
        q = compact_query(query)
        if not q:
            return {"hits": [], "approx": False}
        indexes = [(kind, self._get(path, pages)) for kind, path, pages in sources]
        hits: list[dict[str, Any]] = []
        qgaps = query_gaps(query)
        counterparts = _counterparts(query, glossary)
        truncated = False
        for kind, idx in indexes:
            side = []
            idx.exact(q, qgaps, kind, side, whole_word=bool(counterparts))
            truncated |= len(side) > MAX_HITS
            hits.extend(side[:MAX_HITS])
        if hits and counterparts and {"orig", "trans"} <= dict(indexes).keys():
            _pair_hits(hits, dict(indexes), counterparts)
        approx = False
        if not hits:
            terms = [t for t in dict.fromkeys(_TERM.findall(fold(query)))
                     if compact_query(t) and (len(compact_query(t)) >= 2 or _CJK.match(t))]
            # A single term that is not there exactly only gets the typo pass.
            if terms:
                for kind, idx in indexes:
                    side = []
                    idx.approx(terms, kind, side, whole_word=bool(counterparts))
                    truncated |= len(side) > MAX_HITS
                    hits.extend(side[:MAX_HITS])
                approx = bool(hits)
        hits.sort(key=lambda h: (h["page"], 0 if h["kind"] == "orig" else 1, h["rects"][0][1] if h["rects"] else 0))
        return {"hits": hits, "approx": approx, "truncated": truncated}
