"""Keep short overbar strokes with the variables they decorate.

Some math typesetters draw \\bar{d} as a separate stroked horizontal path a
little above the glyph, not as a glyph. The engine moves translated and inline
formula characters to their new positions, and it moves a drawing only when it
can assign that drawing to a formula. Its containment test measures the
drawing box; a perfectly horizontal stroke has zero height, so the test always
says no and the bar is left behind on the original page.

The preparation copy of the page gets two small edits for such strokes:

* the stroke's end point is raised by NUDGE points. At print size the line is
  still flat, but its parsed box now has a tiny positive height and the
  engine's containment test works. Only short, thin, isolated horizontal
  strokes over text are touched; no rule, table border or algorithm line.
* the characters directly under the bar are reported as a formula box for the
  layout stage. Usually they already are a formula by font; sans-serif
  identifiers such as a bar over "dk" are plain text, and only the layout
  label keeps them with their bar.

The original document is never modified; only the engine input copy is.
"""

from __future__ import annotations

import logging
import unicodedata

import pymupdf

import text_order

logger = logging.getLogger(__name__)

NUDGE = 0.05          # points the right end of an overbar is raised
MIN_LENGTH = 2.0      # points
MAX_LENGTH = 30.0
MAX_THICKNESS = 0.11  # drawings whose parsed height exceeds this are not bars
MAX_STROKE = 0.8
FORMULA_SCORE = 0.5
# A bar accent is raised by roughly half an em over its variable. Fraction bars,
# radical bars and underlines of the row above sit higher or lower than this.
MIN_RISE = 0.25
MAX_RISE = 0.70
# Characters that can print a radical sign whose top bar is part of the glyph.
RADICALS = "\u221a\u221b\u221c\u23b7\u23d0"


def _is_mark_or_space(text: str) -> bool:
    if not text or text.isspace():
        return True
    category = unicodedata.category(text)
    return category[0] == "M" or category[0] == "C"


def _page_chars(page):
    """Horizontal visible characters: (text, origin x, baseline y, left, top, right, bottom, size)."""
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3 or span.get("wmode", 0) != 0 or tuple(span["dir"]) != (1.0, 0.0):
            continue
        size = float(span["size"])
        if size <= 0:
            continue
        for ch in span["chars"]:
            if ch[0] < 0 or ch[0] > 0x10FFFF:
                continue
            text = chr(ch[0])
            if _is_mark_or_space(text):
                continue
            ox, oy = ch[2]
            box = ch[3]
            out.append((text, ox, oy, box[0], box[1], box[2], box[3], size))
    return out


def overbars(page):
    """Overbar strokes that have horizontal characters right beneath them.

    Returns (bar, chars) pairs. bar is (x0, x1, y) in page coordinates; chars
    are the tuples from _page_chars under that bar.
    """
    try:
        drawings = page.get_drawings()
    except Exception:
        return []
    chars = _page_chars(page)
    if not chars:
        return []
    result = []
    for drawing in drawings:
        if drawing.get("type") != "s":
            continue
        rect = drawing["rect"]
        stroke = drawing.get("width") or 0.0
        if not (0 < stroke <= MAX_STROKE) or rect.width < MIN_LENGTH or rect.width > MAX_LENGTH:
            continue
        if rect.height > MAX_THICKNESS:
            continue
        items = drawing.get("items") or []
        if len(items) != 1 or items[0][0] != "l":
            continue
        a, b = items[0][1], items[0][2]
        if abs(a.y - b.y) > MAX_THICKNESS:
            continue
        x0, x1 = sorted((a.x, b.x))
        y = (a.y + b.y) / 2.0
        under = []
        for ch in chars:
            _text, ox, oy, _left, _top, right, _bottom, size = ch
            lo = ox if ox < right else right
            hi = right if ox < right else ox
            centre = (lo + hi) / 2.0
            if not (x0 - 0.6 <= centre <= x1 + 0.6):
                continue
            # The bar sits in the upper part of the character cell, a little
            # below its top and above its baseline.
            if not (oy - 1.1 * size <= y <= oy - 0.15 * size):
                continue
            under.append(ch)
        if not under:
            continue
        # A variable is letters (math italic letters included); digits, table
        # numbers and punctuation are not overbar operands.
        if any(unicodedata.category(ch[0])[0] != "L" for ch in under):
            continue
        # The bar spans its operands: an arrow or dimension line of a chart
        # that happens to touch a tiny label extends far past that label.
        span_left = min(min(ch[1], ch[5]) for ch in under)
        span_right = max(max(ch[1], ch[5]) for ch in under)
        if x0 < span_left - 1.0 or x1 > span_right + 1.0:
            continue
        size = max(ch[7] for ch in under)
        rise = (sum(ch[2] for ch in under) / len(under) - y) / size
        if not (MIN_RISE <= rise <= MAX_RISE):
            continue
        # The top bar of a radical continues from the radical glyph at its left.
        if any(ch[0] in RADICALS and abs(ch[5] - x0) <= max(1.5, 0.15 * size)
               and ch[3] - 0.6 <= y <= ch[6] + 0.6 for ch in chars):
            continue
        # A fraction has its numerator right above the bar.
        if any(not ch[0].isspace() and ch[2] < y and ch[2] > y - 0.5 * size
               and min(ch[5], x1) > max(ch[1], x0) + 0.2 for ch in chars):
            continue
        result.append(((x0, x1, y), under))
    return result


