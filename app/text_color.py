"""Keep the source document's blue links on the right translated words.

BabelDOC marks coloured source runs with rich-text style tags, but language
model translations reorder those tags together with words. A blue style for
"7.2" can end up on the translated word for "check", while a blue API name
loses its colour except for an underscore. The engine then paints glyphs from
the shuffled tag ids.

The source colours are the authority for hyperlinked identifiers. This pass
normalises blue glyph paint on the engine's mono output:

* translated CJK text and lone connectors (``_``, punctuation) are not blue;
* an already-blue run is kept only when it is one of the source's blue terms
  (or a short reference such as a footnote digit);
* preserved technical identifiers and dotted section/equation numbers that
  occur in the translation are painted blue; ordinary prose stays black.

Blue is only ever applied to glyphs whose text matches a blue term from the
source page, never to an arbitrary fragment chosen by a model.
"""

from __future__ import annotations

import logging
import math
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import pymupdf

logger = logging.getLogger(__name__)

# BabelDOC lays out every translated glyph as an independent q ... BT ... ET Q
# block. The prefix before BT holds the fill colour (or is empty for black).
_GLYPH_BLOCK = re.compile(
    rb"q(?P<pre>[^Q]*?)BT\s*/(?P<font>[^\s]+)\s+(?P<size>[\d.]+)\s+Tf\s+"
    rb"(?P<body>.*?)\s*ET\s*Q\b",
    re.S,
)
_BLUE_RGB = re.compile(rb"(?<![\d.])0(?:\.0+)?\s+0(?:\.0+)?\s+1(?:\.0+)?\s+rg\b")
_BLOCK_POS = re.compile(rb"([-\d.]+)\s+([-\d.]+)\s+TD\b")
_HYPHENS = str.maketrans({
    "\u00ad": "", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
    "\u2014": "-", "\u2212": "-", "\u2043": "-", "\ufe63": "-", "\uff0d": "-",
})
_WORD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _blue(span) -> bool:
    color = span.get("color")
    if not color or len(color) < 3:
        return False
    r, g, b = (float(v) for v in color[:3])
    return b > 0.5 and r < 0.3 and g < 0.5


def _norm(text: str) -> str:
    return text.translate(_HYPHENS)


def _glyphs(page):
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3:
            continue
        blue = _blue(span)
        font = span.get("font")
        size = float(span.get("size") or 0.0)
        for code, _gid, origin, box in span["chars"]:
            if not 0 <= code <= 0x10FFFF:
                code = 0xFFFD
            out.append({"char": chr(code), "x": float(origin[0]), "y": float(origin[1]),
                        "right": float(box[2]), "box": tuple(float(v) for v in box),
                        "size": size, "font": font, "blue": blue})
    return out


@dataclass
class _Occ:
    text: str
    blue: bool
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool
    block: pymupdf.Rect | None
    link: pymupdf.Rect | None

    @property
    def x_mid(self) -> float:
        return (self.x0 + self.x1) * 0.5

    @property
    def y_mid(self) -> float:
        return (self.y0 + self.y1) * 0.5


def _contains(rect: pymupdf.Rect, x: float, y: float, pad: float = 0.0) -> bool:
    return rect.x0 - pad <= x <= rect.x1 + pad and rect.y0 - pad <= y <= rect.y1 + pad


def _block_rects(page) -> list[pymupdf.Rect]:
    out = []
    for b in page.get_text("dict").get("blocks", []):
        if b.get("type") == 0 and b.get("bbox"):
            r = pymupdf.Rect(b["bbox"])
            if not r.is_empty:
                out.append(r)
    return out


def _link_rects(page) -> list[pymupdf.Rect]:
    out = []
    pw, ph = page.rect.width, page.rect.height
    for lk in page.get_links():
        fr = lk.get("from")
        if fr is None:
            continue
        r = pymupdf.Rect(fr)
        if r.is_empty or (r.width >= 0.9 * pw and r.height >= 0.9 * ph):
            continue
        out.append(r)
    return out


def _find_rect(rects: list[pymupdf.Rect], x: float, y: float, pad: float = 2.0) -> tuple[int, pymupdf.Rect | None]:
    best_i, best_r, best_area = -1, None, 1e18
    for i, r in enumerate(rects):
        if _contains(r, x, y, pad=pad):
            area = r.get_area()
            if area < best_area:
                best_i, best_r, best_area = i, r, area
    return best_i, best_r


