"""Close artificial horizontal holes left when one printed line became two jobs.

BabelDOC sometimes splits a single printed line into two paragraphs. A typical
case is a bold lead-in followed by a formula and a footnote superscript. Each
half is translated independently, and while the shorter Chinese left half
shrinks, the right half stays anchored at its original x. The result is a wide
blank in the middle of one sentence (or one title).

This finishing pass uses source geometry as the guard: only a visibly wide gap
between two runs that contain Chinese text is considered, and only when the
corresponding source line is continuous at that boundary (no column or table
gap). The right run -- including any vector overbars on its variables -- is
shifted left just enough to restore normal spacing. Continuous lines already
typeset correctly, untouched English formulas and genuine table columns are
never moved.
"""

from __future__ import annotations

import logging
import os
import re
import drawing_bounds
import tempfile
from pathlib import Path

import pymupdf

import glyph_keys

logger = logging.getLogger(__name__)

_GLYPH_BLOCK = re.compile(
    rb"q(?P<pre>[^Q]*?)BT\s*/(?P<font>[^\s]+)\s+(?P<size>[\d.]+)\s+Tf\s+"
    rb"(?P<body>.*?)\s*ET\s*Q\b", re.S)
_POS = re.compile(rb"(?P<x>[-\d.]+)\s+(?P<y>[-\d.]+)\s+TD\b")
_DRAW = re.compile(
    rb"q(?P<head>[^Q]*?)(?P<mx>[-.\d]+\s+[-.\d]+\s+[-.\d]+\s+[-.\d]+\s+[-.\d]+\s+[-.\d]+)"
    rb"\s+cm(?P<tail>[^Q]*?)Q\b", re.S)
_UNDERLINE = re.compile(
    rb"q(?P<pre>[^Q]*?)(?P<x>[-\d.]+)\s+(?P<y>[-\d.]+)\s+(?P<w>[-\d.]+)\s+(?P<h>[-\d.]+)"
    rb"\s+re\s+(?P<op>f\*?|F)(?P<post>[^Q]*?)Q\b", re.S)
_DARK_FILL = re.compile(
    rb"(?<![\d.])(?:0(?:\.\d+)?\s+g|0(?:\.\d+)?\s+0(?:\.\d+)?\s+0(?:\.\d+)?\s+(?:rg|sc|scn))\b")
_STROKE_OP = re.compile(rb"(?<![A-Za-z])(?:S|s|B|B\*|b|b\*)(?![A-Za-z])")
_LINK_STROKE = re.compile(
    rb"q\s+(?:n\s+)?(?:1\s+0\s+0\s+1\s+(?P<tx>[-\d.]+)\s+(?P<ty>[-\d.]+)\s+cm(?:\s+|(?=[\[/])))?"
    rb"[^Q]*?(?P<x0>[-\d.]+)\s+(?P<y0>[-\d.]+)\s+m\s+(?P<x1>[-\d.]+)\s+(?P<y1>[-\d.]+)\s+l\s+S[^Q]*?Q\b",
    re.S,
)


def _unique_formula_rule_shifts(rules, formula_boxes, *, max_rule_width=12.0):
    """Return safe dx moves for simple short rules with a unique formula owner.

    ``rules`` contains (x0, y, x1, rule_id) in page coordinates. Each formula
    box contains (x0, y0, x1, y1, dx, formula_id). A rule is eligible only
    when exactly one formula box contains it, the rule is short, and that
    formula has one unambiguous horizontal displacement. This geometry gate
    deliberately does not identify fractions or decode PDF path operators;
    callers must establish those facts before invoking it.
    """
    by_formula = {}
    for box in formula_boxes:
        x0, y0, x1, y1, dx, formula_id = box
        if x1 <= x0 or y1 <= y0:
            continue
        by_formula.setdefault(formula_id, []).append((x0, y0, x1, y1, dx))

    shifts = []
    for x0, y, x1, rule_id in rules:
        width = x1 - x0
        if width <= 0 or width > max_rule_width:
            continue
        owners = []
        for formula_id, boxes in by_formula.items():
            if any(bx0 <= x0 and x1 <= bx1 and by0 <= y <= by1
                   for bx0, by0, bx1, by1, _ in boxes):
                deltas = {round(dx, 4) for bx0, by0, bx1, by1, dx in boxes
                          if bx0 <= x0 and x1 <= bx1 and by0 <= y <= by1}
                if len(deltas) == 1:
                    owners.append((formula_id, deltas.pop()))
                else:
                    owners.append((formula_id, None))
        if len(owners) != 1 or owners[0][1] is None:
            continue
        formula_id, dx = owners[0]
        if abs(dx) < 1e-4:
            continue
        shifts.append((rule_id, dx, formula_id))
    return shifts


def _num(v: float, digits: int = 5) -> bytes:
    s = f"{v:.{digits}f}".rstrip("0").rstrip(".")
    return (s if s not in ("", "-0") else "0").encode("ascii")


def _glyphs(page):
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3:
            continue
        d = span.get("dir", (1.0, 0.0))
        if d[0] < 0.9 or abs(d[1]) > 0.2:
            continue
        size = float(span.get("size") or 0)
        for code, _gid, origin, box in span["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            out.append({"char": ch, "x": float(origin[0]), "y": float(origin[1]),
                        "right": float(box[2]), "size": size})
    return out


def _lines(glyphs):
    """Cluster glyphs into visual baselines, bridging sub/superscript offsets."""
    bands = []
    for g in sorted(glyphs, key=lambda g: (g["y"], g["x"])):
        if bands:
            prev = bands[-1][-1]
            if abs(g["y"] - prev["y"]) <= max(3.5, 0.32 * max(g["size"], prev["size"])):
                bands[-1].append(g)
                continue
        bands.append([g])
    return [sorted(b, key=lambda g: g["x"]) for b in bands]


def _wide(ch: str) -> bool:
    c = ord(ch)
    return 0x2E80 <= c <= 0x9FFF or 0xF900 <= c <= 0xFAFF or 0xFF01 <= c <= 0xFF60 or ord(ch) in (0x201c, 0x201d, 0x2026, 0x2014)


def _clusters(gs, cut):
    out = [[gs[0]]]
    right = gs[0]["right"]
    for g in gs[1:]:
        if g["x"] - right > cut:
            out.append([g])
            right = g["right"]
        else:
            out[-1].append(g)
            right = max(right, g["right"])
    return out


_URL_START = re.compile(r"^(?:https?://|www\.)", re.I)
_NUM_START = re.compile(r"^\d")
_TRAIL_PUNCT = re.compile(r"^[.,;:!?。，；：！？)\]】）]+$")
_NON_HAN_WIDE = frozenset("“‘…—“")


def _has_han(chars) -> bool:
    return any(_wide(g["char"]) and g["char"] not in _NON_HAN_WIDE for g in chars)


def _is_aligned_column(all_lines, line_idx: int, anchor: float, cy: float, size: float) -> bool:
    """True when >= 2 nearby lines share the same column start `anchor`."""
    hits = 0
    for oi, (o_cy, o_starts) in enumerate(all_lines):
        if oi == line_idx or abs(o_cy - cy) > max(75.0, 9.0 * size):
            continue
        if any(abs(sx - anchor) <= 3.5 for sx in o_starts):
            hits += 1
            if hits >= 2:
                return True
    return False


def _shifts(source_page, target_page):
    src_lines = _lines(_glyphs(source_page))
    tgt_lines = _lines(_glyphs(target_page))
    line_starts = []
    for ln in tgt_lines:
        l_sz = max(g["size"] for g in ln)
        l_cy = sum(g["y"] for g in ln) / len(ln)
        l_cls = _clusters(ln, max(5.0, 0.52 * l_sz))
        line_starts.append((l_cy, [c[0]["x"] for c in l_cls]))
    shifts = []
    for li, line in enumerate(tgt_lines):
        if not any(_wide(g["char"]) for g in line):
            continue
        size = max(g["size"] for g in line)
        cy = sum(g["y"] for g in line) / len(line)
        # Normal translated word/character spacing is well below this; a
        # larger blank inside a Chinese sentence is the split-paragraph hole.
        clusters = _clusters(line, max(5.0, 0.52 * size))
        if len(clusters) < 2:
            continue
        src = [s for s in src_lines if abs(sum(g["y"] for g in s) / len(s) - cy) <= 8.0]
        if not src:
            continue
        prev_dx = 0.0
        prev_was_han_or_chained = _has_han(clusters[0])
        for left, right in zip(clusters, clusters[1:]):
            left_end = max(g["right"] for g in left)
            anchor = right[0]["x"]
            gap = anchor - left_end
            left_has_han = _has_han(left)
            right_has_han = _has_han(right)
            rtxt = "".join(g["char"] for g in right).strip()
            is_url_r = bool(_URL_START.match(rtxt))
            is_punct_r = bool(_TRAIL_PUNCT.match(rtxt)) and len(rtxt) <= 3
            is_num_r = (
                bool(_NUM_START.match(rtxt))
                and len(rtxt) <= 18
                and not re.search(r"[A-Za-z]{4,}", rtxt)
            )
            pair_size = max(g["size"] for g in left + right)
            if is_punct_r:
                max_gap_limit = min(0.28 * target_page.rect.width, 16.0 * pair_size)
            elif not left_has_han and prev_was_han_or_chained and right_has_han:
                max_gap_limit = min(0.26 * target_page.rect.width, 16.0 * pair_size)
            else:
                max_gap_limit = min(0.22 * target_page.rect.width, (10.0 if (right_has_han or is_url_r) else 6.5) * pair_size)
            if gap <= max(16.0, 1.3 * pair_size) or gap > max_gap_limit:
                if gap <= max(16.0, 1.3 * pair_size):
                    prev_was_han_or_chained = prev_was_han_or_chained or right_has_han
                else:
                    prev_dx = 0.0
                    prev_was_han_or_chained = right_has_han
                continue
            # Left must contain Han text (or be an already-chained inline token on
            # the same line); right must be Han prose, a literal inline URL, or a
            # short numeric/punctuation continuation. Source continuity and the
            # column-alignment guard below prevent pulling across table columns.
            if not (left_has_han or prev_was_han_or_chained):
                prev_dx = 0.0
                prev_was_han_or_chained = right_has_han
                continue
            if not (right_has_han or is_url_r or is_num_r or is_punct_r):
                prev_dx = 0.0
                prev_was_han_or_chained = False
                continue
            if _is_aligned_column(line_starts, li, anchor, cy, pair_size):
                prev_dx = 0.0
                prev_was_han_or_chained = right_has_han
                continue
            # Source must run continuously from inside `left` across the full
            # gap into `anchor` on one line (never across a gutter or cell gap).
            tol = max(3.5, 0.45 * pair_size) if is_num_r else max(5.0, 0.68 * pair_size)
            near = None
            for s in src:
                sx = sorted(s, key=lambda g: g["x"])
                nxt = next((i for i, g in enumerate(sx) if g["x"] >= anchor - 1.5), None)
                if nxt is None or nxt == 0 or sx[0]["x"] > left_end + 1.0:
                    continue
                max_gap = 0.0
                prev_r = sx[0]["right"]
                for g in sx[1:nxt + 1]:
                    if g["right"] >= left_end - 1.0 or g["x"] >= left_end - 1.0:
                        max_gap = max(max_gap, max(0.0, g["x"] - prev_r))
                    prev_r = max(prev_r, g["right"])
                if max_gap <= tol and (near is None or max_gap < near):
                    near = max_gap
            if near is None:
                prev_dx = 0.0
                prev_was_han_or_chained = right_has_han
                continue
            # Also reject gaps matching a recurring vertical column gutter on nearby source lines.
            gutter_hits = 0
            for s in src_lines:
                scy = sum(g["y"] for g in s) / len(s)
                if abs(scy - cy) > 36.0:
                    continue
                sx = sorted(s, key=lambda g: g["x"])
                prev_r = sx[0]["right"]
                for g in sx[1:]:
                    sgap = g["x"] - prev_r
                    if sgap >= 9.0 and abs(g["x"] - anchor) <= 12.0 and prev_r <= anchor - 6.0:
                        gutter_hits += 1
                        break
                    prev_r = max(prev_r, g["right"])
            if gutter_hits >= 2:
                prev_dx = 0.0
                prev_was_han_or_chained = right_has_han
                continue
            last = max(left, key=lambda g: g["x"] + (g["right"] - g["x"]) * 0.5)
            first = right[0]
            if is_url_r:
                desired = 0.25 * first["size"]
            elif is_punct_r:
                desired = 0.0
            elif _wide(last["char"]) and _wide(first["char"]):
                desired = 0.0
            elif is_num_r:
                desired = 0.25 * first["size"]
            else:
                desired = 0.22 * first["size"]
            dx = prev_dx - (gap - desired)
            pair_ys = [g["y"] for g in left + right]
            shifts.append({"anchor": anchor, "end": max(g["right"] for g in right),
                           "dy0": min(pair_ys) - 0.8 * pair_size,
                           "dy1": max(pair_ys) + 0.8 * pair_size, "dx": dx,
                           "gap": gap, "desired": desired,
                           "shift_link": is_url_r})
            prev_dx = dx
            prev_was_han_or_chained = True
    return shifts


def _rewrite(data: bytes, height: float, shifts):
    first_bt = data.find(b"BT")
    if first_bt < 0:
        return data, 0
    edits = []
    # Vector strokes (overbars and rules) precede the text section in the
    # engine output. Translate the placement matrix of strokes in the moved run.
    for m in _DRAW.finditer(data[:first_bt + 4]):
        vals = [float(v) for v in m.group("mx").split()]
        if len(vals) != 6:
            continue
        x, y_pdf = vals[4], vals[5]
        y = height - y_pdf
        dx = sum(s["dx"] for s in shifts
                 if x >= s["anchor"] - 1.5 and (s.get("end") is None or x <= s["end"] + 1.5)
                 and s["dy0"] <= y <= s["dy1"])
        if abs(dx) < 1e-6:
            continue
        vals[4] = x + dx
        matrix = b" ".join(_num(v) for v in vals)
        edits.append((m.start(), m.end(), b"q" + m.group("head") + matrix + b" cm" + m.group("tail") + b"Q"))
    # Stroked horizontal URI underlines may appear anywhere in the stream
    # (including after BT); shift them alongside moved inline URLs.
    if any(s.get("shift_link") for s in shifts):
        for m in _LINK_STROKE.finditer(data):
            chunk = m.group(0)
            if b"BT" in chunk or chunk.count(b" m ") != 1 or chunk.count(b" l ") != 1:
                continue
            tx = float(m.group("tx") or 0.0)
            ty = float(m.group("ty") or 0.0)
            x0, y0 = float(m.group("x0")) + tx, float(m.group("y0")) + ty
            x1, y1 = float(m.group("x1")) + tx, float(m.group("y1")) + ty
            if abs(y1 - y0) > 0.6:
                continue
            rx0, rx1 = min(x0, x1), max(x0, x1)
            w = rx1 - rx0
            if not (12.0 <= w <= 360.0):
                continue
            ry = height - ((y0 + y1) * 0.5)
            dx = sum(
                s["dx"] for s in shifts
                if s.get("shift_link")
                and s["dy0"] <= ry <= s["dy1"]
                and rx0 >= s["anchor"] - 2.0 and rx0 <= s["end"] + 2.0
                and (min(rx1, s["end"]) - max(rx0, s["anchor"])) >= 0.4 * w
            )
            if abs(dx) < 1e-6:
                continue
            if m.group("tx") is not None:
                s0, s1 = m.start("tx") - m.start(), m.end("tx") - m.start()
                repl = chunk[:s0] + _num(tx + dx) + chunk[s1:]
            else:
                # Replace x1 before x0 so offsets stay valid.
                repl = chunk
                for grp_name, val in (("x1", x1), ("x0", x0)):
                    s0, s1 = m.start(grp_name) - m.start(), m.end(grp_name) - m.start()
                    repl = repl[:s0] + _num(val + dx) + repl[s1:]
            edits.append((m.start(), m.end(), repl))
    for m in _GLYPH_BLOCK.finditer(data):
        pos = _POS.search(m.group("body"))
        if not pos:
            continue
        x, ypdf = float(pos.group("x")), float(pos.group("y"))
        y = height - ypdf
        dx = sum(s["dx"] for s in shifts
                 if x >= s["anchor"] - 0.25 and (s.get("end") is None or x <= s["end"] + 0.5)
                 and s["dy0"] <= y <= s["dy1"])
        if abs(dx) < 1e-6:
            continue
        body = m.group("body")
        # Positions in TD are relative to the text-line matrix, which the
        # pinned engine leaves at identity for every glyph block.
        rel_start, rel_end = pos.span("x")
        b0, b1 = m.start("body"), m.end("body")
        new_body = body[:rel_start] + _num(x + dx) + body[rel_end:]
        repl = data[m.start():b0] + new_body + data[b1:m.end()]
        edits.append((m.start(), m.end(), repl))
    if not edits:
        return data, 0
    edits.sort()
    out, at = [], 0
    for start, end, repl in edits:
        if start < at:
            continue
        out.append(data[at:start])
        out.append(repl)
        at = end
    out.append(data[at:])
    return b"".join(out), len(edits)


def _first_line_shifts(source_page, target_page):
    """Restore right-shifted positions for first-line-indented paragraphs.

    BabelDOC sometimes places the translated first line of a first-line-indented
    paragraph far to the left of the column edge, crossing the gutter into the
    left column or table (for example on IRS forms and two-column papers).
    Uses PyMuPDF layout lines on both pages so colliding left and right columns
    stay separate, and matches by left-margin alignment rather than horizontal
    containment so a shifted line landing across a left-column table is still
    recognized and snapped back to its column.
    """
    src_meta = []
    for block in source_page.get_text("dict")["blocks"]:
        for ln in block.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            cy = (y0 + y1) / 2.0
            sz = max((float(sp.get("size") or 0) for sp in ln["spans"]), default=0.0)
            if sz <= 0:
                continue
            src_meta.append((x0, x1, cy, y0, y1, sz))
    if len(src_meta) < 2:
        return []
    tgt_meta = []
    for block in target_page.get_text("dict")["blocks"]:
        for ln in block.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            sz = max((float(sp.get("size") or 0) for sp in ln["spans"]), default=0.0)
            if sz <= 0:
                continue
            tgt_meta.append((x0, y0, x1, y1, sz, any(_wide(ch) for ch in txt)))
    src_meta.sort(key=lambda t: (t[2], t[0]))
    shifts = []
    used_tgt = set()
    for x0, x1, cy, y0, y1, sz in src_meta:
        neighbours = [
            (nx0, nx1, ncy) for nx0, nx1, ncy, _ny0, _ny1, nsz in src_meta
            if 5.0 <= abs(ncy - cy) <= max(20.0, 2.2 * sz)
            and abs(nsz - sz) <= max(1.5, 0.25 * sz)
            and 3.0 <= x0 - nx0 <= 24.0
            and min(nx1, x1) - max(nx0, x0) > 10.0
        ]
        below = [t for t in neighbours if t[2] > cy]
        if below:
            base_x0, col_x1, _ = min(below, key=lambda t: t[2] - cy)
        else:
            continue
        # Ensure nothing on this source line starts near base_x0 left of x0.
        if any(ox1 > base_x0 - 10.0 and ox0 < x0 - 2.0 and abs(ocy - cy) <= 4.5
               for ox0, ox1, ocy, *_ in src_meta):
            continue
        col_right = max(
            [x1, col_x1] + [
                ox1 for ox0, ox1, ocy, *_ in src_meta
                if abs(ox0 - base_x0) <= 12.0 and abs(ocy - cy) <= 120.0
            ]
        )
        # Ensure this paragraph actually has a gutter or empty space left of
        # base_x0 on the shifted target line (confirming right-edge alignment).
        for ti, (rx0, ry0, rx1, ry1, tsz, is_cjk) in enumerate(tgt_meta):
            if ti in used_tgt or not is_cjk:
                continue
            if abs(ry0 - y0) > 4.5 or not (rx0 < base_x0 - 8.0 and rx1 > base_x0 - 2.0):
                continue
            if rx1 > col_right + 18.0:
                continue
            # Never move a line whose left edge matches an actual source line
            # start on the same row (including a 1-2em CJK first-line indent
            # when the target line remains within the left column + gutter).
            if any(abs(ocy - cy) <= 5.5 and (
                       abs(ox0 - rx0) <= 6.0
                       or (0.0 <= rx0 - ox0 <= 2.4 * tsz and rx1 <= base_x0 + 2.0)
                   )
                   for ox0, _ox1, ocy, *_ in src_meta):
                continue
            # Never move a fragment that continues another target line immediately
            # to its left on the same row (e.g. a left-column sentence split by a gap).
            if any(j != ti and abs(ty0 - ry0) <= 4.5 and -2.0 <= rx0 - tx1 <= 28.0
                   for j, (_tx0, ty0, tx1, _ty1, _tsz, _tcjk) in enumerate(tgt_meta)):
                continue
            # Guard against moving a genuine target line belonging to a left-column
            # paragraph directly above/below it (allowing a 1-2em CJK first-line
            # indent over the continuation line immediately below when it stays
            # in the left column).
            if any(j != ti and 5.0 <= abs(ty0 - ry0) <= 20.0 and (
                       abs(tx0 - rx0) <= 4.0
                       or (0.0 <= rx0 - tx0 <= 2.4 * tsz and ty0 > ry0 and tx1 <= base_x0 + 2.0 and rx1 <= base_x0 + 2.0)
                   )
                   for j, (tx0, ty0, tx1, _ty1, _tsz, _tcjk) in enumerate(tgt_meta)):
                continue
            # For extra safety, confirm target has a line directly below/near
            # base_x0 (same paragraph's second line), OR source paragraph sits
            # clearly in the right half of a multi-column page.
            has_base_line = any(abs(tx0 - base_x0) <= 6.0 and 4.0 <= ty0 - ry0 <= 20.0
                                for tx0, ty0, *_ in tgt_meta)
            if not has_base_line and base_x0 < source_page.rect.width * 0.45:
                continue
            width = rx1 - rx0
            target_x0 = x0
            if target_x0 + width > col_right + 8.0:
                target_x0 = max(base_x0, col_right + 4.0 - width)
            dx = target_x0 - rx0
            if dx <= 4.0:
                continue
            # Never shift a line onto space already occupied by another line on
            # the same row (including untranslated Latin right-column lines).
            if any(j != ti and abs(ty0 - ry0) <= 4.5
                   and min(tx1, target_x0 + width) - max(tx0, target_x0) > 4.0
                   for j, (tx0, ty0, tx1, _ty1, _tsz, _tcjk) in enumerate(tgt_meta)):
                continue
            used_tgt.add(ti)
            shifts.append({
                "anchor": rx0, "end": rx1,
                "dy0": ry0 - 0.5,
                "dy1": ry1 + 0.5,
                "dx": dx, "gap": dx, "desired": 0.0,
            })
            break
    return shifts