def formula_boxes(page):
    """Layout boxes in the model's raw format (top-down points) for the bar operands."""
    try:
        out = []
        for (x0, x1, y), under in overbars(page):
            left = min(min(ch[1], ch[5]) for ch in under) - 0.4
            right = max(max(ch[1], ch[5]) for ch in under) + 0.4
            top = min(ch[2] - 1.08 * ch[7] for ch in under) - 0.2
            bottom = max(ch[2] + 0.12 * ch[7] for ch in under) + 0.2
            # The characters themselves, not the stroke: the box is the
            # formula body so the engine treats them as one inline formula.
            box = (left, top, right, bottom)
            out.append((tuple((64, float(v)) for v in box), FORMULA_SCORE, "formula"))
        return out
    except Exception:  # never fail a page over a hint
        return []


def _mul(m, n):
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D,
            e * A + f * C + E, e * B + f * D + F)


def _point(m, x, y):
    a, b, c, d, e, f = m
    return x * a + y * c + e, x * b + y * d + f


def _format(v: float) -> bytes:
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return (s if s not in ("", "-0") else "0").encode("ascii")


def nudge_page(doc, page) -> int:
    """Raise the right end of each overbar in the page content by NUDGE points."""
    if page.rotation:
        return 0
    allowed = {(round(x0, 2), round(x1, 2), round(y, 2)) for (x0, x1, y), _ in overbars(page)}
    if not allowed:
        return 0
    xrefs = page.get_contents()
    if not xrefs:
        return 0
    data = b"\n".join(doc.xref_stream(x) or b"" for x in xrefs)
    try:
        ops = text_order.parse_ops(data)
    except Exception:
        return 0
    height = page.rect.height
    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack = []
    width = 1.0
    path = []
    edits = []
    for op in ops:
        name = op.name
        if name == "q":
            stack.append((ctm, width))
        elif name == "Q":
            if stack:
                ctm, width = stack.pop()
        elif name == "cm" and len(op.operands) == 6:
            ctm = _mul(tuple(v for _k, v in op.operands), ctm)
        elif name == "w" and len(op.operands) == 1:
            width = op.operands[0][1]
        elif name in ("m", "l") and len(op.operands) == 2 and all(k == "num" for k, _ in op.operands):
            x, y = (v for _k, v in op.operands)
            path.append((name, _point(ctm, x, y), op))
        elif name in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"):
            if name in ("S", "s") and len(path) == 2 and path[0][0] == "m" and path[1][0] == "l":
                p0, p1 = path[0][1], path[1][1]
                length = ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5
                if (abs(p1[1] - p0[1]) < 1e-6 and MIN_LENGTH <= length <= MAX_LENGTH
                        and 0 < width <= MAX_STROKE
                        and abs(ctm[0] - 1) < 1e-6 and abs(ctm[1]) < 1e-9
                        and abs(ctm[2]) < 1e-9 and abs(ctm[3] - 1) < 1e-6):
                    key = (round(min(p0[0], p1[0]), 2), round(max(p0[0], p1[0]), 2), round(height - p1[1], 2))
                    if any(abs(key[0] - a[0]) <= 0.03 and abs(key[1] - a[1]) <= 0.03 and abs(key[2] - a[2]) <= 0.03
                           for a in allowed):
                        op_l = path[1][2]
                        x_raw, y_raw = (v for _k, v in op_l.operands)
                        repl = _format(x_raw) + b" " + _format(y_raw + NUDGE) + b" l"
                        edits.append((op_l.start, op_l.end, repl))
            path = []
        elif name in ("h", "re", "v", "y", "c"):
            path.append((name, (), op))
    if not edits:
        return 0
    out, pos = [], 0
    for start, end, repl in edits:
        out.append(data[pos:start])
        out.append(repl)
        pos = end
    out.append(data[pos:])
    new_data = b"".join(out)
    new = doc.get_new_xref()
    doc.update_object(new, "<<>>")
    doc.update_stream(new, new_data, compress=True)
    doc.xref_set_key(page.xref, "Contents", f"{new} 0 R")
    return len(edits)


def nudge_overbars(doc, indices=None) -> int:
    total = 0
    for number in (range(doc.page_count) if indices is None else indices):
        try:
            total += nudge_page(doc, doc[number])
        except Exception:
            logger.debug("page %d: overbars left as drawn", number + 1, exc_info=True)
    return total