def _make_occ(text: str, blue: bool, chars: list[dict], blocks: list[pymupdf.Rect],
              links: list[pymupdf.Rect]) -> _Occ:
    x0 = min(g["box"][0] for g in chars)
    y0 = min(g["box"][1] for g in chars)
    x1 = max(g["box"][2] for g in chars)
    y1 = max(g["box"][3] for g in chars)
    sizes = sorted(g["size"] for g in chars)
    size = sizes[len(sizes) // 2] if sizes else 0.0
    bold = any("bold" in (g["font"] or "").lower() for g in chars)
    xm, ym = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    _, blk = _find_rect(blocks, xm, ym, pad=3.0)
    _, lnk = _find_rect(links, xm, ym, pad=2.0)
    return _Occ(text, blue, x0, y0, x1, y1, size, bold, blk, lnk)


def _group_blue_glyphs(glyphs: list[dict]) -> list[list[dict]]:
    """Group blue non-space glyphs into touching horizontal runs across font switches."""
    blue_g = [g for g in glyphs if g["blue"] and not g["char"].isspace()]
    n = len(blue_g)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        a, b = find(i), find(j)
        if a != b:
            parent[b] = a

    for i in range(n):
        a = blue_g[i]
        best, best_gap = None, 1e9
        for j in range(n):
            if i == j:
                continue
            b = blue_g[j]
            if b["right"] > a["x"] + 0.7 or b["x"] >= a["x"]:
                continue
            size = max(a["size"], b["size"])
            if abs(a["y"] - b["y"]) > 0.95 * size:
                continue
            gap = a["x"] - b["right"]
            if gap <= max(0.7, 0.16 * size) and gap < best_gap:
                best, best_gap = j, gap
        if best is not None:
            union(i, best)
    groups: dict[int, list[dict]] = {}
    for i, g in enumerate(blue_g):
        groups.setdefault(find(i), []).append(g)
    out = []
    for group in groups.values():
        group.sort(key=lambda g: g["x"])
        out.append(group)
    return out


def _source_phrases(page):
    """Blue source terms as strings, joining different fonts along one line."""
    phrases = []
    for group in _group_blue_glyphs(_glyphs(page)):
        text = _norm("".join(g["char"] for g in group)).strip()
        if text:
            phrases.append(text)
    return phrases


def _block_streams(glyphs: list[dict], blocks: list[pymupdf.Rect]):
    """Split visible glyphs by enclosing text block so phrase scans stay local."""
    buckets: dict[int, list[int]] = {}
    for i, g in enumerate(glyphs):
        if g["char"] == "\x00":
            continue
        bx0, by0, bx1, by1 = g["box"]
        bi, _ = _find_rect(blocks, (bx0 + bx1) * 0.5, (by0 + by1) * 0.5, pad=3.0)
        buckets.setdefault(bi, []).append(i)
    streams = []
    for indices in buckets.values():
        norm_chars, owner = [], []
        for i in indices:
            for ch in _norm(glyphs[i]["char"]):
                if ch == "\ufffd":
                    ch = "\x00"
                norm_chars.append(ch)
                owner.append(i)
        streams.append(("".join(norm_chars), owner))
    return streams


def _target_streams(glyphs: list[dict], tgt_blocks: list[pymupdf.Rect],
                    src_blocks: list[pymupdf.Rect]):
    """Group target glyphs by target block, merging fragments in the same source block.

    Keeping each target block intact prevents a horizontally shifted token (e.g.
    "2.12") from being split across a tight source block edge, while merging
    adjacent wrapped target blocks inside one source paragraph keeps wrapped
    hyperlinks intact without crossing into neighboring headings or columns.
    """
    tgt_to_src: dict[int, int] = {}
    for ti, r in enumerate(tgt_blocks):
        xm, ym = (r.x0 + r.x1) * 0.5, (r.y0 + r.y1) * 0.5
        si, _ = _find_rect(src_blocks, xm, ym, pad=3.0)
        tgt_to_src[ti] = si
    buckets: dict[tuple[str, int], list[int]] = {}
    for i, g in enumerate(glyphs):
        if g["char"] == "\x00":
            continue
        bx0, by0, bx1, by1 = g["box"]
        ti, _ = _find_rect(tgt_blocks, (bx0 + bx1) * 0.5, (by0 + by1) * 0.5, pad=3.0)
        si = tgt_to_src.get(ti, -1) if ti >= 0 else -1
        key = ("src", si) if si >= 0 else ("tgt", ti)
        buckets.setdefault(key, []).append(i)
    streams = []
    for key, indices in buckets.items():
        norm_chars, owner = [], []
        for i in indices:
            for ch in _norm(glyphs[i]["char"]):
                if ch == "\ufffd":
                    ch = "\x00"
                norm_chars.append(ch)
                owner.append(i)
        streams.append((key, "".join(norm_chars), owner))
    return streams


def _word_ok(text: str, phrase: str, at: int, end: int) -> bool:
    before = text[at - 1] if at else ""
    after = text[end] if end < len(text) else ""
    return ((not before or before not in _WORD or phrase[0] not in _WORD)
            and (not after or after not in _WORD or phrase[-1] not in _WORD))


def _source_occurrences(source_page, src_blocks: list[pymupdf.Rect],
                        src_links: list[pymupdf.Rect]) -> dict[str, list[_Occ]]:
    """Collect both blue and non-blue source occurrences for every blue phrase."""
    src_glyphs = _glyphs(source_page)
    occs: dict[str, list[_Occ]] = {}
    for group in _group_blue_glyphs(src_glyphs):
        text = _norm("".join(g["char"] for g in group)).strip()
        if text:
            occs.setdefault(text, []).append(_make_occ(text, True, group, src_blocks, src_links))
    if not occs:
        return occs
    phrases = sorted(occs.keys(), key=len, reverse=True)
    for text, owner in _block_streams(src_glyphs, src_blocks):
        for phrase in phrases:
            start = 0
            while True:
                at = text.find(phrase, start)
                if at < 0:
                    break
                end = at + len(phrase)
                if _word_ok(text, phrase, at, end):
                    seen: dict[int, None] = {}
                    for pos in range(at, end):
                        seen[owner[pos]] = None
                    chars = [src_glyphs[idx] for idx in seen]
                    non_space = [g for g in chars if not g["char"].isspace()]
                    if non_space and all(not g["blue"] for g in non_space):
                        occs[phrase].append(_make_occ(phrase, False, chars, src_blocks, src_links))
                start = at + 1
    return occs


def _blue_components(glyphs):
    """Indices of currently blue glyphs, grouped into touching visual runs."""
    indices = [i for i, g in enumerate(glyphs) if g["blue"] and g["char"].strip()]
    n = len(indices)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        a, b = find(i), find(j)
        if a != b:
            parent[b] = a

    for a_i in range(n):
        a = glyphs[indices[a_i]]
        for b_i in range(n):
            if a_i == b_i:
                continue
            b = glyphs[indices[b_i]]
            if b["right"] > a["x"] + 0.7 or b["x"] >= a["x"]:
                continue
            size = max(a["size"], b["size"])
            if abs(a["y"] - b["y"]) > 0.9 * size:
                continue
            if a["x"] - b["right"] <= max(0.8, 0.25 * size):
                union(a_i, b_i)
    groups = {}
    for k, original_index in enumerate(indices):
        groups.setdefault(find(k), []).append(original_index)
    return list(groups.values())


def _should_add(phrase: str) -> bool:
    if len(phrase) < 2:
        return False
    if any("a" <= ch.lower() <= "z" for ch in phrase):
        return True
    # Section / equation references such as 7.2, 4.2.1, 2.13. Single numbers
    # are too ambiguous to colour by global search unless the engine kept them.
    return bool(re.fullmatch(r"\d+(?:\.\d+)+", phrase))


def _match_cost(tgt: _Occ, src: _Occ, page_w: float) -> tuple[float, bool, bool, float, float]:
    """Return (cost, same_block, same_link, dy, size_ratio) for a target/source pair."""
    dy = abs(tgt.y_mid - src.y_mid)
    dx = abs(tgt.x_mid - src.x_mid)
    ratio = max(tgt.size, src.size) / max(0.5, min(tgt.size, src.size))
    same_block = bool(src.block is not None and _contains(src.block, tgt.x_mid, tgt.y_mid, pad=4.0))
    if not same_block and src.block is not None and tgt.block is not None:
        inter = src.block & tgt.block
        if not inter.is_empty:
            small = min(src.block.get_area(), tgt.block.get_area())
            same_block = small > 0 and inter.get_area() >= 0.4 * small
    same_link = bool(src.link is not None and _contains(src.link, tgt.x_mid, tgt.y_mid, pad=3.0))
    page_mid = page_w * 0.5
    # Only apply the column penalty across different blocks; inside one
    # full-width block, horizontal zh-TW reflow commonly crosses page center.
    same_col = same_block or (src.x_mid < page_mid) == (tgt.x_mid < page_mid) or dx < 80.0
    bold_pen = 0.0 if tgt.bold == src.bold else 18.0
    cost = (
        dy * 2.0
        + dx * 0.15
        + abs(math.log(max(ratio, 1.0))) * 140.0
        + bold_pen
        + (0.0 if same_block else 40.0)
        + (0.0 if same_col else 80.0)
        - (35.0 if same_link else 0.0)
    )
    return cost, same_block, same_link, dy, ratio


def _match_is_blue(tgt: _Occ, candidates: list[_Occ], page_w: float, orig_blue: bool,
                   require_local: bool) -> bool:
    """Decide whether `tgt` matches a blue or non-blue source occurrence locally."""
    if not candidates:
        return False
    scored = [(src, *_match_cost(tgt, src, page_w)) for src in candidates]
    best_blue = min((x for x in scored if x[0].blue), key=lambda x: x[1], default=None)
    if best_blue is None:
        return False
    best_black = min((x for x in scored if not x[0].blue), key=lambda x: x[1], default=None)
    if best_black is not None:
        # When both opposite-color candidates sit inside the same local block
        # with nearly equal cost (e.g. reordered inline duplicates), keep the
        # engine's original hint; otherwise trust the closer source occurrence.
        if (abs(best_blue[1] - best_black[1]) <= 10.0
                and best_blue[2] and best_black[2]
                and best_blue[4] <= 14.0 and best_black[4] <= 14.0):
            return orig_blue
        if best_black[1] < best_blue[1]:
            return False
    if require_local:
        _src, _cost, same_block, same_link, dy, ratio = best_blue
        max_dy = max(45.0, 4.0 * max(tgt.size, _src.size))
        if not (same_link or (same_block and dy <= max_dy) or (dy <= 36.0 and ratio <= 1.25)):
            return False
    return True


_CITATION = re.compile(
    r"(?<![A-Za-z])(?P<label>Algorithm|Figure|Fig\.?|Table|Equation|Eq\.?|Section|Sec\.?|演算法|圖|表|方程式)"
    r"\s*(?P<number>[0-9]{1,4})(?![a-z0-9_]|\.\d)", re.I)
_ZH_SECTION = re.compile(r"第\s*(?P<number>[0-9]{1,4})\s*節(?![a-z0-9_]|\.\d)")
_STEP_PAIR_EN = re.compile(
    r"(?<![A-Za-z])steps?\s+(?P<a>[0-9]{1,3})\s+(?:and|or|,)\s+(?P<b>[0-9]{1,3})(?![a-z0-9_]|\.\d)", re.I)
_STEP_PAIR_ZH = re.compile(
    r"步驟\s*(?P<a>[0-9]{1,3})\s*(?:與|和|及|或|、)\s*(?P<b>[0-9]{1,3})(?![a-z0-9_]|\.\d)")
_LABELS = {"algorithm": "演算法", "figure": "圖", "fig": "圖", "table": "表",
           "equation": "方程式", "eq": "方程式", "section": "節", "sec": "節"}


def _numbered_refs(glyphs):
    text = "".join(g["char"] for g in glyphs)
    groups = {}
    for m in _CITATION.finditer(text):
        label = m["label"].lower().rstrip(".")
        indices = range(*m.span("number"))
        g = glyphs[indices[0]]
        if abs(glyphs[m.start()]["y"] - g["y"]) > 2 * g["size"]:
            continue
        key = (_LABELS.get(label, label), m["number"])
        groups.setdefault(key, []).append((indices, g))
    for m in _ZH_SECTION.finditer(text):
        indices = range(*m.span("number"))
        g = glyphs[indices[0]]
        if abs(glyphs[m.start()]["y"] - g["y"]) > 2 * g["size"]:
            continue
        groups.setdefault(("節", m["number"]), []).append((indices, g))
    for pat in (_STEP_PAIR_EN, _STEP_PAIR_ZH):
        for m in pat.finditer(text):
            ids = list(range(*m.span("a"))) + list(range(*m.span("b")))
            g = glyphs[ids[0]]
            if abs(glyphs[m.start()]["y"] - g["y"]) > 2 * g["size"] or abs(glyphs[ids[-1]]["y"] - g["y"]) > 2 * g["size"]:
                continue
            groups.setdefault(("步驟對", m["a"], m["b"]), []).append((ids, g))
    return groups


def _recover_numbered_refs(source, target, desired):
    refs = _numbered_refs(source)
    for key, occurrences in _numbered_refs(target).items():
        candidates = refs.get(key, ())
        if len(candidates) != len(occurrences):
            continue
        for (ids, src), (positions, dst) in zip(candidates, occurrences):
            if not all(source[i]["blue"] for i in ids):
                continue
            if (abs(src["y"] - dst["y"]) > 3 * src["size"]
                    or not .70 <= dst["size"] / max(.1, src["size"]) <= 1.30):
                continue
            for i in positions:
                desired[i] = True


def _desired_blue(source_page, target_page):
    glyphs = _glyphs(target_page)
    src_blocks = _block_rects(source_page)
    src_links = _link_rects(source_page)
    tgt_blocks = _block_rects(target_page)
    page_w = float(source_page.rect.width or target_page.rect.width or 612.0)
    occs_by_phrase = _source_occurrences(source_page, src_blocks, src_links)
    desired = [False] * len(glyphs)
    if not occs_by_phrase:
        return desired

    # Keep existing blue only when the engine preserved a source term AND the
    # local source occurrence at that position/size/block/link is actually blue.
    for component in _blue_components(glyphs):
        chars = sorted((glyphs[i] for i in component), key=lambda g: g["x"])
        text = _norm("".join(g["char"] for g in chars)).strip()
        if not text or text not in occs_by_phrase:
            continue
        if any("\u2e80" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in text):
            continue
        tgt = _make_occ(text, True, chars, tgt_blocks, src_links)
        if _match_is_blue(tgt, occs_by_phrase[text], page_w, orig_blue=True, require_local=False):
            for i in component:
                desired[i] = True

    # Recover blue technical names and dotted references locally (never global
    # same-string colouring across headings, captions, formula or table numbers).
    phrases = sorted((p for p in occs_by_phrase if _should_add(p)), key=len, reverse=True)
    for key, text, owner in _target_streams(glyphs, tgt_blocks, src_blocks):
        claimed = [False] * len(text)
        src_blk = src_blocks[key[1]] if key[0] == "src" and 0 <= key[1] < len(src_blocks) else None
        for phrase in phrases:
            cands = occs_by_phrase[phrase]
            hits = []
            start = 0
            while True:
                at = text.find(phrase, start)
                if at < 0:
                    break
                end = at + len(phrase)
                if not any(claimed[at:end]) and _word_ok(text, phrase, at, end):
                    hits.append((at, end))
                start = at + 1
            if not hits:
                continue
            # If one source block contains mixed-color occurrences of `phrase`
            # and the target paragraph preserves the exact same count (e.g.
            # prose "NTT" [black], ref "NTT" [blue], formula "NTT" [blue]),
            # pair them 1-to-1 in reading order so horizontal reflow cannot
            # collapse both blue hits onto the nearby black one.
            paired_colors: list[bool] | None = None
            if src_blk is not None:
                blk_cands = [s for s in cands if s.block == src_blk]
                if (len(blk_cands) == len(hits)
                        and any(s.blue for s in blk_cands)
                        and any(not s.blue for s in blk_cands)):
                    blk_cands.sort(key=lambda s: (round(s.y_mid / max(4.0, s.size * 0.5)), s.x_mid))
                    paired_colors = [s.blue for s in blk_cands]
            for h_idx, (at, end) in enumerate(hits):
                if paired_colors is not None:
                    want = paired_colors[h_idx]
                else:
                    seen: dict[int, None] = {}
                    for pos in range(at, end):
                        seen[owner[pos]] = None
                    chars = [glyphs[idx] for idx in seen]
                    orig_blue = any(g["blue"] for g in chars if not g["char"].isspace())
                    tgt = _make_occ(phrase, orig_blue, chars, tgt_blocks, src_links)
                    want = _match_is_blue(tgt, cands, page_w, orig_blue=orig_blue, require_local=True)
                if want:
                    for pos in range(at, end):
                        desired[owner[pos]] = True
                        claimed[pos] = True
                elif any(not s.blue for s in cands):
                    # Mark matched non-blue occurrence claimed so a shorter
                    # sub-phrase cannot colour part of it blue.
                    for pos in range(at, end):
                        claimed[pos] = True
    _recover_numbered_refs(_glyphs(source_page), glyphs, desired)
    return desired


def _block_flags(page, streams: list[bytes], desired: list[bool]) -> list[bool]:
    """Map per-character colour wishes to physical glyph blocks.

    BabelDOC emits paint blocks in extracted glyph order. Some shaped glyphs
    export more than one trace character at the same origin (for example "ti"
    aliases); those copies share one paint block and are consumed together.
    Reported origins of Times spaces/math symbols can differ slightly from
    their paint position, so the block-to-trace mapping is sequential rather
    than a coordinate equality check.
    """
    glyphs = _glyphs(page)
    flags, at = [], 0
    for data in streams:
        for _ in _GLYPH_BLOCK.finditer(data):
            if at >= len(glyphs):
                raise ValueError("more paint blocks than extracted glyphs")
            first = glyphs[at]
            want = desired[at]
            at += 1
            # Zero-width combining marks are separate paint blocks even when
            # they share their base origin; never merge those into a neighbour.
            mark = bool(first["char"]) and unicodedata.category(first["char"])[0] == "M"
            while not mark and at < len(glyphs):
                g = glyphs[at]
                if abs(g["x"] - first["x"]) > 0.04 or abs(g["y"] - first["y"]) > 0.04:
                    break
                if g["char"] and unicodedata.category(g["char"])[0] == "M":
                    break
                want |= desired[at]
                at += 1
            flags.append(want)
    if at != len(glyphs):
        raise ValueError("extracted text has glyphs without a paint block")
    return flags


def _paint(data: bytes, desired: list[bool]) -> tuple[bytes, int]:
    matches = list(_GLYPH_BLOCK.finditer(data))
    if len(matches) != len(desired):
        raise ValueError(f"glyph blocks differ: stream {len(matches)} expected {len(desired)}")
    out, pos, changed = [], 0, 0
    for m, want_blue in zip(matches, desired):
        pre = m.group("pre")
        is_blue = bool(_BLUE_RGB.search(pre))
        if want_blue == is_blue:
            continue
        new_pre = b" 0 0 1 rg " if want_blue else b" 0 g "
        out.append(data[pos:m.start("pre")])
        out.append(new_pre)
        pos = m.end("pre")
        changed += 1
    if not changed:
        return data, 0
    out.append(data[pos:])
    return b"".join(out), changed


def _fix_page(doc, page, source_page):
    desired = _desired_blue(source_page, page)
    refs = page.get_contents()
    if not refs:
        return 0
    streams = [doc.xref_stream(x) or b"" for x in refs]
    flags = _block_flags(page, streams, desired)
    changed, at = 0, 0
    for ref, data in zip(refs, streams):
        count = len(_GLYPH_BLOCK.findall(data))
        updated, edits = _paint(data, flags[at:at + count])
        at += count
        if edits:
            doc.update_stream(ref, updated)
            changed += edits
    return changed


def fix_file(path, source_path, *, indices=None) -> int:
    """Correct blue link glyphs in a translated mono PDF; return edited glyphs."""
    try:
        src = pymupdf.open(str(source_path))
    except Exception:
        logger.debug("colour source unavailable", exc_info=True)
        return 0
    changed = 0
    tmp = None
    try:
        doc = pymupdf.open(str(path))
        try:
            for number in (range(doc.page_count) if indices is None else indices):
                if number >= src.page_count:
                    break
                try:
                    changed += _fix_page(doc, doc[number], src[number])
                except Exception:
                    logger.debug("page %d: colour pass skipped", number + 1, exc_info=True)
            if changed:
                handle, tmp = tempfile.mkstemp(suffix=".pdf", prefix="colours-", dir=str(Path(path).parent))
                os.close(handle)
                try:
                    doc.save(tmp, garbage=0, deflate=True)
                except BaseException:
                    Path(tmp).unlink(missing_ok=True)
                    tmp = None
                    raise
        finally:
            doc.close()
        if tmp is not None:
            os.replace(tmp, path)
    except Exception:
        logger.debug("colour pass failed", exc_info=True)
        return 0
    finally:
        src.close()
    return changed
