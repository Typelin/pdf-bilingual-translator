"""Keep translated text above per-line white background strips.

Some PDF generators (such as HTML/Word/InDesign table exporters) emit a solid
white background rectangle right before each individual line of a paragraph or
footnote. When BabelDOC re-typesets a multi-line paragraph as one block, it
emits all translated lines after line 1's background strip and leaves the
background strips for lines 2..N sitting later in the content stream, painting
opaque white over the translated text.

This finishing pass preserves every white rectangle and every clipping path.
For any top-level `q ... Q` solid-white fill-only band (`height <= 24pt`, no
stroke) drawn after a top-level `q ... BT ... ET ... Q` text chunk that it
overlaps, if the corresponding region on `source_page` is a visible text
background (renders dark text rather than masking it), the occluded text chunk
is moved immediately after the last such white strip overlapping it. Zero
coordinates or document names are hardcoded, and chart/plot white boxes or
intentional foreground masks are left untouched.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path

import pymupdf

logger = logging.getLogger(__name__)

_MAX_BAND_HEIGHT = 24.0
_MIN_RECT_WIDTH = 8.0
_MIN_RECT_HEIGHT = 3.5

_WHITE_FILL = re.compile(
    rb"(?<![\d.])(?:1(?:\.0+)?\s+g|1(?:\.0+)?\s+1(?:\.0+)?\s+1(?:\.0+)?\s+(?:rg|sc|scn)|"
    rb"0(?:\.0+)?\s+0(?:\.0+)?\s+0(?:\.0+)?\s+0(?:\.0+)?\s+k)\b"
)
_RECT = re.compile(rb"([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+re\s+(?:f\*?|F)\b")
_STROKE_OP = re.compile(rb"(?<![A-Za-z])(?:S|s|B|B\*|b|b\*)(?![A-Za-z])")
_TEXT_POS = re.compile(rb"([-\d.]+)\s+([-\d.]+)\s+TD\b")
_TEXT_TM = re.compile(rb"[-\d.]+\s+[-\d.]+\s+[-\d.]+\s+[-\d.]+\s+([-\d.]+)\s+([-\d.]+)\s+Tm\b")
_FONT_SIZE = re.compile(rb"/\S+\s+([\d.]+)\s+Tf\b")
_TOK_Q = re.compile(rb"(?<![A-Za-z0-9/])([qQ])(?![A-Za-z0-9])")


def _split_top_level(data: bytes) -> list[tuple[int, int]] | None:
    """Return (start, end) byte spans of balanced top-level q...Q chunks, or None."""
    chunks: list[tuple[int, int]] = []
    depth = 0
    start = -1
    for m in _TOK_Q.finditer(data):
        if m.group(1) == b"q":
            if depth == 0:
                start = m.start()
            depth += 1
        else:
            depth -= 1
            if depth < 0:
                return None
            if depth == 0 and start >= 0:
                chunks.append((start, m.end()))
                start = -1
    if depth != 0:
        return None
    return chunks


def _chunk_white_rect(chunk: bytes, page_h: float) -> pymupdf.Rect | None:
    """Return top-down Rect if chunk is a stroke-free solid-white fill-only band."""
    if b"BT" in chunk or _STROKE_OP.search(chunk) or not _WHITE_FILL.search(chunk):
        return None
    # Ignore chunks that paint multiple rectangles or non-rect shapes unless it's
    # a single clip path (`m ... l ... h W* n`) plus one `re f*`.
    matches = list(_RECT.finditer(chunk))
    if len(matches) != 1:
        return None
    m = matches[0]
    x, y_pdf, w, h = (float(m.group(i)) for i in range(1, 5))
    if w < 0:
        x += w
        w = -w
    if h < 0:
        y_pdf += h
        h = -h
    if w < _MIN_RECT_WIDTH or h < _MIN_RECT_HEIGHT or h > _MAX_BAND_HEIGHT:
        return None
    return pymupdf.Rect(x, page_h - (y_pdf + h), x + w, page_h - y_pdf)


def _chunk_text_rect(chunk: bytes, page_h: float) -> pymupdf.Rect | None:
    """Return approximate top-down glyph box for a standalone BabelDOC BT...ET chunk."""
    if b"BT" not in chunk or b"ET" not in chunk:
        return None
    pos = _TEXT_POS.search(chunk) or _TEXT_TM.search(chunk)
    if not pos:
        return None
    x, y_pdf = float(pos.group(1)), float(pos.group(2))
    fm = _FONT_SIZE.search(chunk)
    sz = float(fm.group(1)) if fm else 9.0
    y = page_h - y_pdf
    return pymupdf.Rect(x, y - 0.85 * sz, x + max(sz * 0.6, 2.0), y + 0.2 * sz)


def _source_allows_behind_text(src_page, rect: pymupdf.Rect) -> bool:
    """True when `rect` on source_page is a background strip behind visible text."""
    # Check that source_page has a matching white fill-only band drawn earlier
    # than visible text (or no white foreground rect masking dark pixels).
    for dr in src_page.get_drawings():
        if dr.get("fill") == (1.0, 1.0, 1.0) and not dr.get("color"):
            r = dr["rect"]
            if r.height <= _MAX_BAND_HEIGHT + 2.0 and r.intersects(rect):
                inter = r & rect
                if inter.get_area() >= 0.35 * max(1.0, rect.get_area()):
                    # Verify source renders dark text inside this band rather than masking it.
                    clip = r & src_page.rect
                    if clip.width >= 4 and clip.height >= 3:
                        pix = src_page.get_pixmap(dpi=72, clip=clip, alpha=False)
                        samples = pix.samples
                        dark = sum(
                            1 for i in range(0, len(samples), 3)
                            if samples[i] < 200 or samples[i + 1] < 200 or samples[i + 2] < 200
                        )
                        if dark >= 5:
                            return True
    return False


def _reorder_stream(data: bytes, page_h: float, src_page) -> tuple[bytes, int]:
    chunks = _split_top_level(data)
    if not chunks:
        return data, 0
    # Collect white-fill bands drawn on this page.
    white_bands: list[tuple[int, pymupdf.Rect]] = []
    for idx, (a, b) in enumerate(chunks):
        wr = _chunk_white_rect(data[a:b], page_h)
        if wr is not None:
            white_bands.append((idx, wr))
    if not white_bands:
        return data, 0
    # Cache source-page checks per rounded rect.
    allowed_cache: dict[tuple[int, int, int, int], bool] = {}

    def _allowed(wr: pymupdf.Rect) -> bool:
        key = (round(wr.x0), round(wr.y0), round(wr.x1), round(wr.y1))
        if key not in allowed_cache:
            allowed_cache[key] = _source_allows_behind_text(src_page, wr)
        return allowed_cache[key]

    # Map each occluded text chunk index -> target index (after last occluding white band).
    moves: dict[int, list[int]] = {}
    moved_set: set[int] = set()
    for idx, (a, b) in enumerate(chunks):
        tr = _chunk_text_rect(data[a:b], page_h)
        if tr is None:
            continue
        last_w = -1
        for wi, wr in white_bands:
            if wi <= idx:
                continue
            inter = tr & wr
            # Even a partial strip overlapping >=0.5pt slices visible glyphs.
            if not inter.is_empty and inter.width >= 0.5 and inter.height >= 0.5:
                if _allowed(wr):
                    last_w = wi
        if last_w > idx:
            moves.setdefault(last_w, []).append(idx)
            moved_set.add(idx)
    if not moved_set:
        return data, 0
    # Rebuild stream preserving inter-chunk whitespace, all white rects, and all clips.
    parts: list[bytes] = []
    pos = 0
    for idx, (a, b) in enumerate(chunks):
        parts.append(data[pos:a])
        if idx not in moved_set:
            parts.append(data[a:b])
        if idx in moves:
            for ti in moves[idx]:
                ta, tb = chunks[ti]
                parts.append(b" " + data[ta:tb])
        pos = b
    parts.append(data[pos:])
    return b"".join(parts), len(moved_set)


def _has_cjk(text: str) -> bool:
    return any(0x2E80 <= ord(ch) <= 0x9FFF or 0xF900 <= ord(ch) <= 0xFAFF for ch in text)


def _count_pixels(page, clip: pymupdf.Rect, *, light: bool = False) -> int:
    c = clip & page.rect
    if c.width < 2 or c.height < 2:
        return 0
    pix = page.get_pixmap(dpi=72, clip=c, alpha=False)
    samples = pix.samples
    if light:
        return sum(
            1 for i in range(0, len(samples), 3)
            if samples[i] > 220 and samples[i + 1] > 220 and samples[i + 2] > 220
        )
    return sum(
        1 for i in range(0, len(samples), 3)
        if samples[i] < 200 or samples[i + 1] < 200 or samples[i + 2] < 200
    )


def _stamp(page, src_doc, number: int, clip: pymupdf.Rect, cache: dict) -> None:
    """Draw the `clip` area of a source page onto `page`.

    show_pdf_page embeds the whole source page and only clips what is drawn.
    Text outside the clip stays in the content stream: readers that build a
    text layer from content (pdf.js, search, select-all copy) then list every
    word of the page once more for each stamp. The stamp is therefore taken
    from a copy of the page whose text outside the clip is removed.
    """
    key = (round(clip.x0, 2), round(clip.y0, 2), round(clip.x1, 2), round(clip.y1, 2))
    part = cache.get(key)
    if part is None:
        part = pymupdf.open()
        part.insert_pdf(src_doc, from_page=number, to_page=number)
        p = part[0]
        r = p.rect
        for out in (pymupdf.Rect(r.x0, r.y0, r.x1, clip.y0), pymupdf.Rect(r.x0, clip.y1, r.x1, r.y1),
                    pymupdf.Rect(r.x0, clip.y0, clip.x0, clip.y1), pymupdf.Rect(clip.x1, clip.y0, r.x1, clip.y1)):
            if out.width > 0.01 and out.height > 0.01:
                p.add_redact_annot(out, fill=False)
        p.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                           text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        cache[key] = part
    page.show_pdf_page(clip, part, 0, clip=clip, overlay=True)


def _restore_missing_graphic_labels(page, src_doc, number: int) -> int:
    """Stamp back non-translated rotated plot labels and badge display tags dropped by BabelDOC.

    Class A: Rotated labels (|dir.y| > 0.7, <= 40 chars, non-arXiv) on dense
    vector figure pages (>= 25 drawings) whose target region is blank or
    severely truncated with no CJK replacement.
    Class B: Short white/light display text (size >= 12pt) sitting inside a
    non-white filled graphic badge when the translated page dropped it.
    """
    src_page = src_doc[number]
    page_rect = src_page.rect
    page_area = max(1.0, page_rect.width * page_rect.height)
    restored = 0
    stamps: dict = {}
    src_dict = src_page.get_text("dict")
    drawings = None

    # Class A: rotated plot/colorbar labels.
    rot_cands = []
    for blk in src_dict.get("blocks", ()):
        for ln in blk.get("lines", ()):
            dx, dy = ln.get("dir", (1.0, 0.0))
            if abs(dy) <= 0.7:
                continue
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt or len(txt) > 40 or "arxiv:" in txt.lower():
                continue
            r = pymupdf.Rect(ln["bbox"])
            if r.width < 2 or r.height < 4:
                continue
            rot_cands.append((r, txt))
    if rot_cands:
        missing_rot = []
        for r, txt in rot_cands:
            clip = pymupdf.Rect(r.x0 - 1.5, r.y0 - 3.0, r.x1 + 1.5, r.y1 + 3.0) & page_rect
            tgt_txt = page.get_text("text", clip=clip)
            if _has_cjk(tgt_txt):
                continue
            src_ns = len("".join(txt.split()))
            tgt_ns = len("".join(tgt_txt.split()))
            if tgt_ns >= 0.5 * src_ns and tgt_ns > 0:
                continue
            src_dark = _count_pixels(src_page, clip, light=False)
            if src_dark < 6:
                continue
            tgt_dark = _count_pixels(page, clip, light=False)
            if tgt_dark < 0.25 * src_dark or (0 < tgt_ns < 0.5 * src_ns):
                missing_rot.append((clip, tgt_ns > 0))
        if missing_rot:
            drawings = src_page.get_drawings()
            if len(drawings) >= 25:
                for clip, has_partial in missing_rot:
                    if has_partial:
                        page.draw_rect(clip, color=None, fill=(1, 1, 1), overlay=True)
                    _stamp(page, src_doc, number, clip, stamps)
                    restored += 1

    # Class B: short white display tags inside colored/dark filled shapes.
    white_spans = []
    for blk in src_dict.get("blocks", ()):
        for ln in blk.get("lines", ()):
            for sp in ln.get("spans", ()):
                sz = float(sp.get("size") or 0.0)
                if sz < 12.0:
                    continue
                col = int(sp.get("color") or 0)
                cr, cg, cb = (col >> 16) & 255, (col >> 8) & 255, col & 255
                if cr < 225 or cg < 225 or cb < 225:
                    continue
                txt = sp.get("text", "").strip()
                if not txt or len(txt) > 18:
                    continue
                white_spans.append((pymupdf.Rect(sp["bbox"]), txt))
    if white_spans:
        if drawings is None:
            drawings = src_page.get_drawings()
        badges = []
        for dr in drawings:
            fill = dr.get("fill")
            if not fill or not isinstance(fill, (tuple, list)) or len(fill) != 3:
                continue
            if min(fill) >= 0.85 and max(fill) - min(fill) <= 0.15:
                continue
            r = pymupdf.Rect(dr["rect"]) & page_rect
            if r.width < 20.0 or r.height < 15.0 or r.get_area() >= 0.25 * page_area:
                continue
            badges.append(r)
        stamped_badges: list[pymupdf.Rect] = []
        for badge in badges:
            inside = []
            for sr, txt in white_spans:
                inter = sr & badge
                if not inter.is_empty and inter.get_area() >= 0.85 * max(1.0, sr.get_area()):
                    inside.append((sr, txt))
            if not inside:
                continue
            combined_txt = "".join(t for _, t in inside)
            if len(combined_txt) > 24:
                continue
            union = pymupdf.Rect(inside[0][0])
            for sr, _ in inside[1:]:
                union |= sr
            clip = pymupdf.Rect(union.x0 - 2.0, union.y0 - 2.0, union.x1 + 2.0, union.y1 + 2.0) & badge
            if any(clip.intersects(prev) for prev in stamped_badges):
                continue
            if page.get_text("text", clip=clip).strip():
                continue
            src_white = _count_pixels(src_page, clip, light=True)
            if src_white < 30:
                continue
            tgt_white = _count_pixels(page, clip, light=True)
            if tgt_white < 0.55 * src_white:
                _stamp(page, src_doc, number, clip, stamps)
                stamped_badges.append(clip)
                restored += 1

    return restored


def fix_file(path, source_path, *, indices=None) -> int:
    """Move translated text chunks above later per-line white background bands and restore dropped graphic labels."""
    try:
        src = pymupdf.open(str(source_path))
    except Exception:
        return 0
    tmp = None
    moved = 0
    try:
        doc = pymupdf.open(str(path))
        try:
            for number in (range(min(doc.page_count, src.page_count)) if indices is None else indices):
                page = doc[number]
                try:
                    xrefs = page.get_contents()
                    if xrefs:
                        data = b"\n".join(doc.xref_stream(x) or b"" for x in xrefs)
                        updated, count = _reorder_stream(data, page.rect.height, src[number])
                        if count:
                            new = doc.get_new_xref()
                            doc.update_object(new, "<<>>")
                            doc.update_stream(new, updated, compress=True)
                            doc.xref_set_key(page.xref, "Contents", f"{new} 0 R")
                            moved += count
                            logger.debug("page %d: moved %d text chunks above white background bands", number + 1, count)
                            page = doc[number]
                    import native_figures
                    moved += native_figures.restore(src, doc, [number + 1], plots=True)
                    restored = _restore_missing_graphic_labels(doc[number], src, number)
                    if restored:
                        moved += restored
                        logger.debug("page %d: restored %d dropped graphic labels", number + 1, restored)
                except Exception:
                    logger.debug("page %d: text_layer skipped", number + 1, exc_info=True)
            if moved:
                handle, tmp = tempfile.mkstemp(suffix=".pdf", prefix="layer-", dir=str(Path(path).parent))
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
        logger.debug("text_layer failed", exc_info=True)
        return 0
    finally:
        src.close()
    return moved