def _fix_same_line_wraps(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Unwrap glyphs that BabelDOC folded back onto the same baseline.

    When a single-line centered banner or line wraps slightly past its layout
    box, the engine can emit the wrapped tail glyphs at the same y (or within
    ~2.5pt) jumping backward horizontally over the end of the line (e.g.
    `...（第 2` overlaid with `-5 天）`). Re-lay `left + tail` sequentially
    within the source line's horizontal extent without deleting or reordering
    glyphs, scaling down slightly only if still wider than the available line.
    """
    first_bt = data.find(b"BT")
    if first_bt < 0:
        return data, 0
    height = target_page.rect.height
    page_w = target_page.rect.width
    src_lines = _lines(_glyphs(source_page))
    # Index target trace glyphs for accurate advance widths per (x, y).
    t_glyphs = _glyphs(target_page)
    matches = list(_GLYPH_BLOCK.finditer(data))
    if len(matches) < 3:
        return data, 0
    blocks = []
    for m in matches:
        pos = _POS.search(m.group("body"))
        if not pos:
            blocks.append(None)
            continue
        x, y_pdf = float(pos.group("x")), float(pos.group("y"))
        sz = float(m.group("size"))
        y = height - y_pdf
        blocks.append({"m": m, "pos": pos, "x": x, "y_pdf": y_pdf, "y": y, "sz": sz, "right": x + 0.55 * sz, "char": ""})
        best_d = 1e9
        for g in t_glyphs:
            d = abs(g["x"] - x) + abs(g["y"] - y)
            if d < best_d and d <= 0.8:
                best_d = d
                blocks[-1]["char"] = g["char"]
                blocks[-1]["right"] = max(x + 0.1, g["right"])

    edits: list[tuple[int, int, bytes]] = []
    i = 0
    while i < len(blocks):
        if blocks[i] is None:
            i += 1
            continue
        # Collect a contiguous baseline run with identical font size (translated prose line).
        run = [blocks[i]]
        j = i + 1
        while j < len(blocks) and blocks[j] is not None:
            b = blocks[j]
            if abs(b["y_pdf"] - run[0]["y_pdf"]) <= 1.0 and abs(b["sz"] - run[0]["sz"]) <= 0.15:
                run.append(b)
                j += 1
            else:
                break
        if len(run) >= 3:
            # Find first backward x-jump that actually overlaps the preceding run.
            split = None
            lx0 = run[0]["x"]
            lx1 = run[0]["right"]
            for k in range(1, len(run)):
                b = run[k]
                if b["x"] < run[k - 1]["x"] - 0.3 * b["sz"] and lx0 < b["x"] < lx1 - 0.2 * b["sz"]:
                    split = k
                    break
                lx0 = min(lx0, b["x"])
                lx1 = max(lx1, b["right"])
            if split is not None:
                left = run[:split]
                # Require tail to be monotonically non-decreasing in x and cover
                # the entire remainder so unshifted glyphs never stay colliding.
                tail = [run[split]]
                for k in range(split + 1, len(run)):
                    if run[k]["x"] >= tail[-1]["x"] - 0.1:
                        tail.append(run[k])
                    else:
                        break
                if split + len(tail) != len(run):
                    i = j
                    continue
                # A spacing operator can backtrack into preceding prose after an
                # inline script. Its fallback advance is not evidence of ink:
                # require an actual clash between traced glyphs on the two sides.
                if not any(
                    min(a["right"], b["right"]) - max(a["x"], b["x"]) > 0.1 * b["sz"]
                    for a in left if a["char"]
                    for b in tail if b["char"]
                ):
                    i = j
                    continue
                if any(b["char"] in "\u02c6\u02c7\u02dc\u02c9\u02d9\u0300\u0301\u0302\u0303\u0304\u0305\u0307\u0308\u0332\u20d7" for b in run if b["char"]):
                    i = j
                    continue
                # Guard: only unwrap translated CJK prose (never touch out-of-order
                # English/math/PUA glyph streams drawn in separate passes).
                if (not any(_wide(b["char"]) for b in left if b["char"])
                        or not any(_wide(b["char"]) for b in tail if b["char"])
                        or any(b["char"] and 0xE000 <= ord(b["char"]) < 0xF900 for b in run)):
                    i = j
                    continue
                tx0 = min(b["x"] for b in tail)
                tx1 = max(b["right"] for b in tail)
                left_w = lx1 - lx0
                tail_w = tx1 - tx0
                total_w = left_w + tail_w
                cy = sum(b["y"] for b in left) / len(left)
                src_hits = [s for s in src_lines if abs(sum(g["y"] for g in s) / len(s) - cy) <= 8.0]
                src_span = None
                for s in src_hits:
                    sx0, sx1 = min(g["x"] for g in s), max(g["right"] for g in s)
                    if min(sx1, lx1) - max(sx0, lx0) >= 0.3 * min(lx1 - lx0, sx1 - sx0):
                        src_span = (sx0, sx1) if src_span is None else (min(src_span[0], sx0), max(src_span[1], sx1))
                if src_span is not None and total_w > 1.0:
                    sx0, sx1 = src_span
                    margin = 24.0
                    centered = abs(sx0 - (page_w - sx1)) <= 24.0
                    avail_x0 = max(margin, min(lx0, sx0) - 24.0)
                    avail_x1 = min(page_w - margin, max(lx1, sx1) + 24.0)
                    avail_w = max(1.0, avail_x1 - avail_x0)
                    # Only scale down gently if still wider than the line.
                    scale = min(1.0, (sx1 - sx0) / total_w) if total_w > sx1 - sx0 else 1.0
                    if total_w > sx1 - sx0 and total_w <= avail_w:
                        # Prefer keeping 100% font size when page margins allow up to +24pt.
                        scale = 1.0
                    if scale >= 0.78:
                        eff_w = total_w * scale
                        if centered:
                            new_x0 = (sx0 + sx1) * 0.5 - eff_w * 0.5
                            new_x0 = max(avail_x0, min(new_x0, avail_x1 - eff_w))
                        else:
                            new_x0 = max(avail_x0, min(min(lx0, sx0), avail_x1 - eff_w))
                        base_y = left[0]["y_pdf"]
                        for group_idx, (grp, gx0, offset_w) in enumerate(((left, lx0, 0.0), (tail, tx0, left_w * scale))):
                            for b in grp:
                                nx = new_x0 + offset_w + (b["x"] - gx0) * scale
                                ny = base_y if group_idx == 1 else b["y_pdf"]
                                m = b["m"]
                                pos = b["pos"]
                                body = m.group("body")
                                new_body = (
                                    body[:pos.start("x")] + _num(nx) + b" " + _num(ny)
                                    + body[pos.end("y"):]
                                )
                                head = data[m.start():m.start("body")]
                                if scale < 0.999:
                                    s0, s1 = m.start("size") - m.start(), m.end("size") - m.start()
                                    head = head[:s0] + _num(b["sz"] * scale, 3) + head[s1:]
                                repl = head + new_body + data[m.end("body"):m.end()]
                                edits.append((m.start(), m.end(), repl))
        i = j
    if not edits:
        return data, 0
    edits.sort()
    out, at = [], 0
    for start, end, repl in edits:
        if start < at:
            continue
        out.append(data[at:start])
        out.append(repl)
        at = end
    out.append(data[at:])
    return b"".join(out), len(edits)


def _trace_lines(page):
    """Build column-separated baseline spans from texttrace ink geometry."""
    glyphs = []
    for span in page.get_texttrace():
        if span.get("type") == 3:
            continue
        size = float(span.get("size") or 0)
        if size <= 0:
            continue
        for code, _gid, origin, box in span["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            glyphs.append({
                "char": ch, "x0": float(box[0]), "x1": float(box[2]),
                "oy": float(origin[1]), "iy0": float(box[1]), "iy1": float(box[3]),
                "sz": size,
            })
    glyphs.sort(key=lambda g: (round(g["oy"] / 1.2), g["x0"]))
    lines = []
    for g in glyphs:
        if lines:
            last = lines[-1][-1]
            if (abs(g["oy"] - last["oy"]) <= 1.2
                    and g["x0"] - last["x1"] <= max(12.0, 1.5 * max(g["sz"], last["sz"]))):
                lines[-1].append(g)
                continue
        lines.append([g])
    out = []
    for grp in lines:
        out.append({
            "x0": min(g["x0"] for g in grp), "x1": max(g["x1"] for g in grp),
            "oy": sum(g["oy"] for g in grp) / len(grp),
            "iy0": min(g["iy0"] for g in grp), "iy1": max(g["iy1"] for g in grp),
            "sz": max(g["sz"] for g in grp),
            "has_cjk": any(_wide(g["char"]) for g in grp),
        })
    return out


def _fix_underlines(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Shift thin dark fill-rect underlines down to match shifted CJK baselines."""
    height = target_page.rect.height
    src_lines = _trace_lines(source_page)
    tgt_lines = _trace_lines(target_page)
    if not src_lines or not tgt_lines:
        return data, 0
    edits = []
    for m in _UNDERLINE.finditer(data):
        chunk = m.group(0)
        if b"BT" in chunk or b" cm" in chunk or _STROKE_OP.search(chunk):
            continue
        if not _DARK_FILL.search(m.group("pre")):
            continue
        x, y_pdf, w, h = (float(m.group(k)) for k in ("x", "y", "w", "h"))
        if w < 0:
            x += w
            w = -w
        if h < 0:
            y_pdf += h
            h = -h
        if not (12.0 <= w <= 260.0 and 0.2 <= h <= 2.0):
            continue
        ry0 = height - (y_pdf + h)
        rx0, rx1 = x, x + w
        # Require a unique source line whose baseline sits just above the rule.
        src_hits = [
            s for s in src_lines
            if 0.2 <= ry0 - s["oy"] <= 3.5
            and min(s["x1"], rx1) - max(s["x0"], rx0) >= 0.6 * w
            and abs(s["x0"] - rx0) <= 6.0 and abs(s["x1"] - rx1) <= 10.0
        ]
        if len(src_hits) != 1:
            continue
        sl = src_hits[0]
        # Match a unique CJK target line shifted downward relative to source.
        tgt_hits = [
            t for t in tgt_lines
            if t["has_cjk"] and abs(t["oy"] - sl["oy"]) <= 5.5
            and min(t["x1"], rx1) - max(t["x0"], rx0) >= 0.5 * w
            and t["oy"] - sl["oy"] >= 1.0 and ry0 < t["oy"] + 0.5
        ]
        if len(tgt_hits) != 1:
            continue
        tl = tgt_hits[0]
        new_y0 = max(tl["oy"] + max(0.9, ry0 - sl["oy"]), tl["iy1"] + 0.75)
        below = [
            t["iy0"] for t in tgt_lines
            if t is not tl and t["oy"] > tl["oy"] + 2.0
            and min(t["x1"], max(rx1, tl["x1"])) - max(t["x0"], min(rx0, tl["x0"])) > 2.0
        ]
        if below:
            new_y0 = min(new_y0, min(below) - h - 0.6)
        if new_y0 - ry0 < 0.8:
            continue
        # Widen slightly only if the translated heading stays isolated on its row.
        nx0, nx1 = rx0, rx1
        if tl["x1"] - tl["x0"] <= 1.6 * w:
            cand_x0, cand_x1 = min(rx0, tl["x0"]), max(rx1, tl["x1"])
            same_row_other = any(
                t is not tl and abs(t["oy"] - tl["oy"]) <= 4.0
                and min(t["x1"], cand_x1 + 2.0) - max(t["x0"], cand_x0 - 2.0) > 0
                for t in tgt_lines
            )
            if not same_row_other:
                nx0, nx1 = cand_x0, cand_x1
        new_y_pdf = height - (new_y0 + h)
        repl = (
            data[m.start():m.start("x")]
            + _num(nx0) + b" " + _num(new_y_pdf) + b" " + _num(nx1 - nx0) + b" " + _num(h)
            + data[m.end("h"):m.end()]
        )
        edits.append((m.start(), m.end(), repl))
    if not edits:
        return data, 0
    edits.sort()
    out, at = [], 0
    for start, end, repl in edits:
        if start < at:
            continue
        out.append(data[at:start])
        out.append(repl)
        at = end
    out.append(data[at:])
    return b"".join(out), len(edits)


def _gutter_shifts(source_page, target_page):
    """Shift translated right-column lines back across a two-column gutter.

    Some multi-column paragraphs (commonly IEEE page-1 introductions) get shifted
    25-45pt left of the right column edge across the empty center gutter, colliding
    with the left column. Detect a genuine vertical gutter on the source page and
    snap offending CJK lines back to the right column edge without exceeding it.
    """
    src_lines = []
    for block in source_page.get_text("dict")["blocks"]:
        for ln in block.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            if x1 - x0 < 10.0:
                continue
            src_lines.append((x0, y0, x1, y1))
    pw = source_page.rect.width
    # Require a multi-column layout with clear left and right columns.
    left_cands = [l for l in src_lines if l[2] < pw * 0.54 and l[0] < pw * 0.25]
    right_cands = [l for l in src_lines if l[0] > pw * 0.46 and l[2] > pw * 0.72]
    if len(left_cands) < 4 or len(right_cands) < 4:
        return []
    # Find dominant right-column left edge and left-column right edge.
    def _mode(vals):
        bins: dict[int, list[float]] = {}
        for v in vals:
            k = round(v)
            bins.setdefault(k, []).append(v)
        best = max(bins.values(), key=len)
        return (sum(best) / len(best), len(best))

    right_x0, r_cnt = _mode([l[0] for l in right_cands])
    left_x1, l_cnt = _mode([l[2] for l in left_cands])
    left_x0, _ = _mode([l[0] for l in left_cands])
    if r_cnt < 4 or l_cnt < 4 or right_x0 - left_x1 < 7.0:
        return []
    col_right = max(l[2] for l in right_cands if abs(l[0] - right_x0) <= 4.0)
    shifts = []
    for block in target_page.get_text("dict")["blocks"]:
        for ln in block.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt or not any(_wide(ch) for ch in txt):
                continue
            rx0, ry0, rx1, ry1 = ln["bbox"]
            cy = (ry0 + ry1) * 0.5
            # Must start well left of the right column (crossing the gutter) while ending inside it.
            if not (left_x1 - 52.0 <= rx0 < left_x1 + 2.0 and rx0 <= right_x0 - 8.0 and rx1 > right_x0 + 60.0 and rx1 <= col_right + 6.0):
                continue
            # Never touch a line starting near the left column margin.
            if abs(rx0 - left_x0) <= 8.0:
                continue
            # Confirm source actually has an empty gutter here (no spanning title/formula/table).
            if any(l[0] < right_x0 - 1.5 and l[2] > left_x1 + 1.5 and l[1] - 4.0 <= cy <= l[3] + 4.0
                   for l in src_lines):
                continue
            # Confirm source has right-column prose at this vertical band.
            if not any(abs(l[0] - right_x0) <= 4.0 and l[1] - 10.0 <= cy <= l[3] + 10.0
                       for l in right_cands):
                continue
            dx = right_x0 - rx0
            if rx1 + dx > col_right + 6.0:
                dx = max(0.0, col_right + 4.0 - rx1)
            if dx < 6.0:
                continue
            shifts.append({
                "anchor": rx0, "end": rx1,
                "dy0": ry0 - 0.5, "dy1": ry1 + 0.5,
                "dx": dx, "gap": dx, "desired": 0.0,
            })
    return shifts


def _drop_stale_link_underlines(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Remove English-coordinate URI hyperlink underline strokes displaced by CJK translation."""
    links = [lk["from"] for lk in source_page.get_links() if lk.get("kind") == 2]
    if not links:
        return data, 0
    import link_strokes
    data, relocated = link_strokes.relocate(data, source_page, target_page)
    height = target_page.rect.height
    tgt_lines = _trace_lines(target_page)
    drops = []
    for m in _LINK_STROKE.finditer(data):
        chunk = m.group(0)
        if b"BT" in chunk or chunk.count(b" m ") != 1 or chunk.count(b" l ") != 1:
            continue
        tx = float(m.group("tx") or 0.0)
        ty = float(m.group("ty") or 0.0)
        x0, y0 = float(m.group("x0")) + tx, float(m.group("y0")) + ty
        x1, y1 = float(m.group("x1")) + tx, float(m.group("y1")) + ty
        if abs(y1 - y0) > 0.6:
            continue
        rx0, rx1 = min(x0, x1), max(x0, x1)
        w = rx1 - rx0
        if not (12.0 <= w <= 320.0):
            continue
        ry = height - ((y0 + y1) * 0.5)
        probe = pymupdf.Rect(rx0 - 2.0, ry - 11.0, rx1 + 2.0, ry + 2.0)
        if not any(lk.intersects(probe) for lk in links):
            continue
        # Keep intact only if untranslated non-CJK text still sits cleanly right above it.
        above = [
            t for t in tgt_lines
            if not t["has_cjk"] and 0.2 <= ry - t["oy"] <= 4.5
            and min(t["x1"], rx1) - max(t["x0"], rx0) >= 0.4 * w
        ]
        cutting_cjk = any(
            t["has_cjk"] and (abs(t["oy"] - ry) <= 6.5 or (t["iy0"] - 1.0 <= ry <= t["iy1"] + 1.0))
            and min(t["x1"], rx1) - max(t["x0"], rx0) >= 6.0
            for t in tgt_lines
        )
        if cutting_cjk or not above:
            drops.append((m.start(), m.end()))
    if not drops:
        return data, relocated
    drops.sort()
    out, at = [], 0
    for start, end in drops:
        if start < at:
            continue
        out.append(data[at:start])
        at = end
    out.append(data[at:])
    return b"".join(out), len(drops) + relocated


def _apply_glyph_moves(data: bytes, height: float, moves) -> tuple[bytes, int]:
    """Apply explicit (dx, dy_pdf, predicate) shifts to standalone glyph blocks."""
    first_bt = data.find(b"BT")
    if first_bt < 0 or not moves:
        return data, 0
    edits = []
    for m in _GLYPH_BLOCK.finditer(data):
        pos = _POS.search(m.group("body"))
        if not pos:
            continue
        x, y_pdf = float(pos.group("x")), float(pos.group("y"))
        sz = float(m.group("size"))
        y = height - y_pdf
        dx = 0.0
        dy_pdf = 0.0
        for mx, my, pred in moves:
            if pred(x, y, sz):
                dx += mx
                dy_pdf += my
        if abs(dx) < 1e-4 and abs(dy_pdf) < 1e-4:
            continue
        body = m.group("body")
        new_body = (
            body[:pos.start("x")] + _num(x + dx) + b" " + _num(y_pdf + dy_pdf)
            + body[pos.end("y"):]
        )
        repl = data[m.start():m.start("body")] + new_body + data[m.end("body"):m.end()]
        edits.append((m.start(), m.end(), repl))
    if not edits:
        return data, 0
    edits.sort()
    out, at = [], 0
    for start, end, repl in edits:
        if start < at:
            continue
        out.append(data[at:start])
        out.append(repl)
        at = end
    out.append(data[at:])
    return b"".join(out), len(edits)


def _fix_banner_lines(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Re-center translated lines inside two-rule horizontal banner boxes."""
    rules = []
    for dr in drawing_bounds.paths(source_page):
        r = dr["rect"]
        if r.width <= 250.0 or r.height > 3.0:
            continue
        col = dr.get("fill") or dr.get("color")
        if not col or not isinstance(col, (tuple, list)) or max(col) > 0.35:
            continue
        rules.append(r)
    if len(rules) < 2:
        return data, 0
    rules.sort(key=lambda r: (r.y0, r.x0))
    boxes = []
    for i, top in enumerate(rules):
        for bot in rules[i + 1:]:
            if bot.y0 - top.y1 < 20.0:
                continue
            if bot.y0 - top.y1 > 65.0:
                break
            if abs(top.x0 - bot.x0) <= 6.0 and abs(top.x1 - bot.x1) <= 6.0:
                boxes.append((min(top.x0, bot.x0), top.y1, max(top.x1, bot.x1), bot.y0))
                break
    if not boxes:
        return data, 0
    src_lines = []
    for blk in source_page.get_text("dict")["blocks"]:
        for ln in blk.get("lines", ()):
            if "".join(sp["text"] for sp in ln["spans"]).strip():
                src_lines.append(ln["bbox"])
    tgt_lines = []
    for blk in target_page.get_text("dict")["blocks"]:
        for ln in blk.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if txt and any(_wide(c) for c in txt):
                tgt_lines.append(ln["bbox"])
    height = target_page.rect.height
    moves = []
    for bx0, by0, bx1, by1 in boxes:
        box_cx = 0.5 * (bx0 + bx1)
        s_in = [r for r in src_lines if r[0] >= bx0 - 4.0 and r[2] <= bx1 + 4.0 and r[1] >= by0 - 4.0 and r[3] <= by1 + 4.0]
        if not s_in:
            continue
        if not all(abs(0.5 * (r[0] + r[2]) - box_cx) <= 16.0 for r in s_in):
            continue
        t_in = [r for r in tgt_lines if r[0] >= bx0 - 6.0 and r[2] <= bx1 + 6.0 and r[1] >= by0 - 4.0 and r[3] <= by1 + 6.0]
        if not t_in:
            continue
        t_trace = _trace_lines(target_page)
        def _ink_bounds(r):
            rx0, ry0, rx1, ry1 = r
            hits = [
                tl for tl in t_trace
                if tl["has_cjk"] and tl["iy1"] >= ry0 - 2.0 and tl["iy0"] <= ry1 + 2.0
                and min(tl["x1"], rx1) - max(tl["x0"], rx0) >= 0.4 * max(1.0, rx1 - rx0)
            ]
            if hits:
                return min(h["iy0"] for h in hits), max(h["iy1"] for h in hits)
            return ry0 + 2.0, ry1 - 2.0

        t_in.sort(key=lambda r: r[1])
        inks = [_ink_bounds(r) for r in t_in]
        ups = [0.0] * len(t_in)
        # Ensure bottom line ink clears the bottom rule, tightening inter-line
        # spacing gently before touching the top rule clearance.
        bot_i = len(t_in) - 1
        bot_iy1 = inks[bot_i][1]
        if bot_iy1 > by1 - 1.5:
            ups[bot_i] = min(3.5, bot_iy1 - (by1 - 1.5))
            if len(t_in) >= 2:
                prev_iy0, prev_iy1 = inks[bot_i - 1]
                max_up_no_move = max(0.0, (inks[bot_i][0] - prev_iy1) - 0.8)
                need_prev = max(0.0, ups[bot_i] - max_up_no_move)
                slack_top = max(0.0, inks[0][0] - (by0 + 1.0))
                if need_prev > slack_top:
                    # Keep minimum 0.8pt gap between lines and top clearance.
                    ups[bot_i] = max_up_no_move + slack_top
                    ups[bot_i - 1] = slack_top
                else:
                    ups[bot_i - 1] = need_prev
                    if len(t_in) >= 3:
                        for k in range(bot_i - 2, -1, -1):
                            g_ok = max(0.0, (inks[k + 1][0] - inks[k][1]) - 0.8)
                            ups[k] = min(slack_top, max(0.0, ups[k + 1] - g_ok))
        for idx, (rx0, ry0, rx1, ry1) in enumerate(t_in):
            dx = 0.0
            tcx = 0.5 * (rx0 + rx1)
            if abs(tcx - box_cx) >= 6.0:
                cand_dx = box_cx - tcx
                if rx0 + cand_dx >= bx0 + 2.0 and rx1 + cand_dx <= bx1 - 2.0:
                    dx = cand_dx
            up = ups[idx]
            if abs(dx) >= 1.0 or up >= 0.3:
                moves.append((
                    dx,
                    up,
                    lambda x, y, _sz, x0=rx0 - 0.8, x1=rx1 + 0.8, y0=ry0 - 0.5, y1=ry1 + 4.0: (
                        x0 <= x <= x1 and y0 <= y <= y1
                    ),
                ))
    return _apply_glyph_moves(data, height, moves)


def _fix_bracket_callouts(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Restore drifted giant decorative bracket glyphs and clear adjacent callouts."""
    brackets = frozenset("[]{}()")

    def _big_brackets(page):
        out = []
        for sp in page.get_texttrace():
            sz = float(sp.get("size") or 0.0)
            if sz < 22.0 or sp.get("type") == 3:
                continue
            for code, _gid, origin, box in sp["chars"]:
                ch = chr(code) if 0 <= code <= 0x10FFFF else ""
                if ch in brackets:
                    out.append({
                        "char": ch, "sz": sz,
                        "x0": float(box[0]), "y0": float(box[1]),
                        "x1": float(box[2]), "y1": float(box[3]),
                        "ox": float(origin[0]), "oy": float(origin[1]),
                        "y_mid": 0.5 * (float(box[1]) + float(box[3])),
                    })
        return out

    src_b = _big_brackets(source_page)
    if not src_b:
        return data, 0
    tgt_b = _big_brackets(target_page)
    if not tgt_b:
        return data, 0
    used = set()
    pairs = []
    for tb in tgt_b:
        best = None
        for idx, sb in enumerate(src_b):
            if idx in used or sb["char"] != tb["char"]:
                continue
            if abs(sb["y_mid"] - tb["y_mid"]) > 18.0 or abs(sb["sz"] - tb["sz"]) > 8.0:
                continue
            dist = abs(sb["x0"] - tb["x0"]) + abs(sb["y_mid"] - tb["y_mid"])
            if abs(sb["x0"] - tb["x0"]) <= 180.0 and (best is None or dist < best[0]):
                best = (dist, idx, sb)
        if best is not None:
            used.add(best[1])
            pairs.append((best[2], tb))
    if not pairs:
        return data, 0

    height = target_page.rect.height
    page_w = target_page.rect.width
    moves = []
    # Collect non-bracket line spans from texttrace so merged bracket chars never skew x1.
    glyphs = []
    for sp in target_page.get_texttrace():
        sz = float(sp.get("size") or 0.0)
        if sp.get("type") == 3 or sz >= 22.0:
            continue
        for code, _gid, origin, box in sp["chars"]:
            ch = chr(code) if 0 <= code <= 0x10FFFF else ""
            if ch.strip():
                glyphs.append({
                    "x0": float(box[0]), "x1": float(box[2]),
                    "y0": float(box[1]), "y1": float(box[3]),
                    "ox": float(origin[0]), "oy": float(origin[1]), "sz": sz,
                })
    glyphs.sort(key=lambda g: (round(g["oy"] / 2.0), g["x0"]))
    lines = []
    for g in glyphs:
        if lines and abs(g["oy"] - lines[-1][-1]["oy"]) <= 2.5 and -2.0 <= g["x0"] - lines[-1][-1]["x1"] <= 14.0:
            lines[-1].append(g)
        else:
            lines.append([g])

    moved_lines = set()
    for sb, tb in pairs:
        dx_b = sb["x0"] - tb["x0"]
        if abs(dx_b) >= 1.5:
            moves.append((
                dx_b,
                0.0,
                lambda x, y, sz, ox=tb["ox"], oy=tb["oy"]: (
                    sz >= 22.0 and abs(x - ox) <= 1.2 and abs(y - oy) <= 2.0
                ),
            ))
        if sb["char"] not in "[{":
            continue
        for li, grp in enumerate(lines):
            if li in moved_lines:
                continue
            lx0 = min(g["x0"] for g in grp)
            lx1 = max(g["x1"] for g in grp)
            ly0 = min(g["y0"] for g in grp)
            ly1 = max(g["y1"] for g in grp)
            loy = sum(g["oy"] for g in grp) / len(grp)
            if ly1 < sb["y0"] + 2.0 or ly0 > sb["y1"] - 2.0:
                continue
            if not (sb["x0"] - 4.0 <= lx0 <= sb["x1"] + 2.5):
                continue
            dx_c = (sb["x1"] + 3.5) - lx0
            max_dx = max(0.0, (page_w - 22.0) - lx1)
            dx_c = min(dx_c, max_dx)
            if dx_c < 0.5:
                continue
            moved_lines.add(li)
            moves.append((
                dx_c,
                0.0,
                lambda x, y, sz, x0=lx0 - 0.8, x1=lx1 + 0.8, y0=loy - 3.0, y1=loy + 3.0: (
                    sz < 20.0 and x0 <= x <= x1 and y0 <= y <= y1
                ),
            ))
    return _apply_glyph_moves(data, height, moves)


_LIST_ITEM_START = re.compile(r"^(?:\d{1,3}|[A-Za-z]|[ivxIVX]{1,4})[.)—–-]")
_SINGLE_HEX_TJ = re.compile(rb"<([0-9A-Fa-f]{2,4})>\s*Tj\b")


def _strip_zwsp(data: bytes, target_page) -> tuple[bytes, int]:
    """Remove standalone zero-width space (U+200B) glyph blocks from PDF streams.

    Soft break opportunities inserted into long URLs before BabelDOC layout allow
    natural line wrapping, and once positioned they have zero visual width; strip
    them post-layout so exported PDFs and readers copy pure URLs.
    """
    zwsp = []
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        for code, gid, origin, box in sp["chars"]:
            if code == 0x200B and abs(float(box[2]) - float(box[0])) <= 0.5:
                zwsp.append((float(origin[0]), float(origin[1]), int(gid)))
    if not zwsp:
        return data, 0
    height = target_page.rect.height
    drops = []
    for m in _GLYPH_BLOCK.finditer(data):
        body = m.group("body")
        hx = _SINGLE_HEX_TJ.search(body)
        if not hx or len(_SINGLE_HEX_TJ.findall(body)) != 1:
            continue
        pos = _POS.search(body)
        if not pos:
            continue
        x = float(pos.group("x"))
        y = height - float(pos.group("y"))
        cid = int(hx.group(1), 16)
        if any(abs(x - zx) <= 0.4 and abs(y - zy) <= 0.4 and cid == zg for zx, zy, zg in zwsp):
            drops.append((m.start(), m.end()))
    if not drops:
        return data, 0
    drops.sort()
    out, at = [], 0
    for start, end in drops:
        if start < at:
            continue
        out.append(data[at:start])
        at = end
    out.append(data[at:])
    return b"".join(out), len(drops)


def _fix_inline_math_overlaps(data: bytes, target_page) -> tuple[bytes, int]:
    """Push CJK prose right when it collides with a preceding inline math/script run.

    BabelDOC occasionally underestimates the advance width of an inline formula
    (for example `10^{-20}` or `v_hat in (Z_q^256)^k`), placing the following
    CJK clause directly on top of the superscript/formula tail while leaving a
    wide blank gap further along the same line.
    """
    glyphs = []
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        sz = float(sp.get("size") or 0.0)
        if sz <= 0:
            continue
        for code, _gid, origin, box in sp["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            glyphs.append({
                "ch": ch, "sz": sz, "is_cjk": _wide(ch) and ch not in _NON_HAN_WIDE,
                "x0": float(box[0]), "x1": float(box[2]),
                "y0": float(box[1]), "y1": float(box[3]),
                "ox": float(origin[0]), "oy": float(origin[1]),
            })
    if len(glyphs) < 3:
        return data, 0
    # Cluster into line bands tolerant of sub/superscript offsets (~0.45 em).
    bands: list[list[dict]] = []
    for g in sorted(glyphs, key=lambda g: (g["oy"], g["x0"])):
        if bands:
            ref_y = bands[-1][0]["oy"]
            ref_sz = max(x["sz"] for x in bands[-1])
            if abs(g["oy"] - ref_y) <= max(4.2, 0.45 * max(ref_sz, g["sz"])):
                bands[-1].append(g)
                continue
        bands.append([g])
    page_w = target_page.rect.width
    moves = []
    for band in bands:
        cjk_gs = [g for g in band if g["is_cjk"]]
        math_gs = [g for g in band if not g["is_cjk"]]
        if not cjk_gs or not math_gs:
            continue
        # Group colliding CJK glyphs by earliest colliding math glyph extent.
        cjk_gs.sort(key=lambda g: g["x0"])
        best_push = None
        for cg in cjk_gs:
            # CJK fullwidth closing/separator punctuation carries ~0.5em empty left
            # sidebearing, so require a deeper horizontal collision before pushing.
            min_ov = 2.6 if cg["ch"] in "，。、；：））」』】！？" else 1.8
            c_hits = [
                mg for mg in math_gs
                if min(mg["x1"], cg["x1"]) - max(mg["x0"], cg["x0"]) >= min_ov
                and min(mg["y1"], cg["y1"]) - max(mg["y0"], cg["y0"]) >= 1.5
                and mg["x0"] < cg["x0"] - 0.5
                # Nested closing delimiters share sidebearings, not a math tail.
                and not (mg['ch'] in '])}' and cg['ch'] in '）」』】'
                         and abs(mg['oy'] - cg['oy']) < .1 * cg['sz']
                         and mg['x1'] - cg['x0'] <= .35 * cg['sz'])
                and (mg["sz"] <= 0.82 * cg["sz"] or any(
                    om["x0"] < mg["x0"] and mg["x0"] - om["x1"] <= 4.0 and om["sz"] <= 1.05 * cg["sz"]
                    for om in math_gs if om is not mg
                ))
            ]
            if not c_hits:
                continue
            # Expand contiguous math expression both right and left so multi-token
            # inline formulas (e.g. `v_hat in (Z_q^256)^k`) stay completely locked.
            m_left = min(h["x0"] for h in c_hits)
            m_right = max(mg["x1"] for mg in c_hits)
            formula_ids = {id(h) for h in c_hits}
            expanded = True
            while expanded:
                expanded = False
                for mg in math_gs:
                    if id(mg) in formula_ids:
                        continue
                    if mg["x0"] <= m_right + 2.5 and mg["x1"] > m_right + 0.1 and mg["x0"] >= m_left - 1.0:
                        if min(mg["y1"], cg["y1"]) - max(mg["y0"], cg["y0"]) >= 0.5:
                            if mg["x0"] - m_right > 1.8 and not mg["sz"] <= 0.82 * cg["sz"]:
                                continue
                            m_right = max(m_right, mg["x1"])
                            formula_ids.add(id(mg))
                            expanded = True
                    elif mg["x1"] >= m_left - 3.6 and mg["x0"] < m_left - 0.1:
                        if min(mg["y1"], cg["y1"]) - max(mg["y0"], cg["y0"]) >= 0.5:
                            if m_left - mg["x1"] > 3.5 and not mg["sz"] <= 0.82 * cg["sz"]:
                                continue
                            m_left = min(m_left, mg["x0"])
                            formula_ids.add(id(mg))
                            expanded = True
            # Pull back to any earlier CJK glyph colliding with the left side of the expanded formula.
            anchor_cg = cg
            for prev_cg in cjk_gs:
                if prev_cg["x0"] < anchor_cg["x0"] and prev_cg["x0"] >= m_left - 8.0 and prev_cg["x1"] > m_left + 1.8:
                    if min(prev_cg["y1"], anchor_cg["y1"]) - max(prev_cg["y0"], anchor_cg["y0"]) >= 1.5:
                        anchor_cg = prev_cg
            dx = (m_right + (0.6 if anchor_cg["ch"] in "，。、；：" else 1.8)) - anchor_cg["x0"]
            if dx <= 0.8:
                continue
            if best_push is None or anchor_cg["x0"] < best_push[0]:
                best_push = (anchor_cg["x0"], dx, formula_ids, m_left, m_right)
        if best_push is None:
            continue
        start_x, dx, formula_ids, m_left, m_right = best_push
        # Keep every glyph of the overlapping source formula anchored in place.
        fixed_ids = set(formula_ids)
        for mg in math_gs:
            if m_left - 1.0 <= mg["x0"] <= m_right + 0.5 and mg["x1"] <= m_right + 0.8:
                fixed_ids.add(id(mg))
        ordered = sorted(band, key=lambda g: g["x0"])
        tail_gs = [g for g in ordered if g["x0"] >= start_x - 0.4 and id(g) not in fixed_ids]
        if not tail_gs:
            continue
        stop_idx = len(tail_gs)
        for idx, (g1, g2) in enumerate(zip(tail_gs, tail_gs[1:]), 1):
            gap = g2["x0"] - g1["x1"]
            if gap >= max(10.0, dx + 2.0):
                stop_idx = idx
                break
        move_gs = tail_gs[:stop_idx]
        # A superscript can be assigned to the preceding line band. Do not
        # move its base alone, even when the original collision is far away.
        band_ids = {id(g) for g in band}
        if any(not base['is_cjk'] and base['ch'].isalnum()
               and any(id(s) not in band_ids and not s['is_cjk']
                       and .45 * base['sz'] <= s['sz'] <= .85 * base['sz']
                       and abs(s['x0'] - base['x1']) <= .25 * base['sz']
                       and .15 * base['sz'] <= abs(s['oy'] - base['oy']) <= .65 * base['sz']
                       for s in glyphs)
               for base in move_gs):
            continue
        moved_end = max(g["x1"] for g in move_gs)
        if moved_end + dx > page_w - 18.0:
            dx_avail = (page_w - 18.0) - moved_end
            if dx_avail < max(2.0, dx * 0.5):
                continue
            dx = dx_avail
        pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in move_gs)
        moves.append((
            dx,
            0.0,
            lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset),
        ))
    return _apply_glyph_moves(data, target_page.rect.height, moves)


def _rescale_glyph_line(data: bytes, height: float, specs) -> tuple[bytes, int]:
    """Rescale & reposition standalone glyph blocks described by `specs`."""
    if not specs or data.find(b"BT") < 0:
        return data, 0
    edits = []
    for m in _GLYPH_BLOCK.finditer(data):
        pos = _POS.search(m.group("body"))
        if not pos:
            continue
        x, y_pdf = float(pos.group("x")), float(pos.group("y"))
        sz = float(m.group("size"))
        y = height - y_pdf
        for sp in specs:
            # Also match specs strictly on the glyph's own old_oy so neighboring
            # table lines whose vertical bboxes overlap never cross-match.
            if (sp["x0"] - 0.8 <= x <= sp["x1"] + 0.8
                    and abs(y - sp["old_oy"]) <= max(1.8, 0.35 * sp["old_sz"])
                    and abs(sz - sp["old_sz"]) <= 0.45):
                sc = sp["new_sz"] / sp["old_sz"]
                nx = sp.get("new_x0", sp["anchor_x"]) + (x - sp["anchor_x"]) * sc
                # An echoed label is one line on the printed baseline.
                ny_pdf = height - (sp["new_oy"] + (0.0 if "new_x0" in sp else (y - sp["old_oy"]) * sc))
                body = m.group("body")
                new_body = (
                    body[:pos.start("x")] + _num(nx) + b" " + _num(ny_pdf)
                    + body[pos.end("y"):]
                )
                head = data[m.start():m.start("body")]
                s0, s1 = m.start("size") - m.start(), m.end("size") - m.start()
                head = head[:s0] + _num(sz * sc, 3) + head[s1:]
                edits.append((m.start(), m.end(), head + new_body + data[m.end("body"):m.end()]))
                break
    if not edits:
        return data, 0
    edits.sort()
    out, at = [], 0
    for start, end, repl in edits:
        if start < at:
            continue
        out.append(data[at:start])
        out.append(repl)
        at = end
    out.append(data[at:])
    return b"".join(out), len(edits)


def _echoed_label_specs(source_page, target_lines) -> tuple[list[dict], set]:
    """Printed size for table labels that the model left as they were.

    `Tacotron2` or `Pre-net` comes back in the wider fallback font, shrunk to
    the width of the original ink. The cell around it has room for more.
    """
    import table_cells
    flat, upright = table_cells.ruled_lines(source_page)
    labels = []
    for b in source_page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for ln in b.get("lines", ()):
            ink = [(c, sp["size"]) for sp in ln["spans"] for c in sp["chars"] if c["c"].strip()]
            if ink and tuple(ln["dir"]) == (1.0, 0.0):
                text = "".join(c["c"] for sp in ln["spans"] for c in sp["chars"]).strip()
                labels.append((min(c["bbox"][0] for c, _ in ink), max(c["bbox"][2] for c, _ in ink),
                               ink[0][0]["origin"][1], max(sz for _, sz in ink), text))
    specs, done = [], set()
    for ln in target_lines:
        plain = ln["txt"].replace("\u2011", "-")
        # Names only: a value keeps the size of the row it was fitted into.
        if not plain.isascii() or not 2 <= len(plain) <= 20 or not re.search(r"[A-Za-z]{2}", plain):
            continue
        own = [l for l in labels if l[4] == plain and abs(l[0] - ln["x0"]) <= 8.0 and abs(l[2] - ln["oy"]) <= 6.0]
        if len(own) != 1 or ln["sz"] > 0.90 * own[0][3]:
            continue
        x0, x1, oy, size, _ = own[0]
        cy = oy - 0.35 * size
        # The cell: rules at the sides, the ends of the rules above and below, neighbours on the row.
        over = [r for r in flat if r[0] - 1 <= x0 and x1 <= r[1] + 1 and r[2] < cy and cy - r[2] < 12 * size]
        under = [r for r in flat if r[0] - 1 <= x0 and x1 <= r[1] + 1 and r[2] > cy and r[2] - cy < 12 * size]
        if not over or not under:
            continue
        left, right = max(over, key=lambda r: r[2])[:2]
        row = [l for l in labels if l is not own[0] and abs(l[2] - oy) < size]
        left = max([left] + [v[0] for v in upright if v[0] <= x0 + 1 and v[1] - 1 <= cy <= v[2] + 1]
                   + [l[1] + 1 for l in row if l[1] <= x0 + 1])
        right = min([right] + [v[0] for v in upright if v[0] >= x1 - 1 and v[1] - 1 <= cy <= v[2] + 1]
                    + [l[0] - 1 for l in row if l[0] >= x1 - 1])
        width = ln["x1"] - ln["x0"]
        scale = size / ln["sz"]
        # Centered columns share their middle, not their left edge.
        centered = any(abs((l[0] + l[1]) - (x0 + x1)) < 2.0 and abs(l[0] - x0) > 1.5
                       and 0.5 * size < abs(l[2] - oy) < 12 * size for l in labels)
        if centered:
            room = 2 * min((x0 + x1) / 2 - left, right - (x0 + x1) / 2) - 2.5
            scale = min(scale, room / width)
            new_x0 = 0.5 * (x0 + x1) - 0.5 * width * scale
        else:
            scale = min(scale, (right - 1.0 - x0) / width)
            new_x0 = ln["x0"]
        if scale < 1.05:
            continue
        done.add(id(ln))
        specs.append({
            "x0": ln["x0"], "x1": ln["x1"], "y0": ln["y0"], "y1": ln["y1"],
            "old_sz": ln["sz"], "new_sz": ln["sz"] * scale,
            "anchor_x": ln["x0"], "new_x0": new_x0, "old_oy": ln["oy"], "new_oy": oy,
        })
    return specs, done


def _fix_shrunk_table_lines(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Restore severely shrunk CJK continuation lines and echoed ASCII tokens in table cells."""
    h_rules = []
    v_rules = []
    for dr in drawing_bounds.paths(source_page):
        r = dr["rect"]
        if r.width > 18.0 and r.height <= 2.5:
            h_rules.append((r.x0, r.x1, 0.5 * (r.y0 + r.y1)))
        elif r.height > 12.0 and r.width <= 2.5:
            v_rules.append((0.5 * (r.x0 + r.x1), r.y0, r.y1))
    if len(h_rules) < 2 and len(v_rules) < 2:
        return data, 0

    def _cell_bounds(x0, y0, x1, y1):
        cy = 0.5 * (y0 + y1)
        tops = [ry for rx0, rx1, ry in h_rules if ry <= y0 + 2.0 and rx0 <= x0 + 6.0 and rx1 >= min(x1, x0 + 18.0)]
        bots = [ry for rx0, rx1, ry in h_rules if ry >= y1 - 2.0 and rx0 <= x0 + 6.0 and rx1 >= min(x1, x0 + 18.0)]
        # Support tables that draw vertical row dividers without horizontal rules at every row.
        v_at_y = [vr for vr in v_rules if vr[1] - 3.0 <= cy <= vr[2] + 3.0]
        rtop = max(tops) if tops else (max((vy0 for _, vy0, _ in v_at_y), default=None))
        rbot = min(bots) if bots else (min((vy1 for _, _, vy1 in v_at_y), default=None))
        if rtop is None or rbot is None:
            return None
        if not (10.0 <= rbot - rtop <= 90.0):
            # When horizontal rules span far away, tighten using vertical divider bounds if present.
            if v_at_y:
                vt = max(vy0 for _, vy0, _ in v_at_y)
                vb = min(vy1 for _, _, vy1 in v_at_y)
                if 10.0 <= vb - vt <= 90.0:
                    rtop, rbot = vt, vb
                else:
                    return None
            else:
                return None
        c_lefts = [vx for vx, vy0, vy1 in v_rules if vx <= x0 + 2.0 and vy0 - 3.0 <= cy <= vy1 + 3.0]
        c_rights = [vx for vx, vy0, vy1 in v_rules if vx >= x0 + 18.0 and vy0 - 3.0 <= cy <= vy1 + 3.0]
        h_span = [((rx0, rx1)) for rx0, rx1, ry in h_rules if abs(ry - rtop) <= 1.5 and rx0 <= x0 + 6.0 and rx1 >= min(x1, x0 + 18.0)]
        cx0 = max(c_lefts) if c_lefts else (min(a for a, _ in h_span) if h_span else 0.0)
        cx1 = min(c_rights) if c_rights else (max(b for _, b in h_span) if h_span else target_page.rect.width)
        return (cx0, rtop, cx1, rbot)

    t_trace = _trace_lines(target_page)
    tgt_lines = []
    for b in target_page.get_text("dict")["blocks"]:
        for ln in b.get("lines", ()):
            t = "".join(s["text"] for s in ln["spans"]).strip()
            if not t:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            cjk_sp = [s for s in ln["spans"] if any(_wide(ch) for ch in s["text"])]
            sz = max((float(s["size"]) for s in (cjk_sp or ln["spans"])), default=0.0)
            if sz <= 0:
                continue
            # Match the single trace line closest to this line's baseline (never
            # average neighboring rows inside tightly packed table cells).
            est_oy = y1 - 0.18 * sz
            hits = [
                tl for tl in t_trace
                if abs(tl["oy"] - est_oy) <= max(2.2, 0.45 * sz)
                and min(tl["x1"], x1) - max(tl["x0"], x0) >= 0.4 * max(1.0, x1 - x0)
            ]
            if hits:
                best_tl = min(hits, key=lambda h: abs(h["oy"] - est_oy))
                oy, iy0, iy1 = best_tl["oy"], best_tl["iy0"], best_tl["iy1"]
            else:
                oy, iy0, iy1 = est_oy, y0, y1
            tgt_lines.append({
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "oy": oy, "iy0": iy0, "iy1": iy1, "sz": sz,
                "txt": t, "cjk_len": sum(1 for ch in t if _wide(ch)),
            })

    specs, echoed = _echoed_label_specs(source_page, tgt_lines)
    rebalanced_cells = set()
    for ln in tgt_lines:
        if id(ln) in echoed:
            continue
        cell = _cell_bounds(ln["x0"], ln["y0"], ln["x1"], ln["y1"])
        if cell is None:
            continue
        cx0, rtop, cx1, rbot = cell
        # Case B: shrunk CJK continuation line inside the exact same row box.
        if ln["cjk_len"] >= 2 and (rbot - rtop) <= 60.0 and (cx1 - cx0) <= 0.45 * target_page.rect.width:
            cell_key = (round(cx0), round(rtop), round(cx1), round(rbot))
            if cell_key in rebalanced_cells:
                continue
            above = [
                o for o in tgt_lines
                if o is not ln and o["cjk_len"] >= 2
                and o["sz"] <= 9.5
                and o["sz"] >= ln["sz"] * 1.28
                and o["y0"] >= rtop - 2.0 and o["y1"] <= rbot + 2.0
                and 2.5 <= ln["y0"] - o["y0"] <= 18.0
                and abs(o["x0"] - ln["x0"]) <= 8.0
            ]
            if not above:
                continue
            prev = max(above, key=lambda o: o["y0"])
            # Collect every sibling line in this exact cell column and vertically
            # rebalance them together so neither top nor bottom rule is touched.
            cell_lines = sorted(
                [
                    o for o in tgt_lines
                    if o["y0"] >= rtop - 2.0 and o["y1"] <= rbot + 2.0
                    and o["x0"] >= cx0 - 2.0 and o["x0"] <= cx1 - 4.0
                    and abs(o["x0"] - ln["x0"]) <= 12.0
                ],
                key=lambda o: o["oy"],
            )
            if len(cell_lines) < 2 or len(cell_lines) > 4:
                continue
            pad_y = 2.4
            gap_y = 1.6
            usable_h = max(1.0, (rbot - rtop) - 2.0 * pad_y)
            max_w = max(1.0, cx1 - ln["x0"] - 2.5)
            cur_w = max(1.0, ln["x1"] - ln["x0"])
            # Each CJK line occupies ~1.00*sz ink height (0.80*sz above oy, 0.20*sz below oy).
            max_uniform_sz = (usable_h - gap_y * (len(cell_lines) - 1)) / len(cell_lines)
            new_sz = min(prev["sz"], max_uniform_sz, ln["sz"] * (max_w / cur_w))
            if new_sz < ln["sz"] + 1.0:
                continue
            # Preserve existing font size for normal lines unless cell height requires slight trim.
            target_sizes = [min(o["sz"], max_uniform_sz) if o is not ln else new_sz for o in cell_lines]
            used_h = sum(target_sizes) + gap_y * (len(cell_lines) - 1)
            cur_top = rtop + max(pad_y, 0.5 * ((rbot - rtop) - used_h))
            rebalanced_cells.add(cell_key)
            for o, tsz in zip(cell_lines, target_sizes):
                if abs(tsz - o["sz"]) < 0.05 and abs((cur_top + 0.80 * tsz) - o["oy"]) < 0.2:
                    cur_top += tsz + gap_y
                    continue
                specs.append({
                    "x0": o["x0"], "x1": o["x1"], "y0": o["y0"], "y1": o["y1"],
                    "old_sz": o["sz"], "new_sz": tsz,
                    "anchor_x": o["x0"], "old_oy": o["oy"], "new_oy": cur_top + 0.80 * tsz,
                })
                cur_top += tsz + gap_y
    return _rescale_glyph_line(data, target_page.rect.height, specs)


def _source_hat_clusters(source_page):
    """Count source hat/base pairs by baseline to constrain cluster repair."""
    try:
        import accents
        groups = accents.groups(source_page)
    except Exception:
        return []
    rows = []
    for group in groups:
        hat = next((g for g in group if g["text"] == "\u02c6"), None)
        base = next((g for g in group if g is not hat), None)
        if hat is None or base is None:
            continue
        y = float(hat["y"])
        row = next((r for r in rows if abs(r["y"] - y) <= 3.0), None)
        if row is None:
            row = {"y": y, "pairs": []}
            rows.append(row)
        row["pairs"].append((float(hat["x"]), base["text"], base["font"], float(base["size"])))
    return rows


def _grouped_hat_pairs(glyphs, hats, source_page):
    """Pair separated hat and variable runs only with source-backed geometry.

    A source baseline must contain at least two detected hat/base relationships.
    On the translated baseline, detached hats and same-size Latin/Greek letter
    variables must have the same count, appear as two ordered runs, and match a
    source cluster count. Pairing is then one-to-one by order.
    """
    source_rows = _source_hat_clusters(source_page)
    source_sequences = {tuple(pair[1] for pair in r["pairs"])
                        for r in source_rows if len(r["pairs"]) >= 2}
    if not source_sequences:
        return {}
    # Exclude already positioned accents before looking for a detached run.
    detached = [h for h in hats if not any(
        g is not h and g["ch"].isalpha()
        and min(g["x1"], h["x1"]) - max(g["x0"], h["x0"]) >= 0.3 * (h["x1"] - h["x0"])
        and -1.0 <= g["y0"] - h["y1"] <= 4.0 for g in glyphs)]
    rows = []
    for h in sorted(detached, key=lambda g: (g["oy"], g["x0"])):
        row = next((r for r in rows if abs(r["oy"] - h["oy"]) <= 3.0), None)
        if row is None:
            row = {"oy": h["oy"], "hats": []}
            rows.append(row)
        row["hats"].append(h)
    pairs = {}
    for row in rows:
        hs = sorted(row["hats"], key=lambda g: g["x0"])
        count = len(hs)
        if count < 2:
            continue
        sequences = [seq for seq in source_sequences if len(seq) == count]
        matches = []
        for seq in sequences:
            candidates = [g for g in glyphs
                          if g["ch"] in seq and g["ch"].isalpha()
                          and abs(g["oy"] - row["oy"]) <= 3.0
                          and abs(g["sz"] - hs[0]["sz"]) <= 1.0
                          and g["x0"] >= hs[-1]["x1"] - 0.5]
            candidates.sort(key=lambda g: g["x0"])
            if tuple(g["ch"] for g in candidates) == seq:
                matches.append(candidates)
        if len(matches) != 1:
            continue
        candidates = matches[0]
        for h, base in zip(hs, candidates):
            pairs[id(h)] = base
    return pairs


def _math_hat_edits(data, source_page, target_page):
    """Match detached marks against accented and plain variables in drawing order.

    Compare Greek math letters separately from limits/subscripts that may be
    reordered. For mathematical capitals require the adjacent formula too.
    None leaves unsupported pages to the legacy inline/indicator pass.
    """
    import accents
    import text_order

    def greek(c):
        return 'Α' <= c['text'] <= 'ω' and c['text'].isalpha() and _MATH_FONT_RE.search(c['font'])

    src = accents._chars(source_page)
    unchanged = data, 0
    expected = {}
    capitals = set()
    other = []
    for h in src:
        if h['text'] != 'ˆ':
            continue
        base = accents._base_of(h, src)
        if not base:
            return unchanged
        if not greek(base):
            if base['text'].isupper() and (0x1D400 <= ord(base['text']) <= 0x1D7FF
                                           or base['font'].startswith('CIDFont+')):
                capitals.add((base['text'], base['font']))
            else:
                other.append((base['text'], base['font']))
                continue
        if id(base) in expected:
            return unchanged
        expected[id(base)] = h
    if not expected:
        return None
    if other and not capitals:
        return unchanged

    def variables(chars):
        return [c for c in chars if greek(c) or (c['text'], c['font']) in capitals]

    original = variables(src)
    dst = accents._chars(target_page)
    translated = variables(dst)
    if ([(c['text'], c['font']) for c in original] != [(c['text'], c['font']) for c in translated]
            or len(target_page.get_contents()) != 1 or target_page.rotation):
        return unchanged
    pending = {id(t): (expected[id(s)], s, t) for s, t in zip(original, translated) if id(s) in expected}
    loose = []
    for h in dst:
        if h['text'] != 'ˆ':
            continue
        base = accents._base_of(h, dst)
        if base is None:
            loose.append(h)
        elif (base['text'], base['font']) in other:
            other.remove((base['text'], base['font']))
        elif pending.pop(id(base), None) is None:
            return unchanged
    if other or not loose or len(loose) > len(pending):
        return unchanged

    # Check the decoded length, not literal bytes: a Type1 (^A) is two
    # characters, while an Identity-H <014a> is only one.
    code_width = text_order._code_width(target_page)
    height = target_page.rect.height
    blocks = []
    for m in _GLYPH_BLOCK.finditer(data):
        pos = _POS.match(m['body'])
        if not pos:
            continue
        blocks.append((float(pos['x']), height - float(pos['y']), float(m['size']), m))

    def block(c):
        hits = [m for x, y, size, m in blocks if abs(x - c['x']) < .001
                and abs(y - c['y']) < .001 and abs(size - c['size']) < .001]
        if len(hits) != 1:
            return None
        m = hits[0]
        width = code_width.get(m['font'].decode('latin-1'))
        tail = m['body'][_POS.match(m['body']).end():].strip()
        if not tail.endswith(b'Tj') or width not in (1, 2):
            return None
        try:
            op, = text_order.parse_ops(tail)
            if op.name == 'Tj' and len(op.operands) == 1 and len(text_order._strings(op)[0][1]) == width:
                return m
        except (text_order.Unsupported, ValueError, IndexError):
            pass
        return None

    # Recover one lost mark only from a matching sibling in this stream.
    missing = len(pending) - len(loose)
    styles = {(s['text'], s['font'], h['font']) for h, s, _ in pending.values()}
    if missing and (capitals or missing != 1 or len(loose) != 1 or len(styles) != 1):
        return unchanged
    ink = rb'\s*(?:/\S+\s+gs\s+)?(?:(?:0(?:\.0+)?\s+g(?:\s+0\s+G)?|0\s+0\s+0\s+1\s+k|0\s+0\s+0\s+rg)\s+)?'
    edits = []
    for i, (hat, source, base) in enumerate(pending.values()):
        mark = loose[i] if i < len(loose) else loose[0]
        m, anchor = block(mark), block(base)
        if (not m or not anchor or m is anchor or abs(mark['size'] - base['size']) > .06 * base['size']
                or not re.fullmatch(ink, m['pre'])
                or abs(mark['y'] - base['y']) > 2.0 * base['size']
                or abs(source['y'] - base['y']) > 3 * source['size']):
            return unchanged
        rise = (source['y'] - hat['y']) * base['size'] / source['size']
        # A translated line break can create a large document-coordinate gap;
        # accept up to 2em only when the mark still matches the source-relative
        # hat/base rise within the ordinary 1.6em envelope.
        if abs(mark['y'] - (base['y'] - rise)) > 1.6 * base['size']:
            return unchanged
        x = (base['left'] + base['right'] - mark['right'] + mark['left']) / 2
        if (source['text'], source['font']) in capitals:
            # A translated word may intervene before the variable, but not
            # another occurrence of that variable. Verify its formula suffix.
            start, end = dst.index(mark), dst.index(base)
            if not 1 <= end - start <= 6 or any(c['text'] == base['text'] for c in dst[start+1:end]):
                return unchanged
            suffix = ''.join(c['text'] for c in dst[end+1:end+3])
            if base['text'].isascii():
                if len(suffix) != 2 or suffix[0] not in '=\uf03d' or suffix[1] != base['text']:
                    return unchanged
            else:
                k = src.index(source)
                if len(suffix) != 2 or suffix != ''.join(c['text'] for c in src[k+1:k+3]):
                    return unchanged
            if mark['font'] == hat['font']:
                x = base['x'] + (hat['x'] - source['x']) * base['size'] / source['size']
        pos = _POS.match(m['body'])
        new = (data[m.start():m.start('body')] + _num(x) + b' ' + _num(height - base['y'] + rise)
               + data[m.start('body') + pos.end('y'):m.end()])
        edits.append((anchor.start(), anchor.start(), new + b' '))
        if i < len(loose):
            edits.append((m.start(), m.end(), b' '))
    from formula_groups import _splice
    return _splice(data, sorted(edits)), len(pending)


def _fix_detached_hats(data: bytes, source_page, target_page, *, replay=False) -> tuple[bytes, int]:
    import tex_marks
    trace = source_page.get_texttrace()
    data, rings = tex_marks.rings(source_page, target_page, data, trace)
    data, accents = tex_marks.acute_words(source_page, target_page, data, trace)
    rules = 0
    if b' 0 l S 0 g 0 G n Q' in data:
        data, rules = tex_marks.fractions(source_page, target_page, data, trace)
    data, hats = _fix_circumflex(data, source_page, target_page, trace, replay)
    return data, rings + accents + rules + hats


def _fix_circumflex(data, source_page, target_page, source_trace, replay):
    """Re-center standalone circumflex hats (U+02C6) drawn left of their base variable.

    Some Word/MathType PDFs emit `^` as a separate glyph positioned via negative
    kerning above an italic variable (`X`, `x`). When BabelDOC re-serializes
    inline math into Chinese prose it can flatten the kern and place `^` inline
    immediately before the variable (`^ X`). Center it over the variable (or over
    the first letter inside `1(X=X)` when the source hat sits over a letter).
    """
    src_has_hat = any(
        chr(code) == "\u02c6"
        for sp in source_trace if sp.get("type") != 3
        for code, *_ in sp["chars"] if 0 <= code <= 0x10FFFF
    )
    if not src_has_hat:
        return data, 0
    if any(0x391 <= code <= 0x3c9 or 0x1d400 <= code <= 0x1d7ff
           or (65 <= code <= 90 and (sp.get('font') or '').startswith('CIDFont+'))
           for sp in source_trace for code, *_ in sp['chars']):
        try:
            result = _math_hat_edits(data, source_page, target_page)
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError):
            logger.debug('unsupported math accent stream', exc_info=True)
            return data, 0
        if result is not None:
            return result
    if replay:  # Old library entries already went through the inline pass.
        return data, 0
    glyphs = []
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        sz = float(sp.get("size") or 0.0)
        if sz <= 0:
            continue
        for code, _gid, origin, box in sp["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            glyphs.append({
                "ch": ch, "sz": sz,
                "ox": float(origin[0]), "oy": float(origin[1]),
                "x0": float(box[0]), "x1": float(box[2]),
                "y0": float(box[1]), "y1": float(box[3]),
            })
    hats = [g for g in glyphs if g["ch"] == "\u02c6" and g["sz"] >= 6.0]
    if not hats:
        return data, 0
    grouped_pairs = _grouped_hat_pairs(glyphs, hats, source_page)
    moves = []
    for h in hats:
        # Skip hats that already hover elevated above a variable (e.g. proper LaTeX accents).
        if any(
            g is not h and g["ch"].isalpha()
            and min(g["x1"], h["x1"]) - max(g["x0"], h["x0"]) >= 0.3 * (h["x1"] - h["x0"])
            and -1.0 <= g["y0"] - h["y1"] <= 4.0
            for g in glyphs
        ):
            continue
        # Only re-center hats laid inline on the exact same baseline immediately left of a letter.
        paired = grouped_pairs.get(id(h))
        cands = [
            g for g in glyphs
            if g is not h and g["ch"].isascii() and g["ch"].isalpha()
            and abs(g["oy"] - h["oy"]) <= 1.0
            and -0.3 <= g["x0"] - h["x1"] <= 3.0
        ]
        # Fallback for indicator notation `^1(X=X)` where the hat hopped left of `1(`.
        if paired is not None:
            cands = [paired]
        elif not cands:
            ind_prefix = sorted(
                [
                    g for g in glyphs
                    if g is not h and abs(g["oy"] - h["oy"]) <= 1.0
                    and 0.0 <= g["x0"] - h["x1"] <= 14.0
                ],
                key=lambda g: g["x0"],
            )
            seq = "".join(g["ch"] for g in ind_prefix[:4])
            if seq.startswith("1(") and len(ind_prefix) >= 3 and ind_prefix[2]["ch"].isalpha():
                cands = [ind_prefix[2]]
        if not cands:
            continue
        base = min(cands, key=lambda g: g["x0"])
        h_cx = 0.5 * (h["x0"] + h["x1"])
        b_cx = 0.5 * (base["x0"] + base["x1"])
        if abs(h_cx - b_cx) <= 1.2 and h["y1"] <= base["y0"] + 1.5:
            continue
        dx = b_cx - h_cx
        # Raise slightly above the base letter's cap/x-height when placed inline.
        up = max(0.0, (h["oy"] - (base["oy"] - 0.14 * base["sz"])))
        if base["ch"].isupper():
            up = max(up, 0.18 * base["sz"])
        moves.append((
            dx,
            up,
            lambda x, y, sz, hx=h["ox"], hy=h["oy"], hs=h["sz"]: (
                abs(x - hx) <= 0.8 and abs(y - hy) <= 1.2 and abs(sz - hs) <= 0.6
            ),
        ))
    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


def _double_indent_shifts(source_page, target_page):
    """Remove double first-line indentation added on multi-line indented items.

    BabelDOC sometimes preserves a source line's original first-line indent
    (+5..18pt) for 1-line items while adding an extra Chinese first-line indent
    (+6..12pt) on multi-line items in the exact same list, producing jagged
    left edges. Snap such double-indented first lines back to the source x0.
    """
    src_meta = []
    for block in source_page.get_text("dict")["blocks"]:
        for ln in block.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            sz = max((float(sp.get("size") or 0.0) for sp in ln["spans"]), default=0.0)
            if sz <= 0:
                continue
            src_meta.append((x0, x1, y0, y1, (y0 + y1) * 0.5, sz, txt))
    if len(src_meta) < 2:
        return []
    tgt_meta = []
    for block in target_page.get_text("dict")["blocks"]:
        for ln in block.get("lines", ()):
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not txt or not any(_wide(c) for c in txt):
                continue
            x0, y0, x1, y1 = ln["bbox"]
            sz = max((float(sp.get("size") or 0.0) for sp in ln["spans"]), default=0.0)
            if sz <= 0:
                continue
            tgt_meta.append((x0, x1, y0, y1, (y0 + y1) * 0.5, sz, txt))
    shifts = []
    used_tgt = set()
    for sx0, sx1, sy0, sy1, scy, ssz, stxt in src_meta:
        below = [
            nx0 for nx0, nx1, ny0, _ny1, _ncy, nsz, _ntxt in src_meta
            if 5.0 <= ny0 - sy0 <= max(18.0, 2.2 * ssz)
            and abs(nsz - ssz) <= max(1.5, 0.25 * ssz)
            and 3.0 <= sx0 - nx0 <= 18.0
            and min(nx1, sx1) - max(nx0, sx0) > 5.0
        ]
        if not below:
            continue
        base_x0 = min(below)
        if any(ox1 > base_x0 - 8.0 and ox0 < sx0 - 1.5 and abs(ocy - scy) <= 4.5
               for ox0, ox1, _oy0, _oy1, ocy, _osz, _otxt in src_meta):
            continue
        is_list = bool(_LIST_ITEM_START.match(stxt))
        for ti, (tx0, tx1, ty0, ty1, _tcy, _tsz, _ttxt) in enumerate(tgt_meta):
            if ti in used_tgt:
                continue
            if abs(ty0 - sy0) > 3.5 or not (4.0 <= tx0 - sx0 <= 16.0):
                continue
            if tx1 <= sx0 + 20.0:
                continue
            if any(abs(ox0 - tx0) <= 4.0 and abs(oy0 - ty0) <= 4.0
                   for ox0, _ox1, oy0, *_ in src_meta):
                continue
            has_tgt_cont = any(
                abs(t2x0 - base_x0) <= 3.5 and 4.0 <= t2y0 - ty0 <= 20.0
                for j, (t2x0, _t2x1, t2y0, *_rest) in enumerate(tgt_meta) if j != ti
            )
            if not (is_list or has_tgt_cont):
                continue
            dx = sx0 - tx0
            used_tgt.add(ti)
            shifts.append({
                "anchor": tx0, "end": tx1,
                "dy0": ty0 - 0.5, "dy1": ty1 + 0.5,
                "dx": dx, "gap": -dx, "desired": 0.0,
            })
            break
    return shifts


def _align_wrapped_uri_heads(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Shift a stranded first fragment of a wrapped URI flush-left with its continuation line.

    When a multi-line URI starts near the right edge of its original English
    line (for example `www.treasury.gov/` or `IRS.gov/`) and BabelDOC leaves it
    pinned there while wrapping the preceding Chinese prose above it, align that
    leading fragment to the continuation line's left margin if the space to its
    left on the same baseline is empty.
    """
    from collections import defaultdict
    if source_page.rotation or target_page.rotation:
        return data, 0
    by_uri = defaultdict(list)
    for lk in source_page.get_links():
        uri = lk.get("uri") or ""
        if lk.get("kind") == pymupdf.LINK_URI and uri.lower().startswith(("http://", "https://")):
            by_uri[uri].append(lk["from"])
    if not any(len(bs) >= 2 for bs in by_uri.values()):
        return data, 0
    t_glyphs = []
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        sz = float(sp.get("size") or 0.0)
        for code, _gid, origin, box in sp["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            t_glyphs.append({
                "ch": ch, "sz": sz, "font": sp.get("font", ""),
                "ox": float(origin[0]), "oy": float(origin[1]),
                "x0": float(box[0]), "x1": float(box[2]),
                "y0": float(box[1]), "y1": float(box[3]),
            })
    if not t_glyphs:
        return data, 0
    moves = []
    for uri, boxes in by_uri.items():
        if len(boxes) < 2:
            continue
        boxes = sorted(boxes, key=lambda r: (round(r.y0, 1), round(r.x0, 1)))
        b0, b1 = boxes[0], boxes[1]
        if b0.x0 <= b1.x0 + 25.0 or not (6.0 <= b1.y0 - b0.y0 <= 22.0):
            continue
        head_raw = [
            g for g in t_glyphs
            if b0.x0 - 2.0 <= 0.5 * (g["x0"] + g["x1"]) <= b0.x1 + 2.0
            and b0.y0 + 1.0 <= g["oy"] <= b0.y1 + 3.0
        ]
        if not head_raw:
            continue
        # Keep only glyphs on the dominant baseline inside b0 (ignore descenders/prev-line ink).
        by_oy: dict[int, list[dict]] = defaultdict(list)
        for g in head_raw:
            by_oy[round(g["oy"])].append(g)
        head_gs = max(by_oy.values(), key=len)
        cont_gs = [
            g for g in t_glyphs
            if b1.x0 - 2.0 <= 0.5 * (g["x0"] + g["x1"]) <= b1.x1 + 2.0
            and b1.y0 + 1.0 <= g["oy"] <= b1.y1 + 3.0
        ]
        if not head_gs or not cont_gs:
            continue
        cont_by_oy: dict[int, list[dict]] = defaultdict(list)
        for g in cont_gs:
            cont_by_oy[round(g["oy"])].append(g)
        cont_gs = max(cont_by_oy.values(), key=len)
        if any(_wide(g["ch"]) and g["ch"] not in _NON_HAN_WIDE for g in head_gs):
            continue
        head_txt = "".join(g["ch"] for g in sorted(head_gs, key=lambda g: g["x0"]))
        if not (head_txt.endswith(("/", "-", "?", "&", "=", "#")) or "." in head_txt):
            continue
        head_x0 = min(g["x0"] for g in head_gs)
        head_oy = sorted(g["oy"] for g in head_gs)[len(head_gs) // 2]
        cont_x0 = min(g["x0"] for g in cont_gs)
        if head_x0 <= cont_x0 + 25.0:
            continue
        head_ids = {id(g) for g in head_gs}
        # Only pull left when the destination interval on the exact same baseline is empty.
        blocked = any(
            id(g) not in head_ids
            and abs(g["oy"] - head_oy) <= 4.0
            and g["x1"] > cont_x0 - 1.0 and g["x0"] < head_x0 - 0.5
            for g in t_glyphs
        )
        if blocked:
            continue
        dx = cont_x0 - head_x0
        x_lo, x_hi = min(g["ox"] for g in head_gs) - 1.5, max(g["ox"] for g in head_gs) + 1.5
        moves.append((
            dx,
            0.0,
            lambda x, y, _sz, x0=x_lo, x1=x_hi, oy=head_oy: (
                x0 <= x <= x1 and abs(y - oy) <= 3.0
            ),
        ))
    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


def _fix_inline_script_baselines(data: bytes, target_page) -> tuple[bytes, int]:
    """Lower inline math operators with subscripts when bottom-alignment lifts them above CJK prose."""
    glyphs = []
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        sz = float(sp.get("size") or 0.0)
        if sz <= 0:
            continue
        font = sp.get("font", "")
        for code, _gid, origin, box in sp["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            glyphs.append({
                "ch": ch, "sz": sz, "font": font,
                "is_cjk": _wide(ch) and ch not in _NON_HAN_WIDE,
                "ox": float(origin[0]), "oy": float(origin[1]),
                "x0": float(box[0]), "x1": float(box[2]),
                "y0": float(box[1]), "y1": float(box[3]),
            })
    if len(glyphs) < 4:
        return data, 0
    cjk_gs = [g for g in glyphs if g["is_cjk"] and g["sz"] >= 7.0]
    if not cjk_gs:
        return data, 0
    moves = []
    used = set()
    ops_chars = frozenset("×+-−=≈≠≤≥∈∉∪∩⊕⊗·∗∘∑∏∫")
    math_ops = [
        g for g in glyphs
        if not g["is_cjk"] and g["ch"] in ops_chars
        and re.search(r"math|sym|cmex|cmsy|txsys", g["font"], re.I)
    ]
    for op in math_ops:
        if id(op) in used:
            continue
        # Require a nearby baseline of CJK text sitting distinctly lower than `op`.
        cjk_line = [
            cg for cg in cjk_gs
            if 1.8 <= cg["oy"] - op["oy"] <= 0.75 * cg["sz"]
            and abs(op["sz"] - cg["sz"]) <= 0.25 * cg["sz"]
            and -120.0 <= cg["x0"] - op["x0"] <= 120.0
        ]
        if len(cjk_line) < 2:
            continue
        cjk_oy = sorted(cg["oy"] for cg in cjk_line)[len(cjk_line) // 2]
        dy_down = cjk_oy - op["oy"]
        if dy_down < 2.2:
            continue
        # Expand contiguous subscript/script tokens immediately to the right of `op`.
        group = [op]
        used.add(id(op))
        gx1 = op["x1"]
        expanded = True
        while expanded:
            expanded = False
            for g in glyphs:
                if id(g) in used or g["is_cjk"]:
                    continue
                if g["sz"] <= 0.80 * op["sz"] and -0.5 <= g["x0"] - gx1 <= 3.0 and abs(g["oy"] - cjk_oy) <= 0.85 * op["sz"]:
                    group.append(g)
                    used.add(id(g))
                    gx1 = max(gx1, g["x1"])
                    expanded = True
        if len(group) < 2:
            continue
        # Only shift if the lowest glyph in the group sits near or above the CJK baseline.
        if max(g["oy"] for g in group) > cjk_oy + 2.5:
            continue
        # Check horizontal collision against preceding CJK glyph on the line.
        dx = 0.0
        prev_cjk = [cg for cg in cjk_line if cg["x0"] < op["x0"] and cg["x1"] > op["x0"] - 0.5]
        if prev_cjk:
            need = (max(cg["x1"] for cg in prev_cjk) + 1.4) - op["x0"]
            if need > 0.3:
                nxt_cjk = [cg for cg in cjk_line if cg["x0"] >= gx1 - 1.0]
                slack = (min(cg["x0"] for cg in nxt_cjk) - gx1 - 1.0) if nxt_cjk else 6.0
                if slack > 0.3:
                    dx = min(need, slack)
        pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in group)
        moves.append((
            dx,
            -dy_down,
            lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset),
        ))
    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


_MATH_FONT_RE = re.compile(
    r"(?:CMMI|CMSY|CMEX|CMBX|MSAM|MSBM|EUFM|EUSM|STIX|Math|Symbol|LibertineMath|LMMath|LatinModernMath|CambriaMath|MTEX|MTMI|MTSY)",
    re.I,
)


def _is_math_glyph(g: dict) -> bool:
    ch = g["char"] if "char" in g else g["ch"]
    code = ord(ch)
    if 0xE000 <= code <= 0xF8FF or 0x2190 <= code <= 0x22FF or 0x2A00 <= code <= 0x2AFF or 0x0370 <= code <= 0x03FF:
        return True
    if ch in "=+-−×÷∑∏∫√∞≈≠≤≥±∂∇∈∉⊂⊆∪∩∀∃→←↔⇔()[]{}":
        return True
    return bool(_MATH_FONT_RE.search(g.get("font", "")))


def _fix_same_line_collisions(data: bytes, target_page, source_page=None) -> tuple[bytes, int]:
    """Resolve same-baseline backward X-jump overlaps and gutter-spilled line stubs."""
    if not data or b"BT" not in data:
        return data, 0
    import unicodedata
    _ACCENTS = frozenset("\u02c6\u02c7\u02dc\u02c9\u02d9\u0300\u0301\u0302\u0303\u0304\u0305\u0307\u0308\u0332\u20d7")
    src_pos = set()
    if source_page is not None:
        for sp in source_page.get_texttrace():
            if sp.get("type") == 3:
                continue
            d = sp.get("dir", (1.0, 0.0))
            if d[0] < 0.9 or abs(d[1]) > 0.2:
                continue
            for code, _gid, origin, _box in sp["chars"]:
                if 0 <= code <= 0x10FFFF:
                    ch = chr(code)
                    if ch.strip():
                        src_pos.add((ch, round(float(origin[0])), round(float(origin[1]))))

    def _in_source(gs: list[dict]) -> bool:
        if not src_pos or not gs:
            return False
        hits = sum(
            1 for g in gs
            if any((g["ch"], round(g["ox"]) + ax, round(g["oy"]) + ay) in src_pos
                   for ax in (-2, -1, 0, 1, 2) for ay in (-2, -1, 0, 1, 2))
        )
        return hits >= max(1, len(gs))

    glyphs = []
    stream_idx = 0
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        d = sp.get("dir", (1.0, 0.0))
        if d[0] < 0.9 or abs(d[1]) > 0.2:
            continue
        sz = float(sp.get("size") or 0.0)
        if sz <= 0:
            continue
        font = sp.get("font", "")
        for code, _gid, origin, box in sp["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            w = float(box[2]) - float(box[0])
            is_mark = bool(unicodedata.combining(ch) or ch in _ACCENTS or w < 0.6)
            glyphs.append({
                "idx": stream_idx, "ch": ch, "sz": sz, "font": font,
                "is_cjk": _wide(ch) and ch not in _NON_HAN_WIDE,
                "is_mark": is_mark,
                "ox": float(origin[0]), "oy": float(origin[1]),
                "x0": float(box[0]), "x1": float(box[2]),
                "y0": float(box[1]), "y1": float(box[3]),
            })
            stream_idx += 1
    if len(glyphs) < 3:
        return data, 0
    page_w = target_page.rect.width
    v_rules = None

    def _crosses_vrule(x0: float, x1: float, y0: float, y1: float) -> bool:
        nonlocal v_rules
        if v_rules is None:
            v_rules = [
                dr["rect"] for dr in drawing_bounds.paths(target_page)
                if dr["rect"].width <= 2.5 and dr["rect"].height >= 12.0
            ]
        lo, hi = min(x0, x1), max(x0, x1)
        return any(lo < r.x1 and hi > r.x0 and y0 < r.y1 and y1 > r.y0 for r in v_rules)

    # Group contiguous stream-order runs sharing the same baseline into segments.
    # Ignore zero-width combining marks and sub/superscripts so formulas like
    # `(Z_q^{256})^k` or `v_hat` stay intact inside their owning segment.
    segments: list[list[dict]] = []
    seg_oy: list[float] = []
    seg_sz: list[float] = []
    for g in glyphs:
        if segments:
            prev_oy, prev_sz = seg_oy[-1], seg_sz[-1]
            prev_hi = max(x["x1"] for x in segments[-1])
            same_band = abs(g["oy"] - prev_oy) <= max(4.5, 0.55 * max(g["sz"], prev_sz))
            if g["is_mark"] and same_band:
                segments[-1].append(g)
                continue
            is_script = (g["sz"] <= 0.80 * prev_sz) and same_band
            if is_script and g["x0"] >= min(x["x0"] for x in segments[-1]) - 1.0 and g["x0"] <= prev_hi + 8.0:
                segments[-1].append(g)
                continue
            if (abs(g["oy"] - prev_oy) <= max(2.0, 0.25 * max(g["sz"], prev_sz))
                    and g["x0"] >= prev_hi - 2.0
                    and g["x0"] - prev_hi <= max(14.0, 1.4 * max(g["sz"], prev_sz))):
                segments[-1].append(g)
                if g["sz"] > prev_sz:
                    seg_sz[-1] = g["sz"]
                    seg_oy[-1] = g["oy"]
                continue
        segments.append([g])
        seg_oy.append(g["oy"])
        seg_sz.append(g["sz"])

    moves = []
    moved_ids = set()

    # Pass A: consecutive stream-order segments on the exact same baseline that jump backwards and overlap.
    for si, (s1, s2) in enumerate(zip(segments, segments[1:])):
        if any(id(g) in moved_ids for g in s1) or any(id(g) in moved_ids for g in s2):
            continue
        s1_vis = [g for g in s1 if not g["is_mark"]]
        s2_vis = [g for g in s2 if not g["is_mark"]]
        if not s1_vis or not s2_vis:
            continue
        oy1 = seg_oy[si]
        oy2 = seg_oy[si + 1]
        if abs(oy1 - oy2) > 2.2:
            continue
        x1_lo, x1_hi = min(g["x0"] for g in s1_vis), max(g["x1"] for g in s1_vis)
        x2_lo, x2_hi = min(g["x0"] for g in s2_vis), max(g["x1"] for g in s2_vis)
        if x2_lo >= x1_hi - 1.5 or x2_hi <= x1_lo + 1.5:
            continue
        # Only trigger when actual visible glyph boxes genuinely overlap horizontally and vertically.
        real_ov = any(
            min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]) >= 2.0
            and min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]) >= 2.0
            and a["ch"] != b["ch"]
            for a in s1_vis for b in s2_vis
        )
        if not real_ov:
            continue
        # Ignore exact duplicate overprint runs.
        if len(s1_vis) == len(s2_vis) and "".join(g["ch"] for g in s1_vis) == "".join(g["ch"] for g in s2_vis):
            continue
        # Never tear apart glyphs preserved at their exact original PDF positions.
        if _in_source(s1_vis) and _in_source(s2_vis):
            continue
        if (any(_is_math_glyph(g) for g in s1_vis) and any(_is_math_glyph(g) for g in s2_vis)
                and not any(g["is_cjk"] for g in s1_vis + s2_vis)):
            continue
        # Collect s2 plus any segments directly following s2 to its right on the same baseline.
        tail = list(s2)
        tail_hi = x2_hi
        for sj, sg in enumerate(segments):
            if sj <= si + 1 or any(id(g) in moved_ids for g in sg):
                continue
            sg_vis = [g for g in sg if not g["is_mark"]]
            if not sg_vis:
                continue
            if abs(seg_oy[sj] - oy2) <= 2.2 and min(g["x0"] for g in sg_vis) >= x2_hi - 1.5 and min(g["x0"] for g in sg_vis) - tail_hi <= 16.0:
                tail.extend(sg)
                tail_hi = max(tail_hi, max(g["x1"] for g in sg_vis))
        # Pull a short indented stub s1 flush-left to x2_lo if that space is empty.
        dx1 = 0.0
        if len(s1_vis) <= 4 and x1_lo > x2_lo + 4.0:
            left_busy = any(
                g not in s1 and g not in tail
                and abs(g["oy"] - oy1) <= 2.5
                and g["x1"] > x2_lo - 1.0 and g["x0"] < x1_lo - 0.5
                for g in glyphs
            )
            if not left_busy and not _crosses_vrule(x2_lo, x1_lo, oy1 - 6.0, oy1 + 2.0):
                dx1 = x2_lo - x1_lo
        eff_x1_hi = x1_hi + dx1
        gap = 0.0 if (s1_vis[-1]["is_cjk"] and s2_vis[0]["is_cjk"]) else 1.5
        dx2 = (eff_x1_hi + gap) - x2_lo
        if dx2 <= 0.8 or tail_hi + dx2 > page_w - 24.0:
            continue
        if _crosses_vrule(x2_hi, tail_hi + dx2, oy2 - 6.0, oy2 + 2.0):
            continue
        # Ensure shifted tail doesn't hit another baseline segment to its right.
        tail_set = {id(g) for g in tail}
        s1_set = {id(g) for g in s1}
        hit_right = any(
            id(g) not in tail_set and id(g) not in s1_set
            and abs(g["oy"] - oy2) <= 2.5
            and g["x0"] >= x2_hi - 0.5 and g["x0"] < tail_hi + dx2 + 1.0
            for g in glyphs
        )
        if hit_right:
            continue
        if abs(dx1) >= 0.5:
            pts1 = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in s1)
            moves.append((dx1, 0.0, lambda x, y, _sz, pset=pts1: glyph_keys.among(x, y, pset)))
            moved_ids.update(s1_set)
        pts2 = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in tail)
        moves.append((dx2, 0.0, lambda x, y, _sz, pset=pts2: glyph_keys.among(x, y, pset)))
        moved_ids.update(tail_set)

    def _is_script_of_base(run: list[dict]) -> bool:
        # Superscripts of the variables on one line share a baseline and look
        # like far-apart stubs of one word. Each belongs to its own letter.
        first = run[0]
        return any(
            g["sz"] * 0.8 >= first["sz"] and g["ch"].isalnum()
            and 0.04 * g["sz"] < abs(g["oy"] - first["oy"]) < 0.7 * g["sz"]
            and abs(first["x0"] - g["x1"]) <= 0.25 * g["sz"]
            for g in glyphs
        )

    # Pass B: trailing 1..3-char stub separated by a 14..55pt gap that either
    # overlaps another column's text or finishes a broken ASCII word (e.g. `Cholesk` + `y`).
    # Split runs by exact font/size/baseline so a spilled stub is never swallowed
    # into the neighboring column's text run.
    bands: list[list[dict]] = []
    for g in sorted((g for g in glyphs if not g["is_mark"]), key=lambda g: (g["oy"], g["x0"])):
        if bands and abs(g["oy"] - bands[-1][0]["oy"]) <= 2.2:
            bands[-1].append(g)
        else:
            bands.append([g])
    for band in bands:
        # Group glyphs sharing (font, rounded size, rounded oy) into column-local runs.
        style_groups: dict[tuple, list[dict]] = {}
        for g in sorted(band, key=lambda g: g["x0"]):
            key = (g["font"], round(g["sz"], 1), round(g["oy"], 1))
            style_groups.setdefault(key, []).append(g)
        for gs in style_groups.values():
            runs: list[list[dict]] = []
            for g in gs:
                if runs and g["x0"] - max(x["x1"] for x in runs[-1]) <= 12.0:
                    runs[-1].append(g)
                else:
                    runs.append([g])
            for left, right in zip(runs, runs[1:]):
                if any(id(g) in moved_ids for g in right):
                    continue
                if not (1 <= len(right) <= 3):
                    continue
                if _in_source(right) or _is_script_of_base(right):
                    continue
                lx1 = max(g["x1"] for g in left)
                rx0 = min(g["x0"] for g in right)
                if any(_is_math_glyph(g) for g in right) or (
                        not any(g["is_cjk"] for g in right)
                        and (any(_is_math_glyph(g) for g in left)
                             or any(abs(g["oy"] - right[0]["oy"]) <= 4.0
                                    and g["x0"] >= lx1 - 2.0 and g["x1"] <= rx0 + 2.0
                                    and _is_math_glyph(g) for g in glyphs))):
                    continue
                gap = rx0 - lx1
                if not (14.0 <= gap <= 55.0):
                    continue
                if _crosses_vrule(lx1, rx0, right[0]["oy"] - 6.0, right[0]["oy"] + 2.0):
                    continue
                right_set = {id(g) for g in right}
                collides_other = any(
                    id(g) not in right_set and not g["is_mark"]
                    and abs(g["oy"] - right[0]["oy"]) <= 4.0
                    and min(g["x1"], max(r["x1"] for r in right)) - max(g["x0"], rx0) >= 1.5
                    and (g["font"] != right[0]["font"] or abs(g["sz"] - right[0]["sz"]) >= 0.3 or abs(g["oy"] - right[0]["oy"]) >= 0.4)
                    for g in glyphs
                )
                if not collides_other:
                    continue
                rw = max(g["x1"] for g in right) - rx0
                dest_gap = 0.0 if (left[-1]["is_cjk"] and right[0]["is_cjk"]) else 0.8
                dest_x0 = lx1 + dest_gap
                if any(g not in right and g not in left and not g["is_mark"] and abs(g["oy"] - right[0]["oy"]) <= 2.5 and g["x1"] > dest_x0 - 0.5 and g["x0"] < dest_x0 + rw + 0.5 for g in glyphs):
                    continue
                dx = dest_x0 - rx0
                pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in right)
                moves.append((dx, 0.0, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
                moved_ids.update(right_set)
        # Also catch broken ASCII word tails across different fonts (e.g. `Cholesk` + `y`).
        ordered = sorted(band, key=lambda g: g["x0"])
        aruns: list[list[dict]] = []
        for g in ordered:
            if aruns and g["x0"] - max(x["x1"] for x in aruns[-1]) <= 12.0:
                aruns[-1].append(g)
            else:
                aruns.append([g])
        for left, right in zip(aruns, aruns[1:]):
            if any(id(g) in moved_ids for g in right) or not (1 <= len(right) <= 2):
                continue
            if _in_source(right) or _is_script_of_base(right):
                continue
            rtxt = "".join(g["ch"] for g in right)
            l_tail = "".join(g["ch"] for g in left[-3:])
            if not (len(left) >= 2 and left[-2]["ch"].isascii() and left[-2]["ch"].isalpha()
                    and left[-1]["ch"].isascii() and left[-1]["ch"].isalpha()
                    and rtxt.isascii() and rtxt.isalpha() and len(l_tail) >= 2):
                continue
            if _is_math_glyph(left[-1]) or any(_is_math_glyph(g) for g in right):
                continue
            lx1 = max(g["x1"] for g in left)
            rx0 = min(g["x0"] for g in right)
            if any(abs(g["oy"] - right[0]["oy"]) <= 4.0 and g["x0"] >= lx1 - 1.0 and g["x1"] <= rx0 + 1.0 for g in glyphs):
                continue
            gap = rx0 - lx1
            if not (14.0 <= gap <= 55.0) or abs(left[-1]["sz"] - right[0]["sz"]) > 1.2:
                continue
            if _crosses_vrule(lx1, rx0, right[0]["oy"] - 6.0, right[0]["oy"] + 2.0):
                continue
            rw = max(g["x1"] for g in right) - rx0
            if any(g not in right and g not in left and not g["is_mark"] and abs(g["oy"] - right[0]["oy"]) <= 2.5 and g["x1"] > lx1 - 0.5 and g["x0"] < lx1 + rw + 0.5 for g in glyphs):
                continue
            dx = lx1 - rx0
            pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in right)
            moves.append((dx, 0.0, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
            moved_ids.update(id(g) for g in right)

    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


def _fix_citation_commas(data: bytes, target_page, source_page=None,
                         moved_out: list | None = None) -> tuple[bytes, int]:
    """`[3-5], ，但` -> `[3-5]，但` and `[30], 訓練` -> `[30]，訓練`.

    A citation keeps its printed comma inside the formula, where the
    translation prompt cannot see it. The sentence then has an ASCII comma, or
    two commas when the model adds its own. The rest of the line follows the
    new mark; without room for that the printed comma stays.
    """
    glyphs = [{"ch": chr(c[0]), "x": c[2][0], "y": c[2][1], "x1": c[3][2], "sz": s["size"], "font": s["font"],
               "bb": c[3]}
              for s in target_page.get_texttrace() if s.get("type") != 3 and tuple(s["dir"]) == (1.0, 0.0)
              for c in s["chars"] if 0 < c[0] <= 0x10FFFF]
    ink = [g for g in glyphs if g["ch"].strip()]
    height = target_page.rect.height

    def segment(at):
        """Glyphs of the text line holding `at`, up to the column gutters."""
        row = sorted((g for g in glyphs if abs(g["y"] - at["y"]) < 0.5 * at["sz"]), key=lambda g: g["x"])
        i = next(k for k, g in enumerate(row) if g is at)
        lo = hi = i
        while lo and row[lo]["x"] - row[lo - 1]["x1"] < 0.8 * at["sz"]:
            lo -= 1
        while hi + 1 < len(row) and row[hi + 1]["x"] - row[hi]["x1"] < 0.8 * at["sz"]:
            hi += 1
        return row[lo:hi + 1]

    def hit(x, y, keys):
        return next((k for k in glyph_keys.near(x, y) if k in keys), None)

    printed = ([l["bbox"] for b in source_page.get_text("dict", flags=0)["blocks"] for l in b.get("lines", ())]
               if source_page is not None else [])
    blocks = {}
    drop, swaps, moves, moved = set(), {}, [], []
    for before, mark, after in zip(ink, ink[1:], ink[2:]):
        if (before["ch"] != "]" or mark["ch"] != "," or abs(mark["y"] - before["y"]) > 0.6
                or not 0 <= mark["x"] - before["x"] < mark["sz"] or abs(after["y"] - mark["y"]) > 0.6
                or not 0 < after["x"] - mark["x"] < 1.8 * mark["sz"]):
            continue
        em = after["sz"]
        doubled = after["ch"] in "，、。；"
        if not doubled and not "\u3400" <= after["ch"] <= "\u9fff":
            continue
        line = segment(mark)
        rest = [g for g in line if g["x"] > (after if doubled else mark)["x"] + 0.05]
        solid = [g for g in rest if g["ch"].strip()]
        delta = mark["x"] + em - solid[0]["x"] if solid else 0.0
        if not doubled and delta > 0:
            left = min(g["x"] for g in line)
            peers = [segment(g) for g in ink if g is not mark and abs(g["x"] - left) < 0.3 * em
                     and 0.5 * em < abs(g["y"] - mark["y"]) < 8 * em]
            right = max((max(g["x1"] for g in row if g["ch"].strip()) for row in peers), default=0.0)
            # The column is as wide as the printed one.
            right = max([right] + [b[2] for b in printed if abs(b[0] - left) < 1.5 * em
                                   and abs(b[3] - mark["y"]) < 8 * em])
            if max(g["x1"] for g in solid) + delta > right + 0.15 * em:
                continue
        if not doubled:
            if not blocks:
                for m in _GLYPH_BLOCK.finditer(data):
                    pos = _POS.search(m.group("body"))
                    if pos:
                        blocks[round(float(pos.group("x")), 1), round(height - float(pos.group("y")), 1)] = m
            sample = next((g for g in ink if g["ch"] == "，" and g["font"] == after["font"]
                           and abs(g["sz"] - em) < 0.05 and hit(g["x"], g["y"], blocks)), None)
            if sample is None:
                continue
            m = blocks[hit(sample["x"], sample["y"], blocks)]
            pos = _POS.search(m.group("body"))
            start = m.start("body") - m.start()
            swaps[round(mark["x"], 1), round(mark["y"], 1)] = (
                m.group(0)[:start + pos.start("x")] + _num(mark["x"]) + b" " + _num(height - mark["y"])
                + m.group(0)[start + pos.end("y"):])
        else:
            drop.add((round(mark["x"], 1), round(mark["y"], 1)))
            keys = frozenset({(round(after["x"], 1), round(after["y"], 1))})
            moves.append((mark["x"] - after["x"], 0.0, lambda x, y, _sz, pset=keys: glyph_keys.among(x, y, pset)))
        if solid and abs(delta) > 0.05:
            keys = frozenset((round(g["x"], 1), round(g["y"], 1)) for g in rest)
            moves.append((delta, 0.0, lambda x, y, _sz, pset=keys: glyph_keys.among(x, y, pset)))
            moved += [(g["x"], g["y"], g["bb"][0] + delta, g["bb"][1], g["bb"][2] + delta, g["bb"][3]) for g in solid]
    if not drop and not swaps:
        return data, 0
    data, edits = _apply_glyph_moves(data, height, moves)
    cuts = []
    for m in _GLYPH_BLOCK.finditer(data):
        pos = _POS.search(m.group("body"))
        if not pos or b"(,)" not in m.group("body") and b"2c>" not in m.group("body").lower():
            continue
        at = float(pos.group("x")), height - float(pos.group("y"))
        if hit(*at, drop):
            cuts.append((*m.span(), b""))
        elif hit(*at, swaps):
            cuts.append((*m.span(), swaps[hit(*at, swaps)]))
    for start, end, new in reversed(cuts):
        data = data[:start] + new + data[end:]
    if moved_out is not None:
        moved_out += moved
    return data, edits + len(cuts)


def _title_rows(page) -> list[dict]:
    """Text rows in the upper part of a page, scripts joined to their row."""
    glyphs = [(chr(c[0]), c[2][0], c[2][1], s["size"], c[3][2])
              for s in page.get_texttrace() if s.get("type") != 3 and tuple(s["dir"]) == (1.0, 0.0)
              for c in s["chars"] if 0 < c[0] <= 0x10FFFF and c[2][1] < 0.42 * page.rect.height]
    rows = []
    for g in sorted(glyphs, key=lambda g: -g[3]):
        row = min((r for r in rows if abs(r["y"] - g[2]) < 0.55 * r["size"]), key=lambda r: abs(r["y"] - g[2]), default=None)
        if row is None:
            row = {"y": g[2], "size": g[3], "glyphs": []}
            rows.append(row)
        row["glyphs"].append(g)
    for r in rows:
        r["glyphs"].sort(key=lambda g: g[1])
        ink = [g for g in r["glyphs"] if g[0].strip()]
        r["text"] = "".join(g[0] for g in ink).replace("\u2011", "-").replace("\u2019", "'")
        r["x0"], r["x1"] = min((g[1] for g in ink), default=0.0), max((g[4] for g in ink), default=0.0)
        r["gap"] = max((b[1] - a[4] for a, b in zip(ink, ink[1:])), default=0.0)
    return [r for r in rows if r["text"]]


def _restore_title_rows(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Printed size and middle for centered author and affiliation rows left untranslated.

    The fallback font is wider, so the engine shrinks such a row to the width of
    the original ink and starts it at the left. The page margins leave room.
    """
    if source_page is None or source_page.number != 0 or source_page.rotation:
        return data, 0
    source = _title_rows(source_page)
    middle = source_page.rect.width / 2
    left = min((w[0] for w in source_page.get_text("words")), default=0.0)
    height = target_page.rect.height
    plan = {}
    for new in _title_rows(target_page):
        same = [r for r in source if r["text"] == new["text"] and abs(r["y"] - new["y"]) < 0.6 * r["size"]]
        if len(same) != 1 or len(new["text"]) < 8:
            continue
        old = same[0]
        if abs(old["x0"] + old["x1"] - 2 * middle) > 8 or old["gap"] > 2 * old["size"]:
            continue
        width = new["x1"] - new["x0"]
        scale = min(old["size"] / new["size"], 2 * (middle - max(left, 24.0)) / width)
        if scale < 1.03:
            continue
        mid = 0.5 * (new["x0"] + new["x1"])
        for g in new["glyphs"]:
            plan[round(g[1], 1), round(g[2], 1)] = (scale, mid, new["y"], old["y"])
    if not plan:
        return data, 0
    out, at, edits = [], 0, 0
    for m in _GLYPH_BLOCK.finditer(data):
        pos = _POS.search(m.group("body"))
        if not pos:
            continue
        x, y = float(pos.group("x")), height - float(pos.group("y"))
        key = next((k for k in glyph_keys.near(x, y) if k in plan), None)
        if key is None:
            continue
        scale, mid, base, target = plan[key]
        start = m.start("body")
        out += [data[at:m.start("size")], _num(float(m.group("size")) * scale, 3), data[m.end("size"):start + pos.start("x")],
                _num(middle + (x - mid) * scale), b" ", _num(height - (target + (y - base) * scale))]
        at = start + pos.end("y")
        edits += 1
    return b"".join(out) + data[at:], edits


def _nudge_rule_crossing_rows(data: bytes, target_page) -> tuple[bytes, int]:
    """Shift single-line table text slightly down when its top crosses a thin row rule."""
    if not data or b"BT" not in data:
        return data, 0
    rules = [
        dr["rect"] for dr in drawing_bounds.paths(target_page)
        if dr["rect"].height <= 1.8 and dr["rect"].width >= 80.0
    ]
    if len(rules) < 2:
        return data, 0
    rules.sort(key=lambda r: (r.y0, r.x0))
    rows = []
    for i, top in enumerate(rules):
        for bot in rules[i + 1:]:
            h = bot.y0 - top.y1
            if h < 8.0:
                continue
            if h > 22.0:
                break
            if abs(top.x0 - bot.x0) <= 4.0 and abs(top.x1 - bot.x1) <= 4.0:
                rows.append((min(top.x0, bot.x0), top.y1, max(top.x1, bot.x1), bot.y0))
                break
    if not rows:
        return data, 0
    t_trace = _trace_lines(target_page)
    moves = []
    for rx0, rtop, rx1, rbot in rows:
        hits = [
            tl for tl in t_trace
            if tl["has_cjk"] and tl["x0"] >= rx0 - 2.0 and tl["x1"] <= rx1 + 2.0
            and rtop - 3.5 <= tl["iy0"] < rtop + 1.2
            and tl["iy1"] <= rbot - 2.0
        ]
        for tl in hits:
            ink_h = tl["iy1"] - tl["iy0"]
            if ink_h <= 0 or ink_h > (rbot - rtop) - 1.5:
                continue
            target_y0 = rtop + 0.5 * ((rbot - rtop) - ink_h)
            down = target_y0 - tl["iy0"]
            if not (0.6 <= down <= 4.0):
                continue
            moves.append((
                0.0,
                -down,
                lambda x, y, _sz, x0=tl["x0"] - 1.0, x1=tl["x1"] + 1.0, oy=tl["oy"]: (
                    x0 <= x <= x1 and abs(y - oy) <= 2.0
                ),
            ))
    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


def _align_table_row_baselines(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Pull CJK table cells back to their source row baseline when dropped by 1.2..4.5pt."""
    if source_page is None or not data or b"BT" not in data:
        return data, 0
    import unicodedata
    _ACCENTS = frozenset("\u02c6\u02c7\u02dc\u02c9\u02d9\u0300\u0301\u0302\u0303\u0304\u0305\u0307\u0308\u0332\u20d7")
    src_glyphs = _glyphs(source_page)
    tgt_glyphs = [
        g for g in _glyphs(target_page)
        if not unicodedata.combining(g["char"])
        and g["char"] not in _ACCENTS
        and (g["right"] - g["x"]) >= 0.6
    ]
    if not src_glyphs or not tgt_glyphs:
        return data, 0

    def _tight_rows(glyphs, tol: float = 0.8):
        bands = []
        for g in sorted(glyphs, key=lambda g: (g["y"], g["x"])):
            if bands and abs(g["y"] - bands[-1][0]["y"]) <= tol:
                bands[-1].append(g)
            else:
                bands.append([g])
        return [sorted(b, key=lambda g: g["x"]) for b in bands]

    h_rules = None

    def _crosses_hrule(x0: float, x1: float, y_lo: float, y_hi: float) -> bool:
        nonlocal h_rules
        if h_rules is None:
            h_rules = [
                dr["rect"] for dr in drawing_bounds.paths(target_page)
                if dr["rect"].height <= 1.8 and dr["rect"].width >= 20.0
            ]
        return any(x0 < rr.x1 and x1 > rr.x0 and y_lo <= rr.y1 and y_hi >= rr.y0 for rr in h_rules)

    def _has_han_continuation(x0: float, x1: float, y0: float, sz: float) -> bool:
        return any(
            _has_han(o)
            and min(max(g["right"] for g in o), x1) - max(min(g["x"] for g in o), x0) > 1.0
            and 0.5 * sz < (sum(g["y"] for g in o) / len(o)) - y0 <= 1.65 * sz
            and not _crosses_hrule(x0, x1, y0 + 0.15 * sz, (sum(g["y"] for g in o) / len(o)) - 0.8 * sz)
            for o in tgt_runs
        )

    moves = []
    # Only touch compact left-side CJK cells sharing a tight single baseline;
    # avoid _lines() chaining adjacent compact table rows into one cluster.
    tgt_runs = []
    for ln in _tight_rows(tgt_glyphs):
        sz = max(g["size"] for g in ln)
        for cl in _clusters(ln, max(5.0, 0.55 * sz)):
            tgt_runs.append(cl)
    for cl in tgt_runs:
        if not _has_han(cl) or len(cl) > 16:
            continue
        cx0 = min(g["x"] for g in cl)
        cx1 = max(g["right"] for g in cl)
        coy = sum(g["y"] for g in cl) / len(cl)
        csz = max(g["size"] for g in cl)
        # A translated neighbour is reliable only for a short cell touching
        # the rule below both columns. The original baselines must agree too.
        sib = None
        for other in tgt_runs:
            if other is cl:
                continue
            ox0 = min(g["x"] for g in other)
            ox1 = max(g["right"] for g in other)
            if ox0 <= cx1 + 4.0 or ox0 - cx1 > 220.0:
                continue
            ooy = sum(g["y"] for g in other) / len(other)
            osz = max(g["size"] for g in other)
            if 1.2 <= coy - ooy <= 4.5 and abs(osz - csz) <= 1.0:
                if _has_han(other) and not (
                    len(cl) <= 8 and abs(osz - csz) < .3
                    and _crosses_hrule(cx0, cx1, coy, coy + .12 * csz)
                    and any(r.x0 <= cx0 and r.x1 >= ox1 and coy <= r.y0 <= coy + .12 * csz
                            for r in h_rules)
                ):
                    continue
                if any(
                    cx1 + 1.0 <= g["x"] and g["right"] <= ox0 - 1.0
                    and ooy - 2.0 <= g["y"] <= coy + 2.0
                    and g["char"] not in ".·…"
                    for g in tgt_glyphs
                ):
                    continue
                sib = (ox0, ooy, ox1, osz)
                break
        if sib is None:
            continue
        # Do not pull only the top line of a multi-line wrapped header when both
        # columns continue onto a Han line below without an intervening rule.
        if _has_han_continuation(cx0, cx1, coy, csz) and _has_han_continuation(sib[0], sib[2], sib[1], sib[3]):
            continue
        # Confirm source has matching left and right glyphs on sib[1]'s own
        # baseline (never use a page-wide averaged line y across columns).
        has_left = any(
            abs(g["x"] - cx0) <= 10.0 and abs(g["y"] - sib[1]) <= 1.2
            for g in src_glyphs
        )
        has_right = any(
            abs(g["x"] - sib[0]) <= 12.0 and abs(g["y"] - sib[1]) <= 1.2
            for g in src_glyphs
        )
        if not (has_left and has_right):
            continue
        up = coy - sib[1]
        # Never pull across a horizontal rule or into another run's baseline above.
        if _crosses_hrule(cx0, cx1, coy - up - csz * 0.75, coy - csz * 0.1):
            continue
        if any(
            o is not cl and min(max(g["right"] for g in o), cx1) - max(min(g["x"] for g in o), cx0) > 1.0
            and 0.0 < (coy - up) - (sum(g["y"] for g in o) / len(o)) < 0.75 * csz
            for o in tgt_runs
        ):
            continue
        pts = frozenset((round(g["x"], 1), round(g["y"], 1)) for g in cl)
        moves.append((0.0, up, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


def _fix_vertical_cjk_overlaps(data: bytes, target_page, source_page=None) -> tuple[bytes, int]:
    """Lift CJK lines dropped slightly below baseline, or spread cramped same-column CJK/URL pairs."""
    if not data or b"BT" not in data:
        return data, 0
    import unicodedata
    _ACCENTS = frozenset("\u02c6\u02c7\u02dc\u02c9\u02d9\u0300\u0301\u0302\u0303\u0304\u0305\u0307\u0308\u0332\u20d7")
    glyphs = []
    for sp in target_page.get_texttrace():
        if sp.get("type") == 3:
            continue
        d = sp.get("dir", (1.0, 0.0))
        if d[0] < 0.9 or abs(d[1]) > 0.2:
            continue
        sz = float(sp.get("size") or 0.0)
        if not (4.5 <= sz <= 20.0):
            continue
        fname = sp.get("font", "")
        sp_math = bool(_MATH_FONT_RE.search(fname))
        for code, _gid, origin, box in sp["chars"]:
            if not 0 <= code <= 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            if unicodedata.combining(ch) or ch in _ACCENTS or (float(box[2]) - float(box[0])) < 0.6:
                continue
            glyphs.append({
                "ch": ch, "sz": sz, "font": fname,
                "is_math": sp_math,
                "is_cjk": _wide(ch) and ch not in _NON_HAN_WIDE,
                "ox": float(origin[0]), "oy": float(origin[1]),
                "x0": float(box[0]), "x1": float(box[2]),
                "y0": float(box[1]), "y1": float(box[3]),
            })
    if len(glyphs) < 2:
        return data, 0
    # Cluster glyphs into horizontal line runs; keep gaps > 12pt separate so
    # an index entry stays distinct from its right-hand page number.
    runs = []
    for g in sorted(glyphs, key=lambda g: (round(g["oy"], 1), g["x0"])):
        placed = False
        for r in reversed(runs):
            if abs(g["oy"] - r["oy"]) <= max(2.0, 0.22 * max(g["sz"], r["sz"])):
                if -2.0 <= g["x0"] - r["x1"] <= 12.0:
                    r["glyphs"].append(g)
                    r["x0"] = min(r["x0"], g["x0"])
                    r["x1"] = max(r["x1"], g["x1"])
                    r["y0"] = min(r["y0"], g["y0"])
                    r["y1"] = max(r["y1"], g["y1"])
                    r["sz"] = max(r["sz"], g["sz"])
                    r["has_cjk"] = r["has_cjk"] or g["is_cjk"]
                    r["has_math"] = r["has_math"] or g["is_math"]
                    placed = True
                    break
            elif g["oy"] - r["oy"] > 4.0:
                break
        if not placed:
            runs.append({
                "glyphs": [g], "oy": g["oy"], "sz": g["sz"],
                "x0": g["x0"], "x1": g["x1"], "y0": g["y0"], "y1": g["y1"],
                "has_cjk": g["is_cjk"], "has_math": g["is_math"],
            })
    if len(runs) < 2:
        return data, 0
    h_rules = None

    def _crosses_hrule(x0: float, x1: float, y_lo: float, y_hi: float) -> bool:
        nonlocal h_rules
        if h_rules is None:
            h_rules = [
                dr["rect"] for dr in drawing_bounds.paths(target_page)
                if dr["rect"].height <= 1.8 and dr["rect"].width >= 20.0
            ]
        return any(x0 < rr.x1 and x1 > rr.x0 and y_lo <= rr.y1 and y_hi >= rr.y0 for rr in h_rules)

    runs.sort(key=lambda r: (r["y0"], r["x0"]))
    moves = []
    # Process top-to-bottom so lifting row k updates its y-bounds before checking row k+1.
    for i, a in enumerate(runs):
        a_is_prose_latin = (not a["has_cjk"] and not a["has_math"] and len(a["glyphs"]) >= 4)
        if not a["has_cjk"] and not a_is_prose_latin:
            continue
        ov = 0.0
        colliding_b = None
        for b in runs[i + 1:]:
            if b["y0"] >= a["y1"]:
                break
            if b["y0"] <= a["y0"] + 3.0:
                continue
            if not a["has_cjk"] and not b["has_cjk"]:
                continue
            if abs(a["sz"] - b["sz"]) > (5.8 if len(a["glyphs"]) >= 4 and len(b["glyphs"]) >= 4 else 3.0):
                continue
            # Never treat inline math subscripts/superscripts as a colliding prose
            # row (even when digits/Roman letters use a text font like LinLibertineT
            # or multiple subscripts sit within 12pt of each other).
            if not b["has_cjk"]:
                if len(b["glyphs"]) <= 2:
                    continue
                if a["has_math"] and b["has_math"] and b["sz"] <= 0.85 * a["sz"]:
                    continue
                if (a["has_math"] and b["sz"] <= 0.82 * a["sz"]
                        and (b["oy"] - a["oy"]) <= 0.65 * a["sz"]):
                    continue
            ox = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
            if ox >= 1.0:
                cur_ov = a["y1"] - b["y0"]
                if cur_ov > ov:
                    ov = cur_ov
                    colliding_b = b
        if not (0.5 <= ov <= 9.0):
            continue
        # For cramped same-column prose/URL pairs (e.g. dy=7.5pt at 10.9pt font),
        # push the lower row down into available whitespace before trying a gentle lift.
        if (ov >= 1.5 or (not a["has_cjk"] and ov >= 1.0)) and colliding_b is not None:
            b = colliding_b
            dy = b["oy"] - a["oy"]
            min_sz = min(a["sz"], b["sz"])
            ref_sz = max(a["sz"], b["sz"])
            ox = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
            min_w = min(a["x1"] - a["x0"], b["x1"] - b["x0"])
            if 0.45 * min_sz <= dy < max(0.92 * min_sz, 0.92 * ref_sz) and len(b["glyphs"]) >= 4 and ox >= max(18.0, 0.25 * min_w):
                avail_down = 8.0
                for nxt in runs:
                    if nxt is a or nxt is b:
                        continue
                    if min(nxt["x1"], b["x1"]) - max(nxt["x0"], b["x0"]) < 1.0:
                        continue
                    if nxt["y0"] >= b["y1"] - 1.0:
                        avail_down = min(avail_down, nxt["y0"] - b["y1"] - 0.5)
                need = max(0.0, 1.15 * min_sz - dy)
                down = min(need, max(0.0, avail_down))
                if down >= 1.5 and not _crosses_hrule(b["x0"], b["x1"], b["y1"], b["y1"] + down):
                    bpts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in b["glyphs"])
                    moves.append((0.0, -down, lambda x, y, _sz, pset=bpts: glyph_keys.among(x, y, pset)))
                    b["y0"] += down
                    b["y1"] += down
                    b["oy"] += down
                    for g in b["glyphs"]:
                        g["oy"] += down
                    ov = max(0.0, a["y1"] - b["y0"])
                if ov <= 0.5:
                    continue
                if not a["has_cjk"] and ov >= 1.0 and not _crosses_hrule(a["x0"], a["x1"], a["y1"] - 0.5, a["y1"] + 3.0):
                    want_up = min(3.5, ov + 1.5)
                    avail_up = want_up
                    for prev in runs[:i]:
                        if min(prev["x1"], a["x1"]) - max(prev["x0"], a["x0"]) < 1.0:
                            continue
                        if prev["y1"] <= a["y0"] + 0.4:
                            avail_up = min(avail_up, a["y0"] - prev["y1"] - 1.0)
                    if avail_up >= 1.0 and not _crosses_hrule(a["x0"], a["x1"], a["y0"] - avail_up, a["y0"]):
                        pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in a["glyphs"])
                        moves.append((0.0, avail_up, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
                        a["y0"] -= avail_up
                        a["y1"] -= avail_up
                        a["oy"] -= avail_up
                        for g in a["glyphs"]:
                            g["oy"] -= avail_up
                        continue
            if ov > 4.5:
                if dy >= max(0.92 * min_sz, 0.96 * ref_sz):
                    continue
                # Try gentle upward lift of row `a` too if free space exists above.
                avail_up = min(6.0, ov)
                for prev in runs[:i]:
                    if min(prev["x1"], a["x1"]) - max(prev["x0"], a["x0"]) < 1.0:
                        continue
                    if prev["y1"] <= a["y0"] + 0.4:
                        avail_up = min(avail_up, a["y0"] - prev["y1"] - 0.35)
                if avail_up >= 1.0 and not _crosses_hrule(a["x0"], a["x1"], a["y0"] - avail_up, a["y0"]):
                    pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in a["glyphs"])
                    moves.append((0.0, avail_up, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
                    a["y0"] -= avail_up
                    a["y1"] -= avail_up
                    a["oy"] -= avail_up
                    for g in a["glyphs"]:
                        g["oy"] -= avail_up
                continue
        if not a["has_cjk"]:
            continue
        # Prefer lifting back to a same-row non-CJK sibling's top when available.
        want = ov + 0.8
        for s in runs:
            if s is a or s["has_cjk"]:
                continue
            if abs(s["sz"] - a["sz"]) <= 2.0 and s["x0"] > a["x1"] and s["x0"] - a["x1"] <= 120.0:
                if min(s["y1"], a["y1"]) - max(s["y0"], a["y0"]) >= 0.4 * min(s["sz"], a["sz"]):
                    sib_dy = a["y0"] - s["y0"]
                    if 0.8 <= sib_dy <= 4.0:
                        want = max(want, sib_dy)
                        break
        want = min(want, 3.2)
        # Never push into a run above or across a horizontal rule.
        avail_up = want
        for prev in runs[:i]:
            if min(prev["x1"], a["x1"]) - max(prev["x0"], a["x0"]) < 1.0:
                continue
            if prev["y1"] <= a["y0"] + 0.4:
                avail_up = min(avail_up, a["y0"] - prev["y1"] - 0.35)
        if avail_up < ov + 0.25:
            continue
        up = min(want, avail_up)
        if _crosses_hrule(a["x0"], a["x1"], a["y0"] - up, a["y0"]):
            continue
        pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in a["glyphs"])
        moves.append((0.0, up, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
        a["y0"] -= up
        a["y1"] -= up
        a["oy"] -= up
        for g in a["glyphs"]:
            g["oy"] -= up
    if not moves:
        return data, 0
    return _apply_glyph_moves(data, target_page.rect.height, moves)


_ASCII_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_SUBFIG_TAIL_RE = re.compile(r"^([a-zA-Z]|i{1,3}|iv|v|vi{0,3})[)）]")
_SAFE_DRAW_OPS = ("BT", "Tf", "TD", "Tj", "ET")
_WORD_BOUNDARY_BAD = frozenset("/._:@-‑—–\\")


def _wrapped_prefix(left: str, right: str, source: str) -> str:
    """Return a source-confirmed suffix to move to the continuation line."""
    match = re.search(r"(?<![A-Za-z0-9_./:-])(\d{1,6}(?:\.\d+)?)$", left)
    decimal = re.search(r"(?<![A-Za-z0-9_./:+-])\d{1,6}\.\d*$", left)
    fraction = re.match(r"\d+", right)
    if decimal and fraction:
        value = re.escape(decimal[0] + fraction[0])
        if re.search(r"(?<![\d.])" + value + r"(?!\d)", source):
            return decimal[0]
    unit = re.match(r"(?:GHz|MHz|GB|MB|[KMBT])(?![A-Za-z0-9_/])", right)
    if match and unit:
        number = match[1]
        token = re.escape(number + unit[0])
        if re.search(r"(?<![A-Za-z0-9_./:-])" + token + r"(?![A-Za-z0-9_/])", source):
            before = left[:match.start()]
            model = re.search(r"(?<![A-Za-z0-9_./-])[A-Z][A-Za-z0-9]{1,15}[-‑‐]\d{1,4}[ \xa0]$", before)
            if model and model[0][:-1].replace("‑", "-").replace("‐", "-") + " " + number + unit[0] in source:
                return model[0] + number
            return (before[-1:] if before.endswith(("（", "(")) else "") + number
    cite = re.search(r"(?:\[|(?<=[、, ]))([A-Z]{2,6})$", left)
    year = re.match(r"(\d{2}[a-z]?)(?=\])", right)
    if cite and year and re.search(r"(?<![A-Za-z0-9])" + cite[1] + year[1] + r"\]", source):
        return cite[0]
    return ""


def _rejoin_wrapped_tokens(src_page, page) -> int:
    """Reunite split words, subfigure labels, measurements and citations.

    Operates strictly on single-stream pages with plain `[BT, Tf, TD, Tj, ET]`
    glyph draws so math/vector drawings and column margins are never disturbed.
    No zero-width joiners are injected into the PDF text layer.
    """
    import formula_groups as fg
    if page.rotation or len(page.get_contents()) != 1:
        return 0
    doc = page.parent
    ref, = page.get_contents()
    data = doc.xref_stream(ref) or b""
    ops = fg.order.parse_ops(data)
    runs = fg.read_runs(page, ops)
    if len(runs) < 4:
        return 0
    source = src_page.get_text("text")
    src_words = {w.lower() for w in _ASCII_WORD_RE.findall(source)}

    # Group sequential runs into visual lines inside the same column stream,
    # keeping raised/lowered inline math scripts (e.g. `10^-1`) on their host line.
    lines: list[list] = []
    cur: list = []
    line_base_y = 0.0
    line_base_sz = 1.0
    for r in runs:
        if not cur:
            cur = [r]
            line_base_y = r.y
            line_base_sz = max(r.size, 1.0)
            continue
        prev = cur[-1]
        is_script_shift = (
            abs(r.y - line_base_y) <= 0.55 * line_base_sz
            and (r.math or prev.math or ops[r.pos - 1].name == "Tm")
            and -1.5 <= r.x - prev.x <= 40.0
        )
        same_line = (
            abs(r.y - line_base_y) <= 0.35 * max(r.size, line_base_sz)
            and r.x >= prev.x - 1.5
        )
        if same_line or is_script_shift:
            cur.append(r)
            if not (r.math or ops[r.pos - 1].name == "Tm") and r.size >= line_base_sz - 0.5:
                line_base_y = r.y
                line_base_sz = max(r.size, 1.0)
        else:
            lines.append(cur)
            cur = [r]
            line_base_y = r.y
            line_base_sz = max(r.size, 1.0)
    if cur:
        lines.append(cur)
    if len(lines) < 2:
        return 0

    def _is_td_safe(r, *, allow_math=False) -> bool:
        return (
            (allow_math or not r.math)
            and r.safe
            and [o.name for o in ops[r.pos - 3:r.pos + 2]] == list(_SAFE_DRAW_OPS)
            and abs(ops[r.pos - 1].operands[0][1] - r.x) <= 0.05
            and abs(ops[r.pos - 1].operands[1][1] + r.y - page.rect.height) <= 0.05
        )

    def _is_shift_safe(r) -> bool:
        if _is_td_safe(r):
            return True
        prev_op = ops[r.pos - 1]
        if prev_op.name == "Tm" and len(prev_op.operands) == 6:
            return (
                abs(prev_op.operands[4][1] - r.x) <= 0.05
                and abs(prev_op.operands[5][1] + r.y - page.rect.height) <= 0.05
            )
        return False

    def _shift_x_edit(r, dx: float):
        op = ops[r.pos - 1]
        if op.name == "TD":
            nx = op.operands[0][1] + dx
            ny = op.operands[1][1]
            return (op.start, op.end, f" {nx:.5f} {ny:.5f} TD ".encode("ascii"))
        vals = [o[1] for o in op.operands]
        vals[4] += dx
        enc = " ".join(f"{v:.6f}".rstrip("0").rstrip(".") or "0" for v in vals)
        return (op.start, op.end, f" {enc} Tm ".encode("ascii"))

    # Collect short thin vector strokes (overbars/fraction bars/radicals) so we
    # never shift a `Tm` formula whose vector bar would be left behind.
    short_strokes = []
    for d in drawing_bounds.paths(page):
        dr = d.get("rect")
        if dr and dr.width <= 32.0 and dr.height <= 14.0:
            short_strokes.append(dr)

    def _col_right(idx: int) -> float:
        base_x0 = lines[idx][0].x
        base_sz = lines[idx][0].size
        peers = [
            max(x.right for x in ln)
            for k in range(max(0, idx - 6), min(len(lines), idx + 7))
            for ln in (lines[k],)
            if abs(ln[0].x - base_x0) <= 24.0 and abs(ln[0].size - base_sz) <= 1.2
        ]
        # Allow a tiny half-glyph overhang inside the column margin; never cross page edge.
        col_max = max(peers) if peers else max(x.right for x in lines[idx])
        return min(page.rect.width - 12.0, col_max + 0.45 * base_sz)

    edits: list[tuple[int, int, bytes]] = []
    touched_lines: set[int] = set()
    page_h = page.rect.height

    for i in range(len(lines) - 1):
        if i in touched_lines or (i + 1) in touched_lines:
            continue
        prev_ln, next_ln = lines[i], lines[i + 1]
        p_end = len(prev_ln)
        while p_end > 0 and not prev_ln[p_end - 1].text.strip():
            p_end -= 1
        n_start = 0
        while n_start < len(next_ln) and not next_ln[n_start].text.strip():
            n_start += 1
        if p_end == 0 or n_start >= len(next_ln):
            continue
        p_last = prev_ln[p_end - 1]
        n_first = next_ln[n_start]
        em = max(p_last.size, n_first.size, 1.0)
        dy = n_first.y - p_last.y
        if not (0.75 * em <= dy <= 2.3 * em):
            continue
        if abs(p_last.size - n_first.size) > 0.35:
            continue
        if n_first.x > prev_ln[0].x + 28.0:
            continue
        # If the next line is full, try bringing a short citation year back
        # to its prefix. Use the source column edge, never the page width.
        if (not n_start and p_end == len(prev_ln) and len(next_ln) >= 4
                and p_last.text.isupper() and n_first.text.isdigit()):
            left = "".join(r.text for r in prev_ln)
            right = "".join(r.text for r in next_ln)
            prefix = _wrapped_prefix(left, right, source)
            year = next_ln[:3]
            if (prefix and re.fullmatch(r"\d\d\]", "".join(r.text for r in year))
                    and all(_is_td_safe(r) and abs(r.y - n_first.y) < 0.1 * em for r in year)
                    and all(abs(a.right - b.x) < 0.2 * em for a, b in zip(year, year[1:]))):
                edge = p_last.right + year[-1].right - n_first.x
                margins = [b[2] for b in src_page.get_text("blocks") if b[6] == 0
                           and abs(b[0] - n_first.x) < em and abs(b[2] - p_last.right) <= 2.5 * em]
                # Include inline superscripts which the visual grouping may
                # have split into separate runs. Reject any adjacent columns.
                row = [r for r in runs if abs(r.y - n_first.y) < 0.65 * em and r.x >= n_first.x - 0.1]
                if (margins and edge <= min(page.rect.width - em, max(margins) + 0.4 * em)
                        and row[:3] == year and len(row) > 3
                        and not any(r.right > p_last.right + 0.1 and r.x < edge + 0.1 * em
                                    and abs(r.y - p_last.y) < 0.65 * em for r in runs)
                        and all(-0.2 * em <= b.x - a.right <= em for a, b in zip(row, row[1:]))
                        and all(_is_shift_safe(r) or (r.math and re.fullmatch(r"[A-Za-z.]", r.text)
                                and _is_td_safe(r, allow_math=True)) for r in row)
                        and not any(dr.y1 >= n_first.y - em and dr.y0 <= n_first.y + 0.3 * em
                                    for dr in short_strokes)):
                    for r in year:
                        td = ops[r.pos - 1]
                        nx = p_last.right + r.x - n_first.x
                        edits.append((td.start, td.end, f" {nx:.5f} {page_h - p_last.y:.5f} TD ".encode("ascii")))
                    for r in row[3:]:
                        edits.append(_shift_x_edit(r, n_first.x - row[3].x))
                    touched_lines.update(k for k, line in enumerate(lines)
                                         if abs(line[0].y - n_first.y) < 0.65 * em)
                    touched_lines.add(i)
                    continue
        numeric_wrap = n_first.text.isdigit() and (p_last.text == "." or p_last.text.isdigit())
        def movable(r):
            return _is_shift_safe(r) or (numeric_wrap and r.text in ("µ", "μ")
                                         and _is_td_safe(r, allow_math=True))
        if not all(movable(r) for r in next_ln[n_start:]):
            continue
        has_tm = any(ops[r.pos - 1].name == "Tm" for r in next_ln[n_start:])
        if has_tm and short_strokes:
            nx0 = min(r.x for r in next_ln[n_start:])
            nx1 = max(r.right for r in next_ln[n_start:])
            ny0 = min(r.y - r.size for r in next_ln[n_start:])
            ny1 = max(r.y + 0.3 * r.size for r in next_ln[n_start:])
            if any(
                not (dr.x1 < nx0 or dr.x0 > nx1 or dr.y1 < ny0 or dr.y0 > ny1)
                for dr in short_strokes
            ):
                continue

        move_runs = None
        # Case (a): line ends with `(` / `（`, next line starts with short subfig label `c)`.
        if p_last.text in ("(", "（"):
            head_txt = "".join(r.text for r in next_ln[n_start:n_start + 6])
            if _SUBFIG_TAIL_RE.match(head_txt) and _is_td_safe(p_last):
                before_ch = prev_ln[p_end - 2].text if p_end >= 2 else ""
                if not before_ch or not (before_ch.isascii() and before_ch.isalpha()):
                    move_runs = [p_last]

        # Case (b): line ends with an ASCII word prefix split mid-word without hyphen.
        if move_runs is None and p_last.text.isascii() and p_last.text.isalpha():
            tail_start = p_end
            while (tail_start > 0 and prev_ln[tail_start - 1].text.isascii()
                   and prev_ln[tail_start - 1].text.isalpha()):
                tail_start -= 1
            tail = prev_ln[tail_start:p_end]
            prev_sep = prev_ln[tail_start - 1].text if tail_start > 0 else " "
            before_ok = (tail_start == 0) or (
                not prev_sep.strip()
                or (prev_sep not in _WORD_BOUNDARY_BAD
                    and not (prev_sep.isascii() and prev_sep.isalnum())
                    and ord(prev_sep) > 127)
            )
            if tail and 1 <= len(tail) <= 6 and before_ok:
                head_end = n_start
                while (head_end < len(next_ln) and next_ln[head_end].text.isascii()
                       and next_ln[head_end].text.isalpha()):
                    head_end += 1
                head = next_ln[n_start:head_end]
                after_ok = (head_end == len(next_ln)) or (
                    next_ln[head_end].text not in _WORD_BOUNDARY_BAD
                    and not (next_ln[head_end].text.isascii() and next_ln[head_end].text.isdigit())
                )
                if head and 1 <= len(head) <= 8 and after_ok and all(_is_td_safe(r) for r in tail):
                    tail_s = "".join(r.text for r in tail)
                    head_s = "".join(r.text for r in head)
                    joined = (tail_s + head_s).lower()
                    if head_s.islower() and joined in src_words and all(
                        abs(tail[k + 1].x - tail[k].right) <= 0.15 * em for k in range(len(tail) - 1)
                    ):
                        move_runs = tail

        # A typesetter may split one physical line into several runs around
        # superscripts. Do not move a fragment into a neighbouring text run.
        if (not move_runs and p_end == len(prev_ln) and not n_start and not has_tm
                and (numeric_wrap or (p_last.text.isdigit() and n_first.text.isupper())
                     or (p_last.text.isupper() and n_first.text.isdigit()))):
            left = "".join(r.text for r in prev_ln)
            right = "".join(r.text for r in next_ln)
            prefix = _wrapped_prefix(left, right, source)
            if prefix and len(prefix) < p_end and (
                    abs(prev_ln[0].x - n_first.x) < 3 * em
                    or any(abs(r.y - p_last.y) < 0.2 * em and abs(r.x - n_first.x) < 3 * em
                           for r in runs)):
                tail = prev_ln[-len(prefix):]
                if (all(len(r.text) == 1 and _is_td_safe(r) and abs(r.y - p_last.y) < 0.1 * em
                        for r in tail)
                        and all(abs(a.right - b.x) <= 0.2 * em for a, b in zip(tail, tail[1:]))
                        and all(abs(r.y - n_first.y) < 0.1 * em for r in next_ln)):
                    move_runs = tail
        if not move_runs:
            continue
        x0 = move_runs[0].x
        x1 = move_runs[-1].right
        dx = x1 - x0
        if dx <= 0.5:
            continue
        next_right = max(r.right for r in next_ln[n_start:])
        if next_right + dx > _col_right(i + 1):
            continue
        if any(abs(r.y - n_first.y) < 0.75 * em and r.right > next_right
               and r.x < next_right + dx + 0.1 * em
               for line in lines if line is not next_ln for r in line):
            continue
        target_x = n_first.x
        target_pdf_y = page_h - n_first.y
        for r in move_runs:
            td = ops[r.pos - 1]
            nx = target_x + (r.x - x0)
            edits.append((td.start, td.end, f" {nx:.5f} {target_pdf_y:.5f} TD ".encode("ascii")))
        for r in next_ln[n_start:]:
            edits.append(_shift_x_edit(r, dx))
        touched_lines.add(i)
        touched_lines.add(i + 1)

    if edits:
        chunks = []
        prev = 0
        for start, end, repl in sorted(edits, key=lambda e: e[0]):
            if start < prev:
                continue
            chunks.append(data[prev:start])
            chunks.append(repl)
            prev = end
        chunks.append(data[prev:])
        doc.update_stream(ref, b"".join(chunks))
    return len(edits)


def _is_bold_font_name(name: str, flags: int = 0) -> bool:
    low = (name or "").lower()
    return bool(flags & 16) or any(k in low for k in ("bold", "medi", "demi", "semi", "black", "heavy"))


def _rejoin_decimal_points(src_page, page) -> int:
    """Move a stranded source point into its reserved slot, including in copy order.

    A separately encoded decimal point can be emitted after the translated
    line at its *old* origin. Only move that existing draw, never invent a
    separator from the presence of two adjacent digits alone.
    """
    if page.rotation or src_page.rotation or len(page.get_contents()) != 1:
        return 0
    ref, = page.get_contents()
    data = page.parent.xref_stream(ref) or b''
    if b'(.)' not in data and b'<2e>' not in data.lower():
        return 0
    src = _glyphs(src_page)
    decimals = {}
    for a, dot, b in zip(src, src[1:], src[2:]):
        if not (dot['char'] == '.' and a['char'].isdecimal() and b['char'].isdecimal()):
            continue
        em = dot['size']
        if (em > 0 and max(abs(g['y'] - dot['y']) for g in (a, b)) < .12 * em
                and max(abs(a['right'] - dot['x']), abs(dot['right'] - b['x'])) < .2 * em):
            decimals.setdefault((round(dot['x'], 1), round(dot['y'], 1)), []).append((a, dot, b))
    if not decimals:
        return 0

    import formula_groups as fg
    ops = fg.order.parse_ops(data)
    runs = fg.read_runs(page, ops)
    points = {}
    pairs = {}
    for i, r in enumerate(runs):
        if r.text == '.':
            points.setdefault((round(r.x, 1), round(r.y, 1)), []).append(i)
        if i and r.text.isdecimal() and runs[i-1].text.isdecimal():
            pairs.setdefault((runs[i-1].text[-1], r.text[0]), []).append(i)

    def standalone(r):
        # Reordering a self-contained graphics state is safe only for plain,
        # independent glyph draws, not relative advances or transformed Forms.
        k = r.pos
        return (k >= 6 and r.safe and abs(r.size - r.em) < .01
                and tuple(o.name for o in ops[k-6:k+3]) == ('q', 'g', 'G', *_SAFE_DRAW_OPS, 'Q')
                and abs(ops[k-1].operands[0][1] - r.x) < .01
                and abs(ops[k-1].operands[1][1] + r.y - page.rect.height) < .01)

    proposals = {}
    for key, originals in decimals.items():
        if len(originals) != 1 or len(points.get(key, ())) != 1:
            continue
        a, src_dot, b = originals[0]
        j, = points[key]
        dot = runs[j]
        if not standalone(dot) or abs(dot.em - src_dot['size']) > .1 or dot.right <= dot.x:
            continue
        slots = []
        for i in pairs.get((a['char'], b['char']), ()):
            left, right = runs[i-1:i+1]
            em = left.em
            gap = right.x - left.right
            if not (i < j and em > 0 and left.font == right.font and left.color == right.color == dot.color
                    and abs(left.y - right.y) < .05 * em and abs(right.em - em) < .05 * em
                    and .16 * em < gap < .45 * em and .18 * em < abs(dot.y - left.y) < .8 * em
                    and abs(dot.x - left.right) < em and standalone(left) and standalone(right)):
                continue
            width = (dot.right - dot.x) * em / dot.em
            if abs(width - gap) > .08 * em:
                continue
            # No intervening painting or change of graphics context.
            if right.pos != left.pos + 9 or (dot.pos - right.pos) % 9:
                continue
            if not all(standalone(other) for other in runs[i+1:j]) or dot.pos - right.pos != 9 * (j-i):
                continue
            slots.append((right.pos, left.right + (gap-width)/2, left.y, em))
        if len(slots) != 1:
            continue
        pos, x, y, size = slots[0]
        start, end = ops[dot.pos-6].start, ops[dot.pos+2].end
        at = ops[pos-6].start
        # Scale the existing point with its digits; keep the encoded glyph,
        # font resource and graphics state. Reject unfamiliar Tf syntax.
        tf, td = ops[dot.pos-2:dot.pos]
        font = re.fullmatch(rb'(/[^\s]+)\s+[\d.]+\s+Tf', data[tf.start:tf.end])
        if not font:
            continue
        block = (data[start:tf.start] + font[1] +
                 f' {size:.6f} Tf {x:.6f} {page.rect.height-y:.6f} TD '.encode('ascii') +
                 data[td.end:end] + b' ')
        proposals.setdefault(at, []).append(((start, end, b' '), (at, at, block)))
    edits = [edit for options in proposals.values() if len(options) == 1 for edit in options[0]]
    if edits:
        page.parent.update_stream(ref, fg._splice(data, edits))
    return len(edits) // 2


def _restore_runin_heading_gaps(src_page, page) -> int:
    """Restore visible gap after a bold run-in heading when translation collapses it to 0pt."""
    import formula_groups as fg
    if page.rotation or len(page.get_contents()) != 1:
        return 0
    src_spans = []
    for blk in src_page.get_text("dict").get("blocks", ()):
        for ln in blk.get("lines", ()):
            for s in ln.get("spans", ()):
                if s.get("text", "").strip():
                    src_spans.append(s)
    src_rows: list[list[dict]] = []
    for s in sorted(src_spans, key=lambda sp: (sp["bbox"][1], sp["bbox"][0])):
        s_em = max(float(s.get("size", 0.0)), 1.0)
        sy = 0.5 * (s["bbox"][1] + s["bbox"][3])
        placed = False
        for row in reversed(src_rows[-8:]):
            r0 = row[0]
            r_em = max(float(r0.get("size", 0.0)), 1.0)
            ry = 0.5 * (r0["bbox"][1] + r0["bbox"][3])
            if abs(sy - ry) <= 0.45 * max(s_em, r_em):
                row.append(s)
                placed = True
                break
        if not placed:
            src_rows.append([s])
    src_heads = []
    for row in src_rows:
        row.sort(key=lambda sp: sp["bbox"][0])
        if len(row) < 2:
            continue
        s0, s1 = row[0], row[1]
        t0 = s0["text"].strip()
        if (len(t0) > 28 or t0.endswith((":", "：", ".", "。"))
                or not _is_bold_font_name(s0.get("font", ""), int(s0.get("flags", 0)))
                or _is_bold_font_name(s1.get("font", ""), int(s1.get("flags", 0)))):
            continue
        em = max(float(s0.get("size", 0.0)), float(s1.get("size", 0.0)), 1.0)
        gap = s1["bbox"][0] - s0["bbox"][2]
        # A distant numeric cell after a bold row label is not run-in prose.
        # Use the same gutter limit here as when extending the rest of the line.
        if not any(ch.isalpha() for ch in s1['text']):
            continue
        if 0.65 * em <= gap <= 2.5 * em and abs(s1["bbox"][1] - s0["bbox"][1]) <= 0.45 * em:
            # Restrict line_x1 to the same column (stop if a large column gutter appears).
            line_x1 = s1["bbox"][2]
            prev_x1 = s1["bbox"][2]
            for sp in row[2:]:
                if sp["bbox"][0] - prev_x1 > 2.5 * em:
                    break
                line_x1 = max(line_x1, sp["bbox"][2])
                prev_x1 = max(prev_x1, sp["bbox"][2])
            src_heads.append((s0["bbox"][0], s0["bbox"][1], line_x1, em, gap))
    if not src_heads:
        return 0

    doc = page.parent
    ref, = page.get_contents()
    data = doc.xref_stream(ref) or b""
    ops = fg.order.parse_ops(data)
    runs = fg.read_runs(page, ops)
    if len(runs) < 2:
        return 0
    lines: list[list] = []
    for r in runs:
        if not lines or abs(r.y - lines[-1][0].y) > 0.35 * max(r.size, lines[-1][0].size, 1.0) or r.x < lines[-1][-1].x - 1.5:
            lines.append([r])
        else:
            lines[-1].append(r)

    def _is_shift_safe(r) -> bool:
        if r.pos < 1:
            return False
        if r.pos >= 3 and not r.math and r.safe and [o.name for o in ops[r.pos - 3:r.pos + 2]] == list(_SAFE_DRAW_OPS):
            return (
                abs(ops[r.pos - 1].operands[0][1] - r.x) <= 0.05
                and abs(ops[r.pos - 1].operands[1][1] + r.y - page.rect.height) <= 0.05
            )
        prev_op = ops[r.pos - 1]
        if prev_op.name == "Tm" and len(prev_op.operands) == 6:
            return (
                abs(prev_op.operands[4][1] - r.x) <= 0.05
                and abs(prev_op.operands[5][1] + r.y - page.rect.height) <= 0.05
            )
        return False

    def _shift_x_edit(r, dx: float):
        op = ops[r.pos - 1]
        if op.name == "TD":
            nx = op.operands[0][1] + dx
            ny = op.operands[1][1]
            return (op.start, op.end, f" {nx:.5f} {ny:.5f} TD ".encode("ascii"))
        vals = [o[1] for o in op.operands]
        vals[4] += dx
        enc = " ".join(f"{v:.6f}".rstrip("0").rstrip(".") or "0" for v in vals)
        return (op.start, op.end, f" {enc} Tm ".encode("ascii"))

    edits: list[tuple[int, int, bytes]] = []
    for ln in lines:
        vis = [r for r in ln if r.text.strip()]
        if len(vis) < 2 or not _is_bold_font_name(vis[0].name):
            continue
        k = 0
        while k < len(vis) and _is_bold_font_name(vis[k].name):
            k += 1
        if not (1 <= k <= 10 and k < len(vis)):
            continue
        head_txt = "".join(r.text for r in vis[:k]).strip()
        if not head_txt or head_txt.endswith((":", "：", ".", "。")):
            continue
        bold_x1 = vis[k - 1].right
        tail_x0 = vis[k].x
        tgt_em = max(vis[k - 1].size, vis[k].size, 1.0)
        if tail_x0 - bold_x1 >= 0.35 * tgt_em:
            continue
        match = next(
            (sh for sh in src_heads if abs(vis[0].x - sh[0]) <= 10.0 and abs(vis[0].y - (sh[1] + sh[3])) <= 18.0),
            None,
        )
        if match is None:
            continue
        # Collect only the contiguous same-column tail after bold_x1 (stop at a wide column gutter).
        tail_runs = []
        prev_r = bold_x1
        for r in ln:
            if r.x < bold_x1 - 0.1:
                continue
            if tail_runs and r.x - prev_r > 2.5 * tgt_em:
                break
            if r.text.strip():
                tail_runs.append(r)
            prev_r = max(prev_r, r.right)
        if not tail_runs or not all(_is_shift_safe(r) for r in tail_runs):
            continue
        line_right = max(r.right for r in tail_runs)
        max_right = min(page.rect.width - 12.0, max(match[2], line_right) + 0.5)
        shift = min(max(0.60 * tgt_em, 0.70 * match[4]), max_right - line_right)
        if shift < 3.0:
            continue
        for r in tail_runs:
            edits.append(_shift_x_edit(r, shift))

    if edits:
        chunks = []
        prev = 0
        for start, end, repl in sorted(edits, key=lambda e: e[0]):
            if start < prev:
                continue
            chunks.append(data[prev:start])
            chunks.append(repl)
            prev = end
        chunks.append(data[prev:])
        doc.update_stream(ref, b"".join(chunks))
    return len(edits)


def fix_file(path, source_path, *, indices=None) -> int:
    """Close split-line holes, unwrap same-line overlaps, fix underlines, banners, brackets, and column positions."""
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
                    changed = 0
                    import legal_layout
                    try:
                        forms = legal_layout.repair_note_forms(src[number], page)
                    except (RuntimeError, ValueError, TypeError, KeyError, IndexError):
                        forms = 0
                    if forms:
                        changed += forms
                        page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        try:
                            updated, edits = legal_layout.repair_stream(data, src[number], page)
                        except (ValueError, RuntimeError, IndexError, TypeError, KeyError):
                            continue
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_same_line_wraps(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_underlines(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _drop_stale_link_underlines(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_banner_lines(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_bracket_callouts(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    # A verified index intentionally separates captions from their targets.
                    shifts = ([] if legal_layout.has_pinned_index(src[number], page) else
                              _shifts(src[number], page) + _first_line_shifts(src[number], page))
                    if shifts:
                        for ref in page.get_contents():
                            data = doc.xref_stream(ref) or b""
                            updated, edits = _rewrite(data, page.rect.height, shifts)
                            if edits:
                                doc.update_stream(ref, updated)
                                changed += edits
                    # Run gutter restoration as an independent pass on the updated
                    # page so a split-line _shifts delta can never cancel it out.
                    page = doc[number]
                    gshifts = _gutter_shifts(src[number], page)
                    if gshifts:
                        for ref in page.get_contents():
                            data = doc.xref_stream(ref) or b""
                            updated, edits = _rewrite(data, page.rect.height, gshifts)
                            if edits:
                                doc.update_stream(ref, updated)
                                changed += edits
                    page = doc[number]
                    dshifts = _double_indent_shifts(src[number], page)
                    if dshifts:
                        for ref in page.get_contents():
                            data = doc.xref_stream(ref) or b""
                            updated, edits = _rewrite(data, page.rect.height, dshifts)
                            if edits:
                                doc.update_stream(ref, updated)
                                changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_inline_math_overlaps(data, page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_same_line_collisions(data, page, src[number])
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    moved_commas = []
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_citation_commas(data, page, src[number], moved_commas)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    if moved_commas:
                        import table_cells
                        changed += table_cells.sync_moved_links(doc[number], moved_commas)
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _restore_title_rows(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_inline_script_baselines(data, page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _align_wrapped_uri_heads(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _nudge_rule_crossing_rows(data, page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _align_table_row_baselines(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_vertical_cjk_overlaps(data, page, src[number])
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_shrunk_table_lines(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    import table_cells
                    moved_tbl_glyphs = []
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        try:
                            updated, edits, _ = table_cells.fix_page(data, src[number], page, moved_out=moved_tbl_glyphs)
                        except (ValueError, RuntimeError, IndexError, TypeError, KeyError):
                            continue
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        try:
                            updated, edits = table_cells.center_ruled_labels(data, src[number], page)
                        except (ValueError, RuntimeError, IndexError, TypeError, KeyError):
                            continue
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    import table_metrics
                    for ref in doc[number].get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = table_metrics.fix_page(data, src[number], doc[number])
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    if moved_tbl_glyphs:
                        changed += table_cells.sync_moved_links(doc[number], moved_tbl_glyphs)
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _fix_detached_hats(data, src[number], page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    page = doc[number]
                    for ref in page.get_contents():
                        data = doc.xref_stream(ref) or b""
                        updated, edits = _strip_zwsp(data, page)
                        if edits:
                            doc.update_stream(ref, updated)
                            changed += edits
                    import word_boundaries, text_order
                    try:
                        changed += _rejoin_decimal_points(src[number], doc[number])
                    except (RuntimeError, ValueError, KeyError, TypeError, IndexError, text_order.Unsupported):
                        logger.debug('decimal point rejoin skipped', exc_info=True)
                    try:
                        changed += _rejoin_wrapped_tokens(src[number], doc[number])
                    except (RuntimeError, ValueError, KeyError, TypeError, IndexError, text_order.Unsupported):
                        logger.debug('wrapped token rejoin skipped', exc_info=True)
                    try:
                        changed += _restore_runin_heading_gaps(src[number], doc[number])
                    except (RuntimeError, ValueError, KeyError, TypeError, IndexError, text_order.Unsupported):
                        logger.debug('run-in heading gap restore skipped', exc_info=True)
                    try:
                        changed += word_boundaries.restore_gaps(src[number],doc[number])
                    except (RuntimeError,ValueError,KeyError,TypeError,IndexError,text_order.Unsupported):
                        logger.debug('word gap recovery skipped',exc_info=True)
                    if changed:
                        moved += changed
                        logger.debug("page %d: reflowed %d glyph edits", number + 1, changed)
                except Exception:
                    logger.warning("page %d: reflow skipped", number + 1, exc_info=True)
            if moved:
                handle, tmp = tempfile.mkstemp(suffix=".pdf", prefix="reflow-", dir=str(Path(path).parent))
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
        logger.debug("reflow failed", exc_info=True)
        return 0
    finally:
        src.close()
    return moved
