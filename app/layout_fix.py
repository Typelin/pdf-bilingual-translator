"""Layout correction for two-column definition lists.

The layout model often labels a glossary page ("term" on the left, a prose
definition on the right) as one large table. The engine then translates and
typesets every line of a table on its own: definitions break line by line,
each line is shrunk separately, and a short term such as "key" is squeezed
into its narrow original width, so its Chinese ends up tiny and stacked.

For a table region whose text is exactly that shape, replace the table box
with ordinary text boxes, one per block, so definitions are translated and
reflowed as paragraphs. The engine still fits each short term into its narrow
original width; pdf_style.squeezed_terms sets those terms back at full size
afterwards. Real tables (numbers, short cells, three or more columns) do not
match and are left alone.
"""

from __future__ import annotations

import json
import os
import re

import fixes

TEXT_SCORE = 0.99


def _inside(block, box, margin=2.0):
    x0, y0, x1, y1 = block[:4]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return box[0] - margin <= cx <= box[2] + margin and box[1] - margin <= cy <= box[3] + margin


def _words(text):
    return len(text.split())


def _lines(text):
    return max(1, len([s for s in text.splitlines() if s.strip()]))


def definition_blocks(blocks, box):
    """Return [(x0, y0, x1, y1), ...] text boxes when the table region `box`
    holds a term/definition list, otherwise None.

    blocks: pymupdf get_text("blocks") tuples (x0, y0, x1, y1, text, no, type).
    """
    inside = [b for b in blocks if (len(b) < 7 or b[6] == 0) and b[4].strip() and _inside(b, box)]
    if len(inside) < 4:
        return None
    left_x = min(b[0] for b in inside)
    left = [b for b in inside if b[0] - left_x < 6]
    right = [b for b in inside if b[0] - left_x >= 6]
    if len(left) < 2 or len(right) < 2:
        return None
    split = min(b[0] for b in right)
    # Two columns only: no term runs into the definition column.
    if max(b[2] for b in left) > split + 2:
        return None
    # Terms are short labels.
    if any(_words(b[4]) > 6 or _lines(b[4]) > 3 for b in left):
        return None
    # Definitions are prose: several words per line, mostly letters.
    words = sum(_words(b[4]) for b in right)
    lines = sum(_lines(b[4]) for b in right)
    if words / lines < 5:
        return None
    text = "".join(b[4] for b in right)
    letters = sum(c.isalpha() for c in text)
    digits = sum(c.isdigit() for c in text)
    if letters < 4 * max(1, digits):
        return None
    # Each term sits beside a definition (same row).
    def has_definition(t):
        return any(r[1] - 4 <= t[1] <= r[3] for r in right)
    if sum(has_definition(t) for t in left) < 0.8 * len(left):
        return None
    out = [tuple(b[:4]) for b in left] + [tuple(b[:4]) for b in right]
    return out


# ------------------------------------------------------------ row lists --
# Tables of contents, acronym lists and symbol lists are laid out as rows:
# a label and a description (or a right-aligned page number) on one line.
# The layout model usually returns one "plain text" box for the whole list,
# and the engine then joins every row, and both columns, into one paragraph.
# Such a box is split into one box per cell so each cell is translated and
# set in its own place.

CELL_GAP = 9.0      # a horizontal gap this wide separates two cells of a row
ALIGN = 3.0         # cells of one column start (or end) within this distance
TEXT_LABELS = ("plain text", "table", "title")
PAGE_NUMBER = re.compile(r"^(?:\d{1,4}|[ivxlcdm]{1,6})$", re.I)


LEADER = re.compile(r"(?:\.\s*){4,}$")      # dot leaders before a page number
KEEP = re.compile(r"[a-z]{3}")                # labels without a word stay as printed
# Numeric missing-value / overflow literals inside table cells (never match prose substrings).
TABLE_FLOAT_SENTINEL = re.compile(r"^[+-]?(?:nan|inf)$", re.I)
# Single-token CamelCase or snake_case method/model identifiers inside table cells
# (e.g. DiagNewton, NePO-Multi, ExactGalBPX, CrossAttentionFusion).
TABLE_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(?:[a-z][A-Z]|_)[A-Za-z0-9_-]*$")
CITATION_LABEL = re.compile(r"^\[[^\]]{1,24}\]$")
FUNC_SIG = re.compile(r"^[^\s(]+\([^)]*\)[\u0300-\u036f]*$")  # algorithm/function signature like ML-KEM.Decaps(dk, c)
_INVIS = re.compile(r"[\u200b-\u200d\u2060\ufeff]")


def _has_translatable_word(text):
    if KEEP.search(text):
        return True
    # Translate all-caps English headings (e.g. "1. PRODUCT INTRODUCTION", "SPECIFICATIONS"),
    # while preserving short acronyms / part codes (AES, XOF, FIPS 203, SHAKE128, ML-KEM).
    words = [w for w in re.findall(r"[A-Za-z0-9-]+", text) if w.isalpha() and w.isupper()]
    return len([w for w in words if len(w) >= 3]) >= 2 or any(len(w) >= 7 for w in words)


def _is_keep(col, text):
    if _is_leader(col[0]) or PAGE_NUMBER.match(text) or not _has_translatable_word(text):
        return True
    t = text.strip()
    return bool(FUNC_SIG.match(t) and re.search(r"[A-Za-z]", t))


def page_lines(page):
    """Horizontal text lines of a pymupdf page as (x0, y0, x1, y1, text).

    Dot leaders at the end of a line become a line of their own, so a title
    and its leaders can be given separate boxes.
    """
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            if abs(line["dir"][1]) > 0.01 or line["dir"][0] <= 0:
                continue
            chars = [c for span in line["spans"] for c in span["chars"]]
            text = "".join(c["c"] for c in chars)
            m = re.search(r"(?:\.\s*){4,}", text)
            if m and (m.start() > 0 or m.end() < len(text)):
                pieces = [chars[:m.start()], chars[m.start():m.end()], chars[m.end():]]
            else:
                pieces = [chars]
            for part in pieces:
                t = _INVIS.sub("", "".join(c["c"] for c in part)).strip()
                if t:
                    boxes = [c["bbox"] for c in part if _INVIS.sub("", c["c"]).strip()]
                    if boxes:
                        out.append((min(b[0] for b in boxes), line["bbox"][1], max(b[2] for b in boxes), line["bbox"][3], t))
    return out


def _is_leader(cell):
    return bool(LEADER.match(cell[4]))


def _rows(lines):
    """Group lines into rows by vertical centre; split each row into cells."""
    rows = []
    for ln in sorted(lines, key=lambda l: (l[1] + l[3]) / 2):
        cy, h = (ln[1] + ln[3]) / 2, ln[3] - ln[1]
        if rows and abs(cy - rows[-1]["cy"]) < 0.35 * max(h, rows[-1]["h"]):
            rows[-1]["lines"].append(ln)
        else:
            rows.append({"cy": cy, "h": h, "lines": [ln]})
    for row in rows:
        row["lines"].sort(key=lambda l: l[0])
        cells = []
        for ln in row["lines"]:
            if cells and ln[0] - cells[-1][2] < CELL_GAP and not _is_leader(ln) and not _is_leader(cells[-1]):
                c = cells[-1]
                cells[-1] = (c[0], min(c[1], ln[1]), max(c[2], ln[2]), max(c[3], ln[3]), c[4] + " " + ln[4])
            else:
                cells.append(ln)
        row["cells"] = cells
        row["y0"] = min(c[1] for c in cells)
    return rows


def _mode(values, tol=ALIGN):
    """Most common value within tol, and how many values agree with it."""
    best, count = None, 0
    for v in values:
        n = sum(abs(w - v) <= tol for w in values)
        if n > count:
            best, count = v, n
    return best, count


def _union(cells):
    return (min(c[0] for c in cells), min(c[1] for c in cells),
            max(c[2] for c in cells), max(c[3] for c in cells))


def _detect(rows):
    """("toc", right edge of the page numbers) or ("pairs", x of descriptions)."""
    multi = [r for r in rows if len([c for c in r["cells"] if not _is_leader(c)]) >= 2]
    numbered = [r for r in multi if PAGE_NUMBER.match(r["cells"][-1][4])]
    right, n_right = _mode([r["cells"][-1][2] for r in numbered])
    titles = " ".join(c[4] for r in numbered for c in r["cells"][:-1])
    tabular = any(PAGE_NUMBER.match(c[4]) for r in multi for c in r["cells"][1:-1])
    if (n_right >= 2 and n_right >= 0.6 * len(multi) and not tabular
            and sum(ch.isalpha() for ch in titles) >= 2 * max(1, sum(ch.isdigit() for ch in titles))):
        return ("toc", right)
    if multi:
        # Real 3+ column tables (e.g. BOOT1 | BOOT0 | Start mode | Remark) must not
        # be flattened into 2-column pairs, or columns 2..N merge across borders.
        if sum(len(r["cells"]) >= 3 for r in multi) >= max(2, 0.35 * len(multi)):
            return None
        col, n_col = _mode([r["cells"][1][0] for r in multi])
        if n_col >= 3:
            return ("pairs", col)
    return None


def row_list_cells(lines, box, prose_words=2.0, known=None):
    """Cells of the row list inside `box` as [((x0, y0, x1, y1), keep)], or None.

    keep marks cells printed as they are (section and page numbers, leaders,
    acronyms, symbols). `known` reuses a layout found elsewhere on the page,
    so even a single row (a chapter line of a contents page) is split.
    """
    rows = _rows([l for l in lines if _inside(l, box)])
    if not rows:
        return None
    kind = known or _detect(rows)
    if not kind:
        return None
    mode, x = kind
    entries, listed = [], 0
    pending = []
    sec_head = re.compile(r"^\s*(?:\d+(?:\.\d+)*|[A-Z]\.\d+)\s")
    for idx, row in enumerate(rows):
        cells = row["cells"]
        if mode == "toc":
            last = cells[-1]
            if len(cells) >= 2 and PAGE_NUMBER.match(last[4]) and abs(last[2] - x) <= ALIGN:
                cols = [[c] for c in cells]
                top = row["y0"]
                if pending:
                    # If the wrapped prefix line extends horizontally past the next row's
                    # title (where the dot leader sits), keep it as its own non-overlapping
                    # entry above this row; otherwise merge it into this entry's title column.
                    lead_x0 = next((c[0] for c in cells[1:] if _is_leader(c)), None)
                    pref_cells = [c for p_row in pending for c in p_row["cells"]]
                    if lead_x0 is not None and max(c[2] for c in pref_cells) > lead_x0 - 2.0:
                        entries.append({"top": pending[0]["y0"], "cols": [pref_cells]})
                    else:
                        cols[0] = pref_cells + cols[0]
                        top = min(top, pending[0]["y0"])
                    pending = []
                entries.append({"top": top, "cols": cols})
                listed += 1
            elif all(c[2] < x - 20 for c in cells):
                row_text = " ".join(c[4] for c in cells)
                nxt = rows[idx + 1] if idx + 1 < len(rows) else None
                nxt_has_num = bool(nxt and len(nxt["cells"]) >= 2
                                   and PAGE_NUMBER.match(nxt["cells"][-1][4])
                                   and abs(nxt["cells"][-1][2] - x) <= ALIGN)
                # A row without a page number followed by a numbered row (or starting a
                # new numbered section like "10 Mechanical...") belongs to the NEXT entry.
                if not entries or (nxt_has_num and (sec_head.match(row_text) or nxt["cells"][0][0] > cells[0][0] + 2)):
                    pending.append(row)
                    listed += 1
                else:
                    # Continuation line of the previous entry: attach to its title column,
                    # never into a dot-leader column.
                    prev_cols = entries[-1]["cols"]
                    tcol = next((ci for ci in range(len(prev_cols) - 2, -1, -1) if not _is_leader(prev_cols[ci][0])), 0)
                    prev_cols[tcol] += cells
                    listed += 1
            continue
        left = [c for c in cells if c[2] <= x - 2]
        rest = [c for c in cells if c[0] >= x - ALIGN]
        if len(left) + len(rest) != len(cells):
            if entries:
                entries[-1]["end"] = True   # a line crosses the column: prose
            continue
        if left and rest and abs(rest[0][0] - x) <= ALIGN:
            merged = False
            if entries and not entries[-1].get("end"):
                prev_l, prev_r = entries[-1]["cols"][0], entries[-1]["cols"][1]
                prev_l_bot = max(c[3] for c in prev_l)
                prev_r_bot = max(c[3] for c in prev_r)
                cur_l_top = min(c[1] for c in left)
                cur_r_top = min(c[1] for c in rest)
                prev_l_txt = " ".join(c[4] for c in prev_l).strip()
                cur_l_txt = " ".join(c[4] for c in left).strip()
                if (cur_l_top - prev_l_bot <= 1.5 and cur_r_top - prev_r_bot <= 1.5
                        and not prev_l_txt.endswith((".", ":", ";"))
                        and (prev_l_txt.endswith("-") or (cur_l_txt and (cur_l_txt[0].islower() or cur_l_txt[0] == "(")))):
                    entries[-1]["cols"][0] += left
                    entries[-1]["cols"][1] += rest
                    listed += 1
                    merged = True
            if not merged:
                entries.append({"top": row["y0"], "cols": [left, rest]})
                listed += 1
        elif entries and not entries[-1].get("end"):
            entries[-1]["cols"][0] += left
            entries[-1]["cols"][1] += rest
            listed += 1
    if not entries or listed < 0.7 * len(rows):
        return None
    if not known and len(entries) < (2 if mode == "toc" else 3):
        return None
    if mode == "pairs" and not known:
        labels = [" ".join(c[4] for c in e["cols"][0]) for e in entries]
        texts = " ".join(c[4] for e in entries for c in e["cols"][1])
        if sum(bool(CITATION_LABEL.match(t.strip())) for t in labels) >= 0.5 * len(labels):
            return None
        if any(_words(t) > 6 for t in labels):
            return None
        letters = sum(ch.isalpha() for ch in texts)
        if _words(texts) / len(entries) < prose_words or letters < 3 * max(1, sum(ch.isdigit() for ch in texts)):
            return None
    tops = [e["top"] for e in entries]
    bots = [max(c[3] for col in e["cols"] if col for c in col) for e in entries]
    for i in range(len(entries) - 1):
        if bots[i] > tops[i + 1]:
            mid = (bots[i] + tops[i + 1]) / 2.0
            bots[i] = mid - 0.1
            tops[i + 1] = mid + 0.1
        else:
            bots[i] = min(bots[i] + 1.0, tops[i + 1] - 0.3)
    out = []
    for i, e in enumerate(entries):
        cols = [c for c in e["cols"] if c]
        for k, col in enumerate(cols):
            x0, cy0, x1, cy1 = _union(col)
            text = " ".join(c[4] for c in col)
            keep = _is_keep(col, text)
            y0, y1 = tops[i], bots[i]
            # Keep a clean horizontal buffer between a title and a touching dot leader
            # so BabelDOC's isolate_formula box never captures the last letter of the title.
            if k > 0 and _is_leader(col[0]):
                prev_x1 = _union(cols[k - 1])[2]
                if x0 < prev_x1 + 2.5 and x1 - (prev_x1 + 2.5) > 2.0:
                    x0 = prev_x1 + 2.5
                y0, y1 = max(y0, cy0), min(y1, cy1)
            if k + 1 < len(cols):
                next_x0 = _union(cols[k + 1])[0]
                if _is_leader(cols[k + 1][0]) and next_x0 - x1 < 4.0:
                    x1 = min(x1, next_x0 - 0.5)
                else:
                    x1 = max(x1, next_x0 - 4)   # room up to the next column
            elif mode == "pairs":
                x1 = max(x1, box[2])
            out.append(((x0, y0, x1, y1), keep))
    return out


# ------------------------------------------------------- algorithm boxes --
# Pseudocode ("Algorithm 9 NTT(f)" between horizontal rules, numbered steps
# "1:", "2:", ...) is usually boxed by the layout model as plain text or a
# table. The engine then joins the steps into one paragraph, translates it and
# reflows it, which destroys line numbers and indentation. A ruled algorithm
# block is printed as it is; only its one-line description is translated.

ALG_TITLE = re.compile(r"^Algorithm\s+\d+\b")
ALG_STEP = re.compile(r"^\d{1,3}:(?:\s|$)")
ALG_IO = re.compile(r"^(?:\w+\s+){0,2}(?:inputs?|outputs?|require|ensure|parameters?)\s*:", re.I)
RULE_MIN_WIDTH = 100.0


def page_rules(page):
    """Horizontal rules of a pymupdf page as (x0, y, x1), sorted by y."""
    out = []
    for d in page.get_drawings():
        for item in d["items"]:
            if item[0] == "l":
                a, b = item[1], item[2]
                if abs(a.y - b.y) < 0.6 and abs(a.x - b.x) > RULE_MIN_WIDTH:
                    out.append((min(a.x, b.x), (a.y + b.y) / 2, max(a.x, b.x)))
            elif item[0] == "re":
                r = item[1]
                if r.height < 2.5 and r.width > RULE_MIN_WIDTH:
                    out.append((r.x0, (r.y0 + r.y1) / 2, r.x1))
    return sorted(out, key=lambda r: r[1])


def page_vrules(page):
    """Vertical rules of a pymupdf page as (x, y0, y1), sorted by x."""
    out = []
    for d in page.get_drawings():
        for item in d["items"]:
            if item[0] == "l":
                a, b = item[1], item[2]
                if abs(a.x - b.x) < 0.6 and abs(a.y - b.y) > 8.0:
                    out.append(((a.x + b.x) / 2, min(a.y, b.y), max(a.y, b.y)))
            elif item[0] == "re":
                r = item[1]
                if r.width < 2.5 and r.height > 8.0:
                    out.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
    return sorted(out, key=lambda r: r[0])


def algorithm_regions(lines, rules):
    """Ruled pseudocode blocks as [{"box": region, "boxes": [(box, keep)]}].

    A block is a title line "Algorithm N ..." with a rule just above it, a rule
    closing the title row and a third rule of the same width below the body,
    and at least two numbered steps between the last two rules.
    """
    regions = []
    for t in (l for l in lines if ALG_TITLE.match(l[4])):
        if any(_inside(t, r["box"]) for r in regions):
            continue
        cy = (t[1] + t[3]) / 2
        above = [r for r in rules if t[1] - 8 <= r[1] <= cy and r[0] <= t[0] + 4 and r[2] >= t[2] - 1]
        if not above:
            continue
        top = max(above, key=lambda r: r[1])
        same = [r for r in rules if r[1] > cy and abs(r[0] - top[0]) <= 3 and abs(r[2] - top[2]) <= 3]
        if len(same) < 2 or same[0][1] > t[3] + 10:
            continue
        mid, bot = same[0], same[1]
        x0, x1 = top[0], top[2]
        body = [l for l in lines if mid[1] < (l[1] + l[3]) / 2 < bot[1] and l[0] >= x0 - 4 and l[2] <= x1 + 4]
        if sum(bool(ALG_STEP.match(l[4])) for l in body) < 2:
            continue
        code_top = min(l[1] for l in body if ALG_STEP.match(l[4]) or ALG_IO.match(l[4]))
        desc = " ".join(l[4] for l in body if l[3] <= code_top + 1)
        boxes = [((x0, top[1] + 0.5, x1, mid[1] - 0.5), True)]
        if len(re.findall(r"[A-Za-z]{3,}", desc)) >= 3:
            boxes.append(((x0, mid[1] + 0.5, x1, code_top - 0.5), False))
            boxes.append(((x0, code_top - 0.4, x1, bot[1] - 0.5), True))
        else:
            boxes.append(((x0, mid[1] + 0.5, x1, bot[1] - 0.5), True))
        regions.append({"box": (x0, top[1], x1, bot[1]), "boxes": boxes})
    return regions


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _covered(inner, outer):
    w = min(inner[2], outer[2]) - max(inner[0], outer[0])
    h = min(inner[3], outer[3]) - max(inner[1], outer[1])
    return w > 0 and h > 0 and w * h >= 0.6 * _area(inner)


def page_glyphs(page):
    """(x, top, bottom, size) of every visible glyph, with the box the engine gives it:
    from the baseline up by the font size."""
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3 or tuple(span["dir"]) != (1.0, 0.0):
            continue
        size = span["size"]
        for ch in span["chars"]:
            if ch[0] > 32:
                x, y = ch[2]
                out.append((x, y - size, y, size))
    return out


def cover_glyphs(boxes, glyphs, rect, as_box):
    """Grow text boxes to hold glyphs that stick out a little at the top or bottom.

    The engine puts a glyph into a layout box only when its box lies inside;
    an accent raised over the first line of a paragraph sticks out above the
    detected box, becomes a line of its own and is drawn at the start of the
    translated paragraph.
    """
    rects = [list(rect(b)) for b in boxes]
    grown = {}
    for x, top, bottom, size in glyphs:
        for i, b in enumerate(boxes):
            if b[2] not in TEXT_LABELS:
                continue
            r = rects[i]
            if not r[0] <= x <= r[2]:
                continue
            mid = (top + bottom) / 2
            if not r[1] <= mid <= r[3] or (top >= r[1] - 0.01 and bottom <= r[3] + 0.01):
                continue
            new = [r[0], min(r[1], top - 0.5), r[2], max(r[3], bottom + 0.5)]
            if new[1] < r[1] - 0.6 * size or new[3] > r[3] + 0.6 * size:
                continue
            if any(j != i and boxes[j][2] != "abandon" and _overlaps(new, rects[j]) and not _overlaps(r, rects[j])
                   for j in range(len(boxes))):
                continue
            rects[i] = new
            grown[i] = True
            break
    return [((tuple((b[0][k][0], float(rects[i][k])) for k in range(4))), b[1], b[2]) if i in grown else b
            for i, b in enumerate(boxes)]


def _overlaps(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


MERGE_LABELS = ("plain text", "paragraph", "text", "figure_caption", "table_caption", "title")


def _merge_line_fragments(boxes, rect):
    """Replace overlapping same-label boxes on the same region by their union.

    The layout model sometimes returns two nearly coincident boxes for a single
    line or caption (for example a bold run with a footnote, or duplicate
    caption predictions). Characters then switch layout box mid-word, and each
    side becomes its own paragraph and translation job. Overlapping boxes of the
    same label and similar line height are one region.
    """
    items = [[rect(b), b[1], b[2]] for b in boxes]
    merged = True
    while merged:
        merged = False
        for i in range(len(items)):
            a, sa, na = items[i]
            if na not in MERGE_LABELS:
                continue
            for j in range(i + 1, len(items)):
                b, sb, nb = items[j]
                if nb != na:
                    continue
                # Both extents must overlap: two negative extents (boxes in
                # different columns and rows) would multiply to a positive
                # "overlap" and chain boxes into one region across the page.
                ox = min(a[2], b[2]) - max(a[0], b[0])
                oy = min(a[3], b[3]) - max(a[1], b[1])
                inter = ox * oy if ox > 0 and oy > 0 else 0.0
                ha, hb = a[3] - a[1], b[3] - b[1]
                aa, ab = (a[2] - a[0]) * ha, (b[2] - b[0]) * hb
                if inter <= 0 or aa <= 0 or ab <= 0 or inter < 0.6 * min(aa, ab):
                    continue
                if min(ha, hb) < 0.6 * max(ha, hb):
                    continue
                union = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                items[i] = [union, max(sa, sb), na]
                del items[j]
                merged = True
                break
            if merged:
                break
    return [(tuple((64, float(v)) for v in r), s, n) for r, s, n in items]


CAPTION_PREFIX = re.compile(r"^(?:Fig\.?|Figure|Table|TABLE|FIG\.?)\s+[\dIVXLC]+[A-Za-z]?\.?:?$")


def _drop_subsumed(boxes, lines, rect):
    """Drop lower-confidence boxes already covered by higher-confidence ones.

    The layout model occasionally emits a low-score box over a region already
    segmented into higher-score boxes (for example a low-score table covering
    both a table and its footnote, a two-column box over two single-column
    boxes, or a low-score table duplicating a figure). Leaving both makes the
    engine translate and draw the same text twice.
    """
    if len(boxes) < 2:
        return boxes
    order = sorted(range(len(boxes)), key=lambda i: -boxes[i][1])
    rects = [list(rect(b)) for b in boxes]
    updated = list(boxes)
    drop = set()
    for pos, idx in enumerate(order):
        item = updated[idx]
        name = item[2]
        if name == "abandon":
            continue
        r = rects[idx]
        a = _area(r)
        if a <= 0:
            continue
        higher = [j for j in order[:pos] if j not in drop and updated[j][2] != "abandon"]
        # Near-identical box of any non-abandon label covered by one higher-score box.
        subsumed = False
        for j in higher:
            rj = rects[j]
            ox = min(r[2], rj[2]) - max(r[0], rj[0])
            oy = min(r[3], rj[3]) - max(r[1], rj[1])
            ov = ox * oy if ox > 0 and oy > 0 else 0.0
            aj = _area(rj)
            if aj > 0 and ov >= 0.85 * a and ov >= 0.75 * aj:
                subsumed = True
                break
            # Absorb a low-confidence duplicate prose box that sits mostly inside
            # one higher-confidence prose box, carrying any tiny edge overhang
            # (e.g. clipped trailing word glyph) into the surviving holder.
            if (name in ("plain text", "paragraph", "text")
                    and updated[j][2] in ("plain text", "paragraph", "text")
                    and item[1] < 0.45 and updated[j][1] >= item[1] + 0.15
                    and ov >= 0.85 * a):
                dx_l, dx_r = rj[0] - r[0], r[2] - rj[2]
                dy_t, dy_b = rj[1] - r[1], r[3] - rj[3]
                if max(dx_l, dx_r) <= 12.0 and max(dy_t, dy_b) <= 4.0:
                    merged = [min(r[0], rj[0]), min(r[1], rj[1]), max(r[2], rj[2]), max(r[3], rj[3])]
                    blocked = any(
                        k not in (idx, j) and k not in drop and updated[k][2] != "abandon"
                        and _overlaps(merged, rects[k]) and not _overlaps(rj, rects[k])
                        for k in range(len(updated))
                    )
                    if not blocked:
                        rects[j] = merged
                        updated[j] = (tuple((64, float(v)) for v in merged), updated[j][1], updated[j][2])
                        subsumed = True
                        break
        if subsumed:
            drop.add(idx)
            continue
        # Multi-box coverage: drop a low-score container (plain text, table,
        # title) when two or more higher-score boxes already cover >=85% of
        # its text lines (e.g. table+footnote or two columns inside one box).
        if lines and name in ("plain text", "paragraph", "text", "table", "title", "figure_caption", "table_caption"):
            inside = [l for l in lines if _inside(l, r)]
            if not inside:
                continue
            holders = [rects[j] for j in higher if _overlaps(r, rects[j])]
            if not holders:
                continue
            covered = sum(1 for l in inside if any(_inside(l, h) for h in holders))
            if covered == len(inside) or (len(holders) >= 2 and covered >= 0.85 * len(inside)):
                # Only drop when at least one holder sits mostly inside `r`
                # (avoid dropping a short box that merely grazes a big neighbour).
                if any(_covered(h, r) for h in holders):
                    drop.add(idx)
    return [b for i, b in enumerate(updated) if i not in drop]


def _expand_cut_captions(boxes, lines, rect, as_box):
    """Expand caption/title boxes horizontally when they clip part of a line.

    A caption box predicted slightly narrower than the printed line leaves the
    leading label (such as "Fig. 6.") or trailing word outside the box, so the
    engine splits the caption mid-word into drifting fragments.
    """
    if not lines:
        return boxes
    rects = [list(rect(b)) for b in boxes]
    others = [(i, rects[i]) for i, b in enumerate(boxes) if b[2] != "abandon"]
    out = []
    for i, item in enumerate(boxes):
        name = item[2]
        if name not in ("figure_caption", "table_caption", "title"):
            out.append(item)
            continue
        r = list(rects[i])
        changed = False
        for _ in range(3):
            step = False
            for l in lines:
                lh = l[3] - l[1]
                ov_y = min(l[3], r[3]) - max(l[1], r[1])
                if lh <= 0 or ov_y < 0.5 * lh:
                    continue
                ov_x = min(l[2], r[2]) - max(l[0], r[0])
                gap = max(0.0, max(l[0] - r[2], r[0] - l[2]))
                # Include a line cut by the box edge, or a touching "Fig. N." prefix.
                touching_prefix = (l[2] <= r[0] + 1.0 and gap <= 12.0
                                   and bool(CAPTION_PREFIX.match(l[4].strip())))
                if not ((ov_x > 5.0 and (l[0] < r[0] - 4.0 or l[2] > r[2] + 4.0)) or touching_prefix):
                    continue
                new = [min(r[0], l[0] - 1.0), r[1], max(r[2], l[2] + 1.0), r[3]]
                # Never jump across a wide gap or into another layout box.
                if any(j != i and _overlaps(new, o) and not _overlaps(r, o) for j, o in others):
                    continue
                # Ensure the line itself has no wide internal gap (column gutter).
                if new != r:
                    r = new
                    rects[i] = r
                    changed = True
                    step = True
            if not step:
                break
        if changed:
            out.append((tuple((64, float(v)) for v in r), item[1], name))
        else:
            out.append(item)
    return out


ITEM_ROMAN = re.compile(r"^\s*(i{1,3}|iv|vi{0,3}|ix|x)[.)]\s+\S")
ITEM_PAREN_ARABIC = re.compile(r"^\s*\((\d{1,3})\)\s+\S")
ITEM_ARABIC = re.compile(r"^\s*(\d{1,3})[.)]\s+\S")
ITEM_BRACKET = re.compile(r"^\s*\[(\d{1,3})\]\s*\S")


def _item_marker(text):
    """Return (family, ordinal) for the first line of a numbered list item."""
    m = ITEM_ROMAN.match(text)
    if m:
        value = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6,
                 "vii": 7, "viii": 8, "ix": 9, "x": 10}[m.group(1)]
        return "roman", value
    m = ITEM_PAREN_ARABIC.match(text)
    if m:
        return "paren_arabic", int(m.group(1))
    m = ITEM_BRACKET.match(text)
    if m:
        return "bracket", int(m.group(1))
    m = ITEM_ARABIC.match(text)
    if m:
        return "arabic", int(m.group(1))
    return None


def _split_numbered_items(boxes, lines, rect, as_box):
    """Split one layout box that holds several numbered items into one box per item.

    The layout model regularly draws a whole list ("i. ... / ii. ... / iii. ...")
    as one plain-text box. The engine then joins the items into one paragraph
    and, seeing the first marker slightly indented, invents a first-line indent
    for the whole list. One translated item runs into the next and the marker
    spacing is lost. Lines are grouped under consecutive markers so wrapped
    items stay with their own marker. Only lower-roman and arabic lists that
    start at 1 and increase by one are touched; ordinary paragraphs and tables
    are left alone.
    """
    if not lines:
        return boxes
    out = []
    replaced_regions = []
    order = sorted(range(len(boxes)), key=lambda i: -_area(rect(boxes[i])))
    for i in order:
        item = boxes[i]
        name = item[2]
        box = rect(item)
        if name in ("plain text", "paragraph", "text") and any(_covered(box, d) for d in replaced_regions):
            continue   # a smaller duplicate box inside a list that is now split
        if name not in ("plain text", "paragraph", "text"):
            out.append(item)
            continue
        inside = sorted((l for l in lines if _inside(l, box)), key=lambda l: (l[1], l[0]))
        marks = [(i, _item_marker(l[4])) for i, l in enumerate(inside)]
        marks = [(i, kind) for i, kind in marks if kind]
        family = marks[0][1][0] if marks else None
        ordinals = [kind[1] for _, kind in marks]
        if (len(marks) < 2 or any(kind[0] != family for _, kind in marks)
                or (ordinals[0] != 1 and family != "bracket")
                or any(b != a + 1 for a, b in zip(ordinals, ordinals[1:]))):
            out.append(item)
            continue
        # Only accept markers that all share the same left margin (right-aligned
        # roman numerals differ by less than a character). Continuation lines
        # may be indented further, but cannot start left of the marker margin.
        mark_lines = [inside[i] for i, _ in marks]
        if any(l[0] > min(m[0] for m in mark_lines) + 8.0 for l in mark_lines):
            out.append(item)
            continue
        groups = [[] for _ in marks]
        prefix = []
        for idx, line in enumerate(inside):
            slot = sum(mi <= idx for mi, _ in marks) - 1
            if slot < 0:
                prefix.append(line)
            else:
                groups[slot].append(line)
        # The first group also owns raised accents drawn a little above it.
        if prefix and groups:
            bottom = max(l[3] for l in groups[0])
            if all(l[3] <= bottom for l in prefix):
                groups[0] = prefix + groups[0]
        # Wrapped lines may start left of an indented marker (outdented
        # continuation); the box must hold their first glyphs too.
        left = min(l[0] for l in inside)
        right = max(box[2], max(l[2] for l in inside))
        for group in groups:
            if not group:
                continue
            lo = min(l[1] for l in group) - 0.8
            hi = max(l[3] for l in group) + 0.8
            out.append(as_box((left, lo, right, hi), "plain text"))
        replaced_regions.append(box)
    return out


BULLET_TEXT = re.compile(r"^\s*(?:[\u2022\u2027\u25e6\u25aa\u25a0\u2023\u2043\u00b7]\s+\S|o\s+[A-Za-z])")


def bullet_marks(page):
    """Centres (cx, cy) of tiny square/round vector drawings used as bullets."""
    out = []
    for d in page.get_drawings():
        r = d["rect"]
        if 1.0 <= r.width <= 8.0 and 1.0 <= r.height <= 8.0 and abs(r.width - r.height) <= 2.0:
            out.append(((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0))
    return out


def _split_bullet_items(boxes, lines, bullets, rect, as_box):
    """Split a plain-text box holding several bullet items into one box per item.

    Bullets may be Unicode characters (including lowercase 'o' used as an open
    bullet in some fonts) or tiny aligned vector dots left of each item.
    Wrapped continuation lines stay with their bullet item.
    """
    if not lines:
        return boxes
    out = []
    for item in boxes:
        if item[2] not in ("plain text", "paragraph", "text"):
            out.append(item)
            continue
        box = rect(item)
        inside = _own_lines(item, boxes, lines, rect)
        rows = _rows(inside) if inside else []
        if len(rows) < 2 or any(len(r["cells"]) != 1 for r in rows):
            out.append(item)
            continue
        row_lines = [r["cells"][0] for r in rows]
        # Text bullet markers aligned along one left margin.
        text_hits = [i for i, l in enumerate(row_lines) if BULLET_TEXT.match(l[4])]
        vec_hits = []
        if bullets:
            for i, l in enumerate(row_lines):
                cy = (l[1] + l[3]) / 2.0
                if any(l[0] - 20.0 <= bx <= l[0] - 1.5 and abs(by - cy) <= 0.55 * (l[3] - l[1]) + 2.0
                       for bx, by in bullets):
                    vec_hits.append(i)
        marks = text_hits if len(text_hits) >= 2 else vec_hits
        if len(marks) < 2:
            out.append(item)
            continue
        # For text bullets, require all marked lines to share one left margin.
        if marks is text_hits:
            xs = [row_lines[i][0] for i in marks]
            if max(xs) - min(xs) > 8.0:
                out.append(item)
                continue
        else:
            # Vector dots must align horizontally along one bullet margin.
            bxs = []
            for i in marks:
                l = row_lines[i]
                cy = (l[1] + l[3]) / 2.0
                cand = [bx for bx, by in bullets
                        if l[0] - 20.0 <= bx <= l[0] - 1.5 and abs(by - cy) <= 0.55 * (l[3] - l[1]) + 2.0]
                if cand:
                    bxs.append(max(cand))
            if len(bxs) < 2 or max(bxs) - min(bxs) > 4.0:
                out.append(item)
                continue
            # Also skip if most unmarked rows are left-indented headings or prose.
            if marks[0] > 2:
                out.append(item)
                continue
        # Preserve any intro line(s) before the first bullet as a separate box.
        left = min(l[0] for l in row_lines)
        right = max(box[2], max(l[2] for l in row_lines))
        groups = []
        if marks[0] > 0:
            groups.append((left, row_lines[:marks[0]]))
        bounds = marks + [len(row_lines)]
        for a, b in zip(bounds, bounds[1:]):
            ls = row_lines[a:b]
            groups.append((min(l[0] for l in ls) - 0.3, ls))
        # Clamp adjacent bullet boxes at their vertical midpoint so tall font
        # descent/ascent padding never lets one bullet capture its neighbour.
        # Keep the outer edges within the original box (and below any sibling
        # inner intro box excluded by _own_lines) so a tall bullet glyph never
        # pulls in the preceding intro line or following paragraph.
        tops = [min(l[1] for l in ls) - 0.5 for _, ls in groups]
        bots = [max(l[3] for l in ls) + 0.5 for _, ls in groups]
        if tops:
            floor_y = box[1]
            area = (box[2] - box[0]) * (box[3] - box[1])
            for other in boxes:
                if other is item or other[2] not in PROSE_LABELS:
                    continue
                rr = rect(other)
                if ((rr[2] - rr[0]) * (rr[3] - rr[1]) < 0.9 * area
                        and _inside(rr, box, 2.0) and rr[3] <= row_lines[0][3]
                        and rr[3] > floor_y and rr[3] < row_lines[0][3] - 2.0):
                    floor_y = max(floor_y, rr[3] + 0.1)
            tops[0] = max(tops[0], floor_y)
        if bots:
            bots[-1] = min(bots[-1], box[3])
        for gi in range(len(groups) - 1):
            if bots[gi] > tops[gi + 1] - 0.2:
                mid = (bots[gi] + tops[gi + 1]) / 2.0
                bots[gi] = mid - 0.1
                tops[gi + 1] = mid + 0.1
        for (gx0, _ls), y0, y1 in zip(groups, tops, bots):
            out.append(as_box((gx0, y0, right, y1), "plain text"))
    return out


PROSE_LABELS = ("plain text",)
MONO_NAME = re.compile(
    r"mono|monl\b|nimbusmon|lmmon|courier|consol|menlo|cmtt|lmtt|txtt|pcrr|"
    r"inconsolat|jetbrains|sourcecode|firacode|code|typewriter|fixed", re.I)


MONO_MIN_DISTINCT = 8      # distinct printable ASCII characters needed to judge a font
MONO_MIN_LETTERS = 5       # of which letters (digit-only tabular fonts do not count)
MONO_MAX_EM = 0.75         # CJK fonts are fixed pitch too, but their glyphs are a full em


def measured_mono_fonts(page):
    """Names of fonts whose printed ASCII glyphs all have one advance.

    Many TeX and office fonts for program listings (TeX Gyre Cursor, Latin
    Modern Mono under a subset name, ...) carry neither a fixed-pitch flag nor
    a telling name. Their glyph boxes do tell: in a fixed-pitch font "i", "m"
    and "W" are equally wide. A font qualifies with enough distinct letters
    measured and at most 3 % of glyphs off the common advance.
    """
    widths = {}
    for span in page.get_texttrace():
        if span.get("type") == 3 or tuple(span["dir"]) != (1.0, 0.0):
            continue
        size = float(span["size"])
        if size <= 0:
            continue
        rec = widths.setdefault(span["font"], ([], set()))
        for ch in span["chars"]:
            code = ch[0]
            if 33 <= code <= 126:
                box = ch[3]
                rec[0].append((box[2] - box[0]) / size)
                rec[1].add(code)
    out = set()
    for font, (ws, codes) in widths.items():
        letters = sum(chr(c).isalpha() for c in codes)
        if len(codes) < MONO_MIN_DISTINCT or letters < MONO_MIN_LETTERS:
            continue
        ws.sort()
        med = ws[len(ws) // 2]
        if not 0.3 <= med <= MONO_MAX_EM:
            continue
        off = sum(abs(w - med) > 0.015 * med for w in ws)
        if off <= 0.03 * len(ws):
            out.add(font)
    return out


def is_mono_span(span, measured=()):
    return bool(span["flags"] & 8 or MONO_NAME.search(span["font"]) or span["font"] in measured)


def code_lines(page):
    """Rects of text lines set mostly in a fixed-pitch font (program code).

    A line that is entirely fixed-pitch qualifies from one character on, so
    listing line numbers ("1", "2", ...) and lone braces stay with their code.
    """
    measured = measured_mono_fonts(page)
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", ()):
            if abs(line["dir"][1]) > 0.01:
                continue
            mono = total = 0
            for span in line["spans"]:
                n = len(span["text"].strip())
                total += n
                if is_mono_span(span, measured):
                    mono += n
            if (total >= 2 and mono >= 0.8 * total) or (total >= 1 and mono == total):
                out.append(tuple(line["bbox"]))
    return out



def _own_lines(item, boxes, lines, rect):
    """Lines of a text box that no smaller text box inside it also holds.

    The layout model sometimes returns a low-confidence box around a whole
    list on top of one box per entry. Splitting the outer box again would put
    every entry on the page twice, so its lines that an inner box already
    holds are left to that box.
    """
    box = rect(item)
    area = (box[2] - box[0]) * (box[3] - box[1])
    inner = [rect(b) for b in boxes if b is not item and b[2] in PROSE_LABELS]
    inner = [r for r in inner if (r[2] - r[0]) * (r[3] - r[1]) < 0.9 * area and _inside(r, box, 2.0)]
    mine = [l for l in lines if _inside(l, box)]
    return sorted((l for l in mine if not any(_inside(l, r) for r in inner)), key=lambda l: (l[1], l[0]))

def _is_code_line(line, code):
    return any(_inside(line, c, 1.0) and _inside(c, line, 1.0) for c in code)


def _is_listing(item, lines, code, rect):
    """A text box whose lines are mostly program code (at least 4 code lines)."""
    if not code or not lines or item[2] not in TEXT_LABELS:
        return False
    box = rect(item)
    inside = [l for l in lines if _inside(l, box)]
    n = sum(_is_code_line(l, code) for l in inside)
    return n >= 4 and n >= 0.6 * len(inside)


def _split_code(boxes, lines, code, rect, as_box):
    """Keep runs of program-code lines exactly as printed.

    The engine joins the lines of a text box into one paragraph and re-flows
    it, which merges statements ("finallyprint(...)") and destroys
    indentation. Two or more consecutive lines set in a fixed-pitch font are
    taken out of their box and kept in place untranslated; the prose lines of
    the same box keep a box of their own. A single inline identifier never
    qualifies, so ordinary sentences with `code` words are untouched.
    """
    if not code or not lines:
        return boxes
    out = []
    for item in boxes:
        if item[2] not in ("plain text", "figure"):
            out.append(item)
            continue
        box = rect(item)
        inside = _own_lines(item, boxes, lines, rect) if item[2] == "plain text" else sorted(
            (l for l in lines if _inside(l, box)), key=lambda l: (l[1], l[0]))
        is_code = [any(_inside(l, c, 1.0) and _inside(c, l, 1.0) for c in code) for l in inside]
        if sum(is_code) < 2:
            out.append(item)
            continue
        # A figure listing made mostly of monospace lines (e.g. a code box) is
        # kept verbatim so keywords and comments are never translated over code.
        if item[2] == "figure":
            if len(inside) >= 3 and sum(is_code) >= 0.7 * len(inside):
                out.append(as_box(box, "isolate_formula"))
            else:
                out.append(item)
            continue
        runs, cur = [], None
        for l, flag in zip(inside, is_code):
            if cur is not None and cur[0] == flag:
                cur[1].append(l)
            else:
                cur = [flag, [l]]
                runs.append(cur)
        # A lone code line between prose stays prose; a lone prose line
        # between code (a blank-ish comment) stays with the code.
        if not any(flag and len(ls) >= 2 for flag, ls in runs):
            out.append(item)
            continue
        for flag, ls in runs:
            region = (min(l[0] for l in ls) - 0.5, min(l[1] for l in ls) - 0.5,
                      max(l[2] for l in ls) + 0.5, max(l[3] for l in ls) + 0.5)
            if flag and len(ls) >= 2:
                out += [as_box((l[0] - 0.3, l[1] - 0.3, l[2] + 0.3, l[3] + 0.3), "isolate_formula") for l in ls]
            else:
                out.append(as_box((box[0], region[1], box[2], region[3]), "plain text"))
    return out


def _split_hanging(boxes, lines, rect, as_box):
    """Split a reference list set with hanging indents into one box per entry.

    Author-year bibliographies have no number to split on: each entry starts
    at the left margin and its continuation lines are indented. The engine
    joins the whole list into one paragraph, so entries run into each other.
    The pattern is accepted only when most entry starts are followed by an
    indented line, which a run of ordinary first-line-indented paragraphs
    never shows.
    """
    if not lines:
        return boxes
    out = []
    for item in boxes:
        if item[2] not in PROSE_LABELS:
            out.append(item)
            continue
        box = rect(item)
        inside = _own_lines(item, boxes, lines, rect)
        rows = _rows(inside) if inside else []
        if len(rows) < 5 or any(len(r["cells"]) != 1 for r in rows):
            out.append(item)
            continue
        first = [r["cells"][0] for r in rows]
        left = min(c[0] for c in first)
        start = [c[0] <= left + 2.5 for c in first]
        cont = [left + 4.0 <= c[0] <= left + 30.0 for c in first]
        if not start[0] or not all(s or c for s, c in zip(start, cont)):
            out.append(item)
            continue
        starts = [i for i, s in enumerate(start) if s]
        followed = sum(1 for i in starts[:-1] if cont[i + 1])
        if len(starts) < 3 or sum(cont) < 2 or followed < 0.6 * (len(starts) - 1):
            out.append(item)
            continue
        bounds = starts + [len(rows)]
        for a, b in zip(bounds, bounds[1:]):
            ls = [c for r in rows[a:b] for c in r["cells"]]
            out.append(as_box((box[0], min(l[1] for l in ls) - 0.5, max(box[2], max(l[2] for l in ls)),
                               max(l[3] for l in ls) + 0.5), "plain text"))
    return out


REF_STRONG = re.compile(
    r"^\s*(?:\[\d{1,3}\]"                                   # [12]
    r"|\[[A-Za-z\u00b4`'\u00c0-\u017f+.-]{1,12}\d{2,4}[a-z]?\]"  # [Béz70], [KL+21]
    r"|\d{1,3}\.\s+[A-Z][^\s,]*,\s+[A-Z]\."                 # 12. Smith, J.
    r"|[A-Z][A-Za-z'\u00b4\u00c0-\u017f-]+,\s+[A-Z]\.)")      # Smith, J.
REF_LOOSE = re.compile(
    r"^\s*(?:\d{1,3}\.\s+[A-Z]"                             # 12. Anything
    r"|[A-Z][A-Za-z'\u00b4\u00c0-\u017f-]+,\s+[A-Z][a-z]+"   # Smith, John
    r"|[A-Z][\w'\u00b4\u00c0-\u017f.-]*(?:\s+[\w'\u00b4\u00c0-\u017f.-]+){0,3}(?:,|\s+and\s|\.\s))")  # John Smith, / John de Smith and / John Gardner.
REF_YEAR = re.compile(r"\b(?:1[89]|20)\d\d[a-z]?\b")
REF_LINK = re.compile(r"https?://|doi\.org|\bdoi:", re.I)
REF_HEADING = re.compile(r"^\s*(?:[A-Z]\.?\s*|\d+\.?\s*|Appendix\s+\w+\.?\s*)?"
                         r"(?:references|bibliography|works cited|literature cited)\s*$", re.I)


def _keep_references(boxes, lines, rect, as_box):
    """Keep bibliography entries exactly as printed.

    A reference entry is a citation record, not prose: translating it gains
    little, the engine re-flows it (entries glued together, accented names
    broken) and the model translates some titles and not others, so the same
    page comes out half translated from one run to the next.

    A text box of up to 8 lines that cites a year and opens like an entry in
    any numbering style ("[12] ...", "[Béz70] ...", "12. Smith, J.",
    "Smith, J.") is an entry anywhere on the page. Below a References heading
    (in its column, or in a column to its right, and above the next title in
    that column) looser openings count too ("12. Agency ...", "Smith, John",
    "John Smith, ..."), a web link stands in for the year, and a box that was
    not split per entry is kept whole when it has at least one year per four
    lines. Runs after the list splitting, so most entries have their own box.
    """
    if not lines:
        return boxes
    heads = [l for l in lines if REF_HEADING.match(l[4])]
    titles = [rect(b) for b in boxes if b[2] == "title"]

    def same_column(a, b):
        return min(a[2], b[2]) - max(a[0], b[0]) > 0

    def under_heading(box):
        for h in heads:
            if box[0] >= h[2] - 1.0:          # a column to the right of the heading
                return True
            if same_column(box, h) and box[1] >= h[1] - 1.0:
                stop = [t[1] for t in titles if same_column(t, h) and t[1] > h[3] + 1.0]
                if not stop or box[1] < min(stop):
                    return True
        return False

    out = []
    meta = []
    for item in boxes:
        label = item[2]
        if label not in ("plain text", "abandon"):
            out.append(item)
            meta.append(None)
            continue
        box = rect(item)
        inside = sorted((l for l in lines if _inside(l, box)), key=lambda l: (l[1], l[0]))
        if not inside:
            out.append(item)
            meta.append(None)
            continue
        # Count physical visual rows, not raw PDF span fragments (a single
        # reference line with italics or superscripts splits into several lines).
        rows = _rows(inside)
        row_texts = [" ".join(c[4] for c in r["cells"]) for r in rows]
        text = " ".join(row_texts)
        first = row_texts[0]
        years = len(REF_YEAR.findall(text))
        strong = bool(REF_STRONG.match(first))
        entry = False
        if strong:
            if len(rows) <= 8 and years:
                entry = True
            elif len(rows) > 8 and years * 4 >= len(rows) and sum(bool(REF_STRONG.match(t)) for t in row_texts) >= 2:
                entry = True
        if not entry and label == "plain text" and heads and under_heading(box):
            opens = strong or bool(REF_LOOSE.match(first))
            if len(rows) <= 8:
                entry = opens and bool(years or REF_LINK.search(text))
            else:
                entry = opens and years * 4 >= len(rows)
        out.append(as_box(box, "isolate_formula") if entry else item)
        meta.append((box, rows, row_texts, label, strong, entry))
    # Pass 2:
    # (a) Keep a column-bottom reference entry whose year wrapped to the next column.
    # (b) Keep a column-top continuation tail glued to the following REF_STRONG entry
    #     (e.g. tail of [10] merged with [11] at the top of the right column).
    for idx, info in enumerate(meta):
        if info is None or info[5]:
            continue
        box, rows, row_texts, label, strong, _ = info
        if label != "plain text":
            continue
        if strong and len(rows) <= 4:
            if any(other is not None and other[5] and other[4] and same_column(box, other[0])
                   and -2.0 <= box[1] - other[0][3] <= 18.0 for other in meta):
                out[idx] = as_box(box, "isolate_formula")
                meta[idx] = (box, rows, row_texts, label, strong, True)
                continue
        if not strong:
            first_strong = next((k for k, t in enumerate(row_texts) if REF_STRONG.match(t)), None)
            years = len(REF_YEAR.findall(" ".join(row_texts)))
            if (first_strong is not None and 1 <= first_strong <= 4 and years
                    and (len(rows) <= 8 or years * 5 >= len(rows))):
                near_kept_ref = any(
                    other is not None and other[5] and other[4] and (
                        (same_column(box, other[0]) and -2.0 <= other[0][1] - box[3] <= 18.0)
                        or (same_column(box, other[0]) and -2.0 <= box[1] - other[0][3] <= 18.0)
                        or (box[0] >= other[0][2] - 1.0)
                    )
                    for other in meta
                )
                if near_kept_ref or (heads and under_heading(box)):
                    out[idx] = as_box(box, "isolate_formula")
                    meta[idx] = (box, rows, row_texts, label, True, True)
    return out


_SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_FOOTNOTE_START = re.compile(
    r"^\s*(?:([¹²³⁴⁵⁶⁷⁸⁹⁰]{1,2})|(\d{1,2}))(?=\s|[A-Z]|https?://|www\.)",
    re.I,
)
_FOOTNOTE_LABEL = re.compile(r"^\s*(?:NOTE|SOURCE)\s*:", re.I)


def _leading_is_superscript(line, glyphs) -> bool:
    """True when an ASCII leading footnote digit is visibly smaller than the line's body text."""
    if not glyphs:
        return False
    x0, y0, x1, y1 = line[:4]
    row = [g for g in glyphs if x0 - 1.0 <= g[0] <= x1 + 1.0 and y0 - 1.5 <= (g[1] + g[2]) / 2.0 <= y1 + 1.5]
    if len(row) < 2:
        return False
    row.sort(key=lambda g: g[0])
    body_sizes = sorted(g[3] for g in row[1:])
    body_sz = body_sizes[len(body_sizes) // 2]
    return row[0][3] <= 0.85 * body_sz


def _split_footnote_runs(boxes, lines, rect, as_box, glyphs=None, page_height=None):
    """Split a dense, consecutive footnote block into its original text lines.

    Only applies when a box (plain text, table_footnote, or a misclassified
    body-footer `abandon` block) contains at least three strictly increasing
    numbered footnotes, optionally followed by NOTE/SOURCE lines. Each
    footnote (with any short wrapped continuation lines) becomes its own
    translated box so URLs and footnote markers never merge into one paragraph.
    """
    if not lines:
        return boxes
    out = []
    for item in boxes:
        if item[2] not in ("plain text", "table_footnote", "abandon"):
            out.append(item)
            continue
        box = rect(item)
        if item[2] == "abandon" and page_height and box[1] < 0.15 * page_height:
            out.append(item)
            continue
        inside = sorted((l for l in lines if _inside(l, box, 1.0)), key=lambda l: (l[1], l[0]))
        if len(inside) < 3:
            out.append(item)
            continue
        starts = [i for i, line in enumerate(inside)
                  if _FOOTNOTE_START.match(line[4]) or _FOOTNOTE_LABEL.match(line[4])]
        numbered = []
        nums = []
        sup_count = 0
        for i in starts:
            m = _FOOTNOTE_START.match(inside[i][4])
            if not m:
                continue
            is_uni_sup = bool(m.group(1))
            if is_uni_sup or _leading_is_superscript(inside[i], glyphs):
                sup_count += 1
            elif item[2] == "abandon":
                continue
            raw_num = (m.group(1) or m.group(2)).translate(_SUP_DIGITS)
            numbered.append(i)
            nums.append(int(raw_num))
        has_note_label = any(_FOOTNOTE_LABEL.match(inside[i][4]) for i in starts)
        if not (sup_count >= 3 or (len(numbered) >= 2 and has_note_label)):
            out.append(item)
            continue
        # Strictly increasing footnote numbers; allow up to 4 wrapped continuation lines per note.
        if any(b <= a for a, b in zip(nums, nums[1:])):
            out.append(item)
            continue
        if any(b - a > 5 for a, b in zip(numbered, numbered[1:])):
            out.append(item)
            continue
        first = numbered[0]
        groups = []
        for pos, start in enumerate(numbered):
            end = numbered[pos + 1] if pos + 1 < len(numbered) else len(inside)
            label = next((j for j in starts if j > start and (j >= end or _FOOTNOTE_LABEL.match(inside[j][4]))), None)
            if label is not None and label < end:
                end = label
            groups.append(inside[start:end])
        last = max(numbered[-1], *(inside.index(g[-1]) for g in groups if g))
        note_starts = [i for i in starts if i > numbered[-1] and _FOOTNOTE_LABEL.match(inside[i][4])]
        if note_starts:
            last = len(inside) - 1
        before, after = inside[:first], inside[last + 1:]
        if before:
            out.append(as_box((box[0], min(l[1] for l in before) - 0.5,
                               box[2], max(l[3] for l in before) + 0.5), item[2]))
        for group in groups:
            out.append(as_box((box[0], min(l[1] for l in group) - 0.5,
                               box[2], max(l[3] for l in group) + 0.5), "plain text"))
        if note_starts:
            for idx, start in enumerate(note_starts):
                end = note_starts[idx + 1] if idx + 1 < len(note_starts) else last + 1
                note_group = inside[start:end]
                if note_group:
                    out.append(as_box((box[0], min(l[1] for l in note_group) - 0.5, box[2],
                                       max(l[3] for l in note_group) + 0.5), "plain text"))
        if after:
            out.append(as_box((box[0], min(l[1] for l in after) - 0.5,
                               box[2], max(l[3] for l in after) + 0.5), item[2]))
    return out


_MARGIN_NORM = re.compile(r"\d+")
_STAMP_HINT = re.compile(r"[\d|©]|www\.|arxiv:", re.I)
_STRICT_STAMP = re.compile(r"^(?:page\s*\d+|\d+)$|\brev\.?\s*\d|arxiv:|issn|©", re.I)


def _keep_margin_headers(boxes, lines, page_height, repeat_headers, rect, as_box, glyphs=None):
    """Keep repeating tiny margin stamps/page numbers untouched.

    The engine still re-typesets and shrinks `abandon` boxes, which turns small
    form codes and page stamps (e.g. "Form W-9 (Rev. 3-2024)", "Page 6") into
    tiny garbled text. Restrict preservation to repeating margin `abandon` boxes
    that are strictly stamp-like (revision/page/arXiv/ISSN/copyright) or set at
    <=7.5pt, so normal 8-10pt running titles keep translating naturally.
    """
    if not lines or not repeat_headers or not page_height:
        return boxes
    out = []
    for item in boxes:
        if item[2] != "abandon":
            out.append(item)
            continue
        r = rect(item)
        if not (r[3] <= 0.08 * page_height or r[1] >= 0.92 * page_height):
            out.append(item)
            continue
        text = " ".join(l[4] for l in lines if _inside(l, r)).strip()
        if not text or len(text) > 55 or not _STAMP_HINT.search(text):
            out.append(item)
            continue
        norm = _MARGIN_NORM.sub("#", text.lower().strip())
        if norm not in repeat_headers:
            out.append(item)
            continue
        small_font = False
        if glyphs:
            gs = [g[3] for g in glyphs if r[0] - 1 <= g[0] <= r[2] + 1 and r[1] - 1 <= (g[1] + g[2]) / 2 <= r[3] + 1]
            small_font = bool(gs) and max(gs) <= 7.5
        if small_font or _STRICT_STAMP.search(text):
            out.append(as_box(r, "isolate_formula"))
        else:
            out.append(item)
    return out


_ALG_CUES = re.compile(r"\b(?:begin|end|return|if|else|then|for|while)\b|←")


def _keep_algorithm_boxes(boxes, lines, rect, as_box):
    """Keep unnumbered pseudocode figure/table boxes intact as printed.

    Pseudocode formatted with `begin`/`end`/`←` instead of `1:` steps is not
    matched by rule-based `algorithm_regions()`. Translating it inside a figure
    or table box collapses column vectors into superscripts and mixes keywords.
    """
    if not lines:
        return boxes
    out = []
    for item in boxes:
        if item[2] not in ("figure", "table"):
            out.append(item)
            continue
        r = rect(item)
        inside = [l for l in lines if _inside(l, r)]
        if len(inside) < 4:
            out.append(item)
            continue
        text = "\n".join(l[4] for l in inside)
        if any(ALG_TITLE.match(l[4]) for l in inside) and len(_ALG_CUES.findall(text)) >= 4:
            out.append(as_box(r, "isolate_formula"))
        else:
            out.append(item)
    return out


SUBFIG_LABEL = re.compile(r"^\(\s*(?:[a-zA-Z]|i{1,3}|iv|vi{0,3}|ix|x|\d{1,2})\s*\)$")
# Word sets the labels of figures side by side as one line padded with spaces.
SUBFIG_ROW = re.compile(r"^\([A-Za-z]\)(?:\s{4,}\([A-Za-z]\))+$")


def _keep_subfig_labels(boxes, lines, rect, as_box):
    """Keep standalone short subfigure labels such as (a), (b), (i), (A) intact.

    Inside figure boxes the engine re-typesets short parenthesised labels using
    the wider CJK fallback metrics, which wraps the opening parenthesis onto its
    own line above `a)`. Pinning isolated labels as `isolate_formula` keeps them
    single-line in their original font and coordinates.
    """
    if not lines:
        return boxes
    existing_iso = [rect(b) for b in boxes if b[2] == "isolate_formula"]
    extra = []
    for l in lines:
        t = l[4].strip()
        if not SUBFIG_LABEL.match(t) and not SUBFIG_ROW.match(t):
            continue
        # Require horizontal separation from neighbouring lines on the same row
        # so an inline fragment in running prose is never pinned.
        cy = (l[1] + l[3]) / 2.0
        lh = max(1.0, l[3] - l[1])
        touching = any(
            o is not l and abs((o[1] + o[3]) / 2.0 - cy) < 0.6 * lh
            and max(0.0, max(o[0] - l[2], l[0] - o[2])) < CELL_GAP
            for o in lines
        )
        if touching:
            continue
        if any(_inside(l, r) for r in existing_iso):
            continue
        # A row of labels is wide: kept tight, it cannot reach into the caption below.
        extra.append(as_box(_pin(l) if SUBFIG_ROW.match(t) else (l[0] - 0.5, l[1] - 0.3, l[2] + 0.5, l[3] + 0.3),
                            "isolate_formula"))
    return list(boxes) + extra


def _trim_heading_overlap(boxes, lines, rect, as_box):
    """Keep a heading box from clipping the ascenders of the body line below it."""
    if not lines:
        return boxes
    rects = [rect(b) for b in boxes]
    body_rects = [rects[i] for i, b in enumerate(boxes) if b[2] in ("plain text", "paragraph", "text")]
    out = []
    for i, item in enumerate(boxes):
        if item[2] != "title":
            out.append(item)
            continue
        r = list(rects[i])
        changed = False
        for br in body_rects:
            if not (min(r[2], br[2]) > max(r[0], br[0]) and -4.0 <= br[1] - r[3] <= 4.0):
                continue
            # Body line whose vertical centre lies inside the body box, yet its
            # ascenders reach up into the title's bottom edge.
            for l in lines:
                cy = (l[1] + l[3]) / 2.0
                if (min(r[2], l[2]) > max(r[0], l[0]) and br[1] - 4.0 <= l[1] < r[3]
                        and cy >= br[1] - 0.5 and l[1] > r[1] + 4.0):
                    new_y1 = l[1] - 0.2
                    if new_y1 < r[3] and new_y1 > r[1] + 4.0:
                        r[3] = new_y1
                        changed = True
        out.append((tuple((64, float(v)) for v in r), item[1], item[2]) if changed else item)
    return out


def _release_body_row(boxes, glyphs, rect):
    """End a heading box at its own baseline when prose follows without a gap.

    The engine rounds a box outwards by up to 2 pt and gives a glyph to the
    heading first. With a run-in subsection the box then takes the part of the
    first body line below it, up to its right edge, even inside a word.
    """
    if not glyphs:
        return boxes
    rects = [rect(b) for b in boxes]
    prose = [rects[i] for i, b in enumerate(boxes) if b[2] in ("plain text", "paragraph", "text")]
    out = list(boxes)
    for i, item in enumerate(boxes):
        if item[2] != "title":
            continue
        r = rects[i]
        near = [g for g in glyphs if r[0] <= g[0] <= r[2] and r[1] < g[2] and g[1] < r[3] + 2]
        own = [g for g in near if g[2] <= r[3] + 0.01]
        below = [g for g in near if g[2] > r[3] + 0.01 and (g[1] + g[2]) / 2 > r[3]
                 and any(b[0] - 1 <= g[0] <= b[2] and b[1] <= (g[1] + g[2]) / 2 <= b[3] for b in prose)]
        if not own or not below:
            continue
        bottom = max(g[2] for g in own) + 0.1
        # Every glyph under the heading must belong to prose: a second heading
        # row that the detector cut keeps its place in the heading.
        if bottom < r[3] and len(below) + len(own) == len(near):
            out[i] = (tuple((c[0], float(v)) for c, v in zip(item[0], (r[0], r[1], r[2], bottom))),
                      item[1], item[2])
    return out


def _inline_equation_references(boxes, lines):
    """Release a prose citation misclassified as a separate equation tag."""
    prose = [[v for _, v in item[0]] for item in boxes if item[2] == "plain text"]
    if not prose:
        return boxes
    keep = []
    for item in boxes:
        if item[2] == "formula_caption":
            x, y, right, bottom = [v for _, v in item[0]]
            mid = (y + bottom) / 2
            h = bottom - y
            if (h > 0 and any(a <= x and right <= c+1 and b <= mid < d-h
                              and any(a <= l[0] < x and 0 <= x-l[2] < 3*h
                                      and abs((l[1]+l[3])/2-mid) < .32*h
                                      and re.search(r"\b(?:in|from|see|by|using|eq\.?)$", l[4].strip(), re.I)
                                      for l in lines)
                              for a,b,c,d in prose)
                    and any(abs(l[0]-x) < .5*h and abs((l[1]+l[3])/2-mid) < .32*h
                            and re.fullmatch(r"\(\d+[a-z]?\)[,.;:]", l[4].strip()) for l in lines)):
                continue
        keep.append(item)
    return keep


def _protect_dimension_labels(page, boxes, lines):
    """Keep compact, comma-separated layer specs intact between table rules."""
    candidates = [l for l in lines if 0 < l[3] - l[1] <= 9 and len(l[4]) <= 65
                  and l[4].count(",") >= 2 and re.search(r"\b\d{2,6}-[dD]\b", l[4])]
    if not candidates:
        return boxes
    rules = page_rules(page)
    result = list(boxes)
    for x, y, right, bottom, *_ in candidates:
        boundaries = [b for a, b, c in rules if a <= x and right <= c]
        if not (any(0 <= y - b < 3 for b in boundaries)
                and any(0 <= b - bottom < 3 for b in boundaries)):
            continue
        rect = (x - .4, y, right + .4, bottom)
        result.append((tuple((64, v) for v in rect), TEXT_SCORE, "isolate_formula"))
    return result


def protect_author_grid(page, boxes, lines):
    """Keep multi-column author grids above the abstract in their original type."""
    top = next((l[1] for l in lines if l[4].strip().casefold() == "abstract"), None)
    if top is None or top > page.rect.height * .65:
        return boxes
    rows = []
    for line in sorted((l for l in lines if l[3] < top), key=lambda l: l[1]):
        if not rows or line[1] - rows[-1][0][1] > 3:
            rows.append([])
        rows[-1].append(line)

    def name(text):
        parts = text.strip().rstrip("*∗†‡0123456789").split()
        return (2 <= len(parts) <= 5 and all(s[0].isupper() and
                all(c.isalpha() or c in ".-'’" for c in s) for s in parts))

    candidates = []
    for row in rows:
        if len(row) < 3 or not all(name(l[4]) for l in row):
            continue
        r = _union(row)
        if abs(r[0] + r[2] - page.rect.width) < 24:
            candidates.append(row)
    if len(candidates) < 2 or not any(re.search(r"[∗*†‡]", l[4]) for row in candidates for l in row):
        return boxes
    names = [l for row in candidates for l in row]
    result = []
    for item in boxes:
        rect = [x[1] for x in item[0]]
        if not any(_inside(l, rect) for l in names):
            result.append(item)
        elif any(_inside(l, rect) and l not in names for l in lines):
            return boxes  # do not swallow a title, abstract or affiliation
    for row in candidates:
        x, y, right, bottom = _union(row)
        result.append((tuple((64, v) for v in (x - .5, y, right + .5, bottom)),
                       TEXT_SCORE, "isolate_formula"))
    return result


def split_title_block(page, boxes):
    """Give each centered author or affiliation row above the abstract its own box.

    One box for the whole block makes one paragraph of it, so names, several
    affiliations and addresses run together. The rows count as a block when all
    are centered on the page and their left edges are ragged.
    """
    lines = page_lines(page)
    glyphs = page_glyphs(page)
    middle = page.rect.width / 2
    out = []
    for item in boxes:
        r = [c[1] for c in item[0]]
        if item[2] != "plain text" or r[3] > 0.42 * page.rect.height or abs((r[0] + r[2]) / 2 - middle) > 12:
            out.append(item)
            continue
        rows = []
        for l in sorted((l for l in lines if _inside(l, r, 3.0)), key=lambda l: (l[1] + l[3]) / 2):
            if rows and (l[1] + l[3]) / 2 - (rows[-1][1] + rows[-1][3]) / 2 < 0.5 * (l[3] - l[1]):
                rows[-1] = _union([rows[-1], l])
            else:
                rows.append(list(l[:4]))
        if (len(rows) < 2 or any(abs((q[0] + q[2]) / 2 - middle) > 4 for q in rows)
                or min(abs(a[0] - b[0]) for a, b in zip(rows, rows[1:])) < 8):
            out.append(item)
            continue
        cut = []
        for q in rows:
            own = [g for g in glyphs if q[0] - 1 <= g[0] <= q[2] and q[1] < (g[1] + g[2]) / 2 < q[3]]
            if not own:
                break
            em = max(g[3] for g in own)
            base = max(g[2] for g in own if g[3] > 0.8 * em)
            # The engine widens a box upwards by 1 pt and downwards by 2 pt.
            cut.append(((64, float(q[0] - 0.5)), (64, float(base - em + 0.4)),
                        (64, float(q[2] + 0.5)), (64, float(base + 0.1))))
        if len(cut) == len(rows):
            out.extend((c, item[1], item[2]) for c in cut)
        else:
            out.append(item)
    return out


def _doc_repeat_headers(pdf):
    """Normalized short lines that repeat in top/bottom 8% margins on >=2 pages."""
    if pdf is None or getattr(pdf, "page_count", 0) < 2:
        return set()
    counts = {}
    for pno in range(pdf.page_count):
        page = pdf[pno]
        h = page.rect.height
        seen_on_page = set()
        for l in page_lines(page):
            if not (l[3] <= 0.08 * h or l[1] >= 0.92 * h):
                continue
            t = l[4].strip()
            if not t or len(t) > 55 or not _STAMP_HINT.search(t):
                continue
            norm = _MARGIN_NORM.sub("#", t.lower())
            seen_on_page.add(norm)
        for norm in seen_on_page:
            counts[norm] = counts.get(norm, 0) + 1
    return {k for k, v in counts.items() if v >= 2}


LEADER_WORD = re.compile(r"^[.\u2026\u00b7]+$")


def _pin(l):
    """Box for a kept table piece, inset vertically so it holds only this row's glyphs."""
    inset = 0.2 * (l[3] - l[1])
    return (l[0] - 0.3, l[1] + inset, l[2] + 0.3, l[3] - inset)


def _table_note_cells(page, boxes):
    """Keep a detached superscript with its label, not as a numeric cell."""
    tables = [b for b in boxes if b[2] == 'table']
    if not tables or page.rotation:
        return boxes
    rows = [l for block in page.get_text('dict', flags=0)['blocks']
            for l in block.get('lines', ()) if tuple(l['dir']) == (1., 0.) and l['spans']]
    out = list(boxes)
    for table in tables:
        bounds = tuple(v for _, v in table[0])
        cells = [l for l in rows if _inside(l['bbox'], bounds, 0)]
        peers = [l for l in cells if len(l['spans']) >= 2
                 and l['spans'][-1]['flags'] & 1 and re.fullmatch('[0-9]', l['spans'][-1]['text'])
                 and l['spans'][-2]['text'].rstrip()[-1:].isalpha()]
        if not peers:
            continue
        for line in cells:
            mark = line['spans'][0]
            if len(line['spans']) != 1 or not re.fullmatch('[0-9]', mark['text']):
                continue
            candidates = []
            for label in cells:
                base = label['spans'][-1]
                em = base['size']
                if (not 0 < .52*em <= mark['size'] <= .8*em or base['font'] != mark['font']
                        or not .4*em < base['origin'][1]-mark['origin'][1] < .8*em
                        or abs(mark['bbox'][0]-base['bbox'][2]) > .08*em
                        or not re.fullmatch(r"[A-Za-z][A-Za-z' -]+ [A-Za-z-]+", base['text'])):
                    continue
                # A matching intact label in the same column is required.
                if any(abs(peer['bbox'][0]-label['bbox'][0]) < .2*em
                       and em < abs(peer['bbox'][1]-label['bbox'][1]) < 5*em
                       and peer['spans'][-2]['font'] == base['font']
                       and abs(peer['spans'][-2]['size']-em) < .05*em
                       and abs(peer['spans'][-1]['size']-mark['size']) < .05*em for peer in peers):
                    candidates.append(label)
            if len(candidates) != 1:
                continue
            label, = candidates
            a, b = label['bbox'], line['bbox']
            pad = .12 * label['spans'][-1]['size']
            region = (a[0]-pad, min(a[1], b[1])-pad, b[2]+pad, max(a[3], b[3])+pad)
            if not (bounds[0] <= region[0] and bounds[1] <= region[1]
                    and bounds[2] >= region[2] and bounds[3] >= region[3]):
                continue
            if any(l is not label and l is not line and _overlaps(l['bbox'], region) for l in rows):
                continue
            if any(other is not table and _overlaps(tuple(v for _, v in other[0]), region) for other in out):
                continue
            out.append((tuple((64, x) for x in region), TEXT_SCORE, 'plain text'))
    return out


def _table_pin(line, inside):
    """Keep the bracket's center without claiming narrow initials beside it."""
    pin = _pin(line)
    if len(line) < 5 or line[4] != '[':
        return pin
    x, y, right, bottom = line[:4]
    width, height = right - x, bottom - y
    if not 0 < width < .4 * height:
        return pin
    # Require two independent prose rows, not a citation or inline delimiter.
    # Only the ownership box changes, never the original glyph or its origin.
    rows = [(top + end) / 2 for left, top, _, end, value, *_ in inside
            if 0 <= left - right <= .35 * width and y <= top < end <= bottom
            and .18 * height <= end - top <= .45 * height and KEEP.search(value)]
    if len(rows) < 2 or max(rows) - min(rows) < .2 * height:
        return pin
    pad = .30 * (pin[2] - pin[0])
    return pin[0] + pad, pin[1], pin[2] - pad, pin[3]


def _is_non_prose_table_line(text: str) -> bool:
    """True when every token on a table line is numeric, symbolic, sentinel, or a TABLE_IDENT."""
    toks = text.strip().split()
    if not toks:
        return False
    for t in toks:
        if KEEP.search(t) and not TABLE_FLOAT_SENTINEL.match(t) and not TABLE_IDENT.match(t):
            return False
    return True


def _pin_table_values(boxes, lines, words, rect, as_box, rules=None):
    """Keep the values of a table exactly where they are printed.

    A cell without a word to translate (a number, a code such as
    "(I20-I51)", a "..." placeholder, dot leaders) has nothing for the model,
    and its position is its meaning. With one box for the whole table the
    engine pulls such cells into the paragraph of the row label next to them
    and re-flows the row, so a row of values shifts by a column. Every such
    line inside a table box, and the run of such words that ends a row label
    (leaders and a code after the label), is kept as printed. The table box
    stays, so the labels are translated in place.
    """
    if not lines:
        return boxes
    out = list(boxes)
    for item in boxes:
        if item[2] != "table":
            continue
        box = rect(item)
        inside = [l for l in lines if _inside(l, box)]
        keep = [l for l in inside if _is_non_prose_table_line(l[4])]
        if len(keep) < 4:
            continue
        pins = list(keep)
        for l in inside:
            if _is_non_prose_table_line(l[4]) or not words:
                continue
            mid = (l[1] + l[3]) / 2
            ws = sorted((w for w in words if w[1] <= mid <= w[3] and w[0] >= l[0] - 1.0 and w[2] <= l[2] + 1.0),
                        key=lambda w: w[0])
            # Keep a complete bracketed citation out of the adjacent translated
            # label. A colour/font change inside the link can split its digits.
            if (len(ws) >= 2 and re.fullmatch(r"\[[A-Za-z]{2,12}\+?\d{2,4}[a-z]?\]", ws[-1][4])
                    and ws[-1][0] - ws[-2][2] >= 2 and abs(ws[-1][2] - l[2]) < 1):
                pins.append(ws[-1])
                out.append(as_box(_pin(_union(ws[:-1])), "plain text"))
                continue
            tail = []
            for w in reversed(ws):
                t = w[4]
                is_sentinel = bool(TABLE_FLOAT_SENTINEL.match(t))
                if (KEEP.search(t) and not is_sentinel) or not (re.search(r"\d", t) or LEADER_WORD.match(t) or is_sentinel):
                    break
                tail.append(w)
            # The whole run of values first. When its gap is only a word space the
            # label itself ends in a code, e.g. `Kirin 980 (2xA76@2.6GHz) 0.067`:
            # then the values begin further right, where other rows have theirs.
            for size in range(len(tail), 0, -1):
                if size == len(ws):
                    continue
                run = tail[:size]
                tail_x0 = min(w[0] for w in run)
                prev_w = ws[len(ws) - size - 1]
                # Require a clear column gutter before pinning a trailing numeric token.
                # Tight prose spaces (e.g. `Schaefer 2015]`, `Slit-Saddle 5K`) belong to
                # the label itself; an isolate_formula box placed ~1.6pt after the word
                # lets the engine swallow the word's last letter into the frozen box.
                # Use the local word height rather than a vertically-shifted union line height.
                local_h = min(l[3] - l[1], max(prev_w[3] - prev_w[1], min(w[3] - w[1] for w in run)))
                gap = tail_x0 - prev_w[2]
                aligned = sum(abs(k[0] - tail_x0) < 1.0 and abs(k[1] - l[1]) > local_h for k in keep) >= 2
                if gap >= max(4.5, 0.7 * local_h) if size == len(tail) else aligned and gap >= max(4.5, 0.45 * local_h):
                    pins.append((tail_x0, l[1], max(w[2] for w in run), l[3], ""))
                    break
        headers = _metric_headers(box, words, rules)
        if headers:
            pins = [l for l in pins if not any(_inside(l, h, .5) for h in headers)]
            pins.extend(headers)
        out += [as_box(_table_pin(l, inside), "isolate_formula") for l in pins]
    return out


GUTTER = 6.0


def _gutter(lines, x0, x1):
    """x of the widest vertical strip no line crosses, with a column on each side, or None."""
    spans = sorted((l[0], l[2]) for l in lines)
    best, reach = None, spans[0][1]
    for a, b in spans[1:]:
        if a - reach >= GUTTER:
            mid = (a + reach) / 2
            left = [l for l in lines if l[2] <= reach + 0.1]
            right = [l for l in lines if l[0] >= a - 0.1]
            # Real columns hold several lines and a fair share of the width;
            # a run-in heading or a word pushed right by a formula does not.
            wide = lambda side: max(l[2] for l in side) - min(l[0] for l in side) >= 0.2 * (x1 - x0)
            if (len(left) >= 3 and len(right) >= 3 and wide(left) and wide(right)
                    and (best is None or a - reach > best[1])):
                best = (mid, a - reach)
        reach = max(reach, b)
    return best[0] if best else None


def _split_columns(boxes, lines, rect, as_box):
    """Split a text box that spans a column gutter into one box per column.

    The layout model sometimes draws one box over the top of two columns (or
    over two author blocks side by side). The engine then reads each visual
    row across both columns as one line, mixes the two texts into one
    paragraph and sets the translation over the full width, on top of the
    other column. A vertical strip of at least GUTTER points that no line
    inside the box crosses, with three or more lines and a fifth of the
    box width on each side, is a column gap.
    """
    if not lines:
        return boxes
    out = []
    todo = list(boxes)
    while todo:
        item = todo.pop()
        if item[2] not in PROSE_LABELS:
            out.append(item)
            continue
        box = rect(item)
        inside = [l for l in lines if _inside(l, box)]
        cut = _gutter(inside, box[0], box[2]) if len(inside) >= 4 else None
        if cut is None:
            out.append(item)
            continue
        for side in ([l for l in inside if l[2] <= cut], [l for l in inside if l[0] >= cut]):
            region = (max(box[0], min(l[0] for l in side) - 1.0), min(l[1] for l in side) - 0.5,
                      min(box[2], max(l[2] for l in side) + 1.0), max(l[3] for l in side) + 0.5)
            todo.append(as_box(region, item[2]))
    return out


def _ruled_columns(box, words, rules):
    """Derive boundaries from whitespace shared by header and body."""
    if not words or not rules:
        return
    edges = sorted(y for x, y, r in rules if box[1]-2 < y < box[3]+2
                   and abs(x-box[0]) < 4 and abs(r-box[2]) < 4)
    if len(edges) != 3 or edges[1]-edges[0] > 32:
        return
    top, header, bottom = edges
    ws = [w for w in words if _inside(w, (box[0], top, box[2], bottom), 0)]
    if len(ws) < 25:
        return
    cuts = [box[0]]
    right = box[0]
    for w in sorted(ws, key=lambda w: w[0]):
        if w[0] - right >= 4 and right > box[0]:
            cuts.append((right + w[0]) * .5)
        right = max(right, w[2])
    cuts.append(box[2])
    if not 4 <= len(cuts)-1 <= 10:
        return
    columns = [[w for w in ws if x <= w[0] < r] for x, r in zip(cuts, cuts[1:])]
    return edges, ws, columns


def _metric_headers(box, words, rules):
    """Keep named sample groups and their identical repeated metric labels.

    Do not pin the left stub, row labels, or a table of ordinary prose.
    All groups must have a name and count over the same short metrics.
    """
    parsed = _ruled_columns(box, words, rules)
    if not parsed:
        return []
    (top, header, _), _, columns = parsed
    pins, signature = [], None
    for col in columns[1:]:
        head = [w for w in col if (w[1]+w[3])/2 < header]
        body = [w for w in col if (w[1]+w[3])/2 > header]
        if len(head) < 4 or len(body) < 6 or not all(re.fullmatch(r'[−+\d.,%*]+', w[4]) for w in body):
            return []
        split = (min(w[1]+w[3] for w in head) + max(w[1]+w[3] for w in head))/4
        names = sorted((w for w in head if (w[1]+w[3])/2 < split), key=lambda w:w[0])
        metrics = sorted((w for w in head if (w[1]+w[3])/2 >= split), key=lambda w:w[0])
        labels = tuple(w[4] for w in metrics)
        if not (2 <= len(names) <= 4 and 2 <= len(metrics) <= 4
                and all(re.fullmatch(r'[A-Z][\w-]{0,15}',w[4]) for w in names[:-1])
                and re.fullmatch(r'\d+(?:\.\d+)?[KMG]',names[-1][4])
                and all(len(s) <= 6 for s in labels) and len(set(labels)) > 1
                and (signature is None or signature == labels)
                and max(w[3] for w in names) < min(w[1] for w in metrics)):
            return []
        signature = labels
        pins.extend((_union(names), _union(metrics)))
    return pins


def _ruled_cells(box, words, rules, as_box):
    """A marker column establishes row breaks even if other cells wrap."""
    parsed = _ruled_columns(box, words, rules)
    if not parsed:
        return
    (top, header, bottom), ws, columns = parsed
    body = [[w for w in col if (w[1]+w[3])/2 > header] for col in columns]
    candidates = [col for col in body if len(col) >= 3
                  and all(re.fullmatch(r"[✓✔×✗]|\d{1,3}", w[4]) for w in col)]
    if not candidates:
        return
    markers = sorted(candidates[0], key=lambda w: w[1])
    starts = [w[1] for w in markers]
    if (starts[0]-header > 7 or len(ws) < 2*len(columns)*len(starts)
            or any(y-x < 6 for x, y in zip(starts, starts[1:]))):
        return
    # Require independent evidence that the left column starts on each row.
    if any(not any(abs(w[1]-y) < 3.5 for w in body[0]) for y in starts):
        return
    result = []
    bounds = [top, header] + [y-1 for y in starts[1:]] + [bottom]
    for col in columns:
        for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
            cell = [w for w in col if a <= (w[1]+w[3])/2 < b]
            if not cell:
                continue
            region = _union(cell)
            label = " ".join(w[4] for w in cell)
            if not KEEP.search(label) or (i and re.search(r"\[\d+\]", label)):
                result.append(as_box(region, "isolate_formula"))
            else:
                result.append(as_box(region))
    return result


def _repair_prose_edges(boxes, lines, words, rect, as_box):
    """Correct cut paragraph edges using contiguous *source* lines only."""
    if not lines:
        return boxes
    out = []
    for item in boxes:
        if item[2] != "plain text":
            out.append(item)
            continue
        box = rect(item)
        inside = sorted((l for l in lines if _inside(l, box, .1)), key=lambda l: l[1])
        # A paragraph detector can omit the first words of every line in
        # a wide paragraph. Require multiple long, left-aligned source lines.
        if (len(inside) >= 2 and box[2]-box[0] > 200
                and all(len(l[4]) >= 36 for l in inside)
                and max(l[0] for l in inside)-min(l[0] for l in inside) < 3):
            region = _union(inside)
            if 4 < box[0]-region[0] < .3*(box[2]-box[0]) and region[2]-box[2] < 15:
                expanded = (region[0]-.5,box[1],max(box[2],region[2]+.5),box[3])
                if not any(other is not item and other[2] in TEXT_LABELS
                           and _covered(rect(other), expanded) for other in boxes):
                    item = as_box(expanded)
                    box = list(expanded)
        out.append(item)
    return out


_SECTION_PREFIX = re.compile(r"[1-9][0-9]{0,2}(?:\.[0-9]{1,3}){1,4}\.?$")


def _split_leading_section_title(boxes, lines, rect, as_box):
    """Require a separate marker, larger title row and a distinct prose row."""
    if not lines:
        return boxes
    out = []
    for item in boxes:
        out.append(item)
        if item[2] != 'plain text':
            continue
        r = rect(item)
        inside = sorted((l for l in lines if _inside(l, r, .15)), key=lambda l: (l[1], l[0]))
        if len(inside) < 3:
            continue
        marker, title = sorted(inside[:2], key=lambda line: line[0])
        body = inside[2]
        em, body_em = marker[3] - marker[1], body[3] - body[1]
        bottom = max(marker[3], title[3])
        gap = body[1] - bottom
        if (not _SECTION_PREFIX.fullmatch(marker[4]) or not title[4][:1].isalpha()
                or not re.search(r'[A-Za-z]{4,}', title[4]) or re.search(r'(?:\.\s*){4,}|…{2,}', title[4])
                or not 0 < body_em * 1.04 <= em <= body_em * 1.6
                or max(abs(marker[j] - title[j]) for j in (1, 3)) > .08 * em
                or not .12 * em <= title[0] - marker[2] <= 1.4 * em
                or not .25 * body_em <= gap <= 1.25 * body_em
                or abs(marker[0] - r[0]) > .5 * em or abs(body[0] - marker[0]) > em
                or title[2] > r[2] + .2 * em or marker[1] - r[1] > .7 * em
                or not re.search(r'[a-z]{3,}', body[4])
                or any(b is not item and _overlaps((r[0], r[1], r[2], body[1]), rect(b)) for b in boxes)):
            continue
        # A midpoint can pull punctuation on the next baseline into the title.
        # Reserve most of the measured whitespace for the first prose row.
        cut = bottom + .12 * gap
        out[-1:] = [as_box((r[0], r[1], r[2], cut), 'title'),
                    as_box((r[0], cut, r[2], r[3]), item[2])]
    return out


def _form_sections(boxes, lines, rules, rect, as_box, page_height):
    """Keep two-cell headers and wrapped lines in their own regions."""
    if not lines or not rules:
        return boxes
    out = []
    for item in boxes:
        box = rect(item)
        if item[2] == "table":
            # A pair of horizontal rules meeting at the vertical divider,
            # beneath two headings, followed by a numbered list of rows.
            ls = [l for l in lines if _inside(l, box, .5)]
            if sum(bool(re.match(r"^\d+[.]\s", l[4])) for l in ls) >= 3:
                for x, y, r in rules:
                    if not (abs(x - box[0]) <= 3 and 6 < y-box[1] < 22 and
                            any(abs(xx-r)<1 and abs(yy-y)<1 and abs(rr-box[2])<3
                                for xx, yy, rr in rules)):
                        continue
                    head = sorted((l for l in ls if (l[1]+l[3])/2 < y), key=lambda l:l[0])
                    if len(head) != 2 or not head[0][2] < r < head[1][0]:
                        continue
                    out += [as_box(l[:4]) for l in head]
                    box[1] = y+.1
                    item = as_box(box, "table")
                    break
        elif item[2] == "abandon" and page_height and box[3] < page_height*.12:
            stamp = " ".join(l[4] for l in lines if _inside(l, box))
            if len(stamp) < 110 and re.search(r"\bForm\b", stamp, re.I) and re.search(r"\(Rev\.", stamp):
                item = as_box(box, "isolate_formula")
        elif item[2] == "plain text":
            for other in boxes:
                if other[2] != "plain text":
                    continue
                q = rect(other)
                if (abs(box[0]-q[0]) < 2 and abs(box[2]-q[2]) < 16 and box[1]+40 < q[1] < box[3]
                        and q[3] > box[3]+4 and box[3]-q[1] > 5):
                    before = [l for l in lines if _inside(l, box) and l[1] < q[1]-3]
                    after = [l for l in lines if _inside(l, q) and l[1] < box[3]]
                    if (before and after and max(l[3] for l in before) < q[1]+1 and
                            any(re.match(r"^[•●▪]", l[4]) for l in before) and
                            not any(re.match(r"^[•●▪]", l[4]) for l in after)):
                        box[3] = q[1]-.3
                        item = as_box(box)
                        break
        out.append(item)
    return out


def _separate_blocks(boxes, lines, rules, rect, as_box, page_height):
    """Keep distinct text flows out of the same paragraph."""
    if not lines:
        return boxes
    out = []
    for item in boxes:
        kind = item[2]
        box = rect(item)
        if kind == "table_footnote":
            # The bottom rule separates the table from the note. A detector
            # box that starts above it can capture the last cell's closing ')'.
            for x, y, right in rules or ():
                if (box[1] - 2 < y < box[1] + 2 and abs(box[0] - x) < 4
                        and right >= box[2] - 3):
                    box[1] = y + .1
                    item = as_box(box)
                    break
        elif kind == "plain text" and page_height and box[3] < page_height * .32:
            ls = sorted((l for l in lines if _inside(l, box, .2)), key=lambda l: l[1])
            # Multi-author bylines (including curly-brace group emails and
            # compact affiliation blocks) are bibliographic data. Keep every
            # line intact so adjacent columns and affiliations never fuse.
            _email_re = r"(?:\{[\w.,\s+-]+\}|[\w.+-]+)@[\w.-]+\.\w+"
            tail1 = ls[-1][4].strip() if ls else ""
            tail2 = (ls[-2][4].strip() + ls[-1][4].strip()) if len(ls) >= 2 else ""
            if (2 <= len(ls) <= 8
                    and (re.fullmatch(_email_re, tail1) or re.fullmatch(_email_re, tail2))
                    and all(len(l[4]) < 80 for l in ls)):
                out += [as_box(_pin(l), "isolate_formula") for l in ls]
                continue
            # Tight, numbered affiliation lines with raised author markers.
            numbered = [l for l in ls if re.match(r"^\d{1,2}\s*[A-ZÀ-Þ]", l[4])]
            if (4 <= len(ls) <= 16 and len(numbered) >= 3 and
                    re.search(r"\w,\s*\d", ls[0][4]) and
                    any(re.search(r"\b(?:Institut|University|Laborato|Department|Universit)", l[4])
                        for l in numbered)):
                stop = next((i for i, l in enumerate(ls) if l[1] > numbered[-1][3]
                             and re.match(r"^\s*\((?:Dated|Received)", l[4])), len(ls))
                if stop < len(ls):
                    out.append(as_box(_union(ls[stop:])))
                out.append(as_box(_union(ls[:stop]), "isolate_formula"))
                continue
        elif kind == "figure":
            # Group centred labels by node, not by the full drawing width.
            ls = sorted((l for l in lines if _inside(l, box, 0)), key=lambda l: l[1])
            if (len(ls) >= 10 and all(len(l[4]) <= 34 for l in ls)
                    and sum(bool(KEEP.search(l[4])) for l in ls) >= .7 * len(ls)):
                groups = []
                for l in ls:
                    h = l[3] - l[1]
                    prev = next((g for g in reversed(groups) if
                                 abs(g[-1][0]+g[-1][2]-l[0]-l[2]) < 3 and
                                 -.2*h <= l[1]-g[-1][3] <= .6*h), None)
                    if prev:
                        prev.append(l)
                    else:
                        groups.append([l])
                if sum(len(g) > 1 for g in groups) >= 3:
                    # Arbitrary node borders and arrows are drawn independently
                    # of text. Keep the vector diagram intact, not its caption.
                    out.append(as_box(box, "isolate_formula"))
                    continue
        out.append(item)
    return out


def _cluster_coords(vals, tol=2.0):
    if not vals:
        return []
    groups = [[vals[0]]]
    for v in vals[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def stacked_headers(page, boxes, lines):
    """One box for a table header set on two or three centered rows of one cell.

    Read row by row, `Number of` / `parameters` becomes two translations in
    English word order. The rows belong together when the rules around them
    hold nothing else.
    """
    if not lines or page.rotation or not any(b[2] == "table" for b in boxes):
        return boxes
    import table_cells
    rules, vrules = table_cells.ruled_lines(page)
    extra = []
    for item in boxes:
        if item[2] != "table":
            continue
        box = [c[1] for c in item[0]]
        inside = [l for l in lines if _inside(l, box)]
        for first in inside:
            h = first[3] - first[1]
            mid = (first[0] + first[2]) / 2
            top = max((y for x0, x1, y in rules if x0 - 1 <= mid <= x1 + 1 and y <= first[1] + 0.3 * h), default=None)
            bottom = min((y for x0, x1, y in rules if x0 - 1 <= mid <= x1 + 1 and y >= first[3] - 0.3 * h), default=None)
            if top is None or bottom is None or not 1.6 * h < bottom - top < 5 * h or top > box[1] + h:
                continue
            sides = [x for x, y0, y1 in vrules if y0 <= top + 2 and y1 >= bottom - 2]
            left = max((x for x in sides if x < first[0]), default=None)
            right = min((x for x in sides if x > first[2]), default=None)
            if left is None and right is None:
                continue
            left, right = box[0] - 2 if left is None else left, box[2] + 2 if right is None else right
            cell = sorted((l for l in inside if left < (l[0] + l[2]) / 2 < right and top < (l[1] + l[3]) / 2 < bottom),
                          key=lambda l: l[1])
            if cell[0] is not first or not 2 <= len(cell) <= 3 or not all(KEEP.search(l[4]) for l in cell):
                continue
            if any(l[0] < left - 1 or l[2] > right + 1 or abs(l[0] + l[2] - first[0] - first[2]) > 4
                   or abs((l[3] - l[1]) - h) > 0.15 * h for l in cell):
                continue
            if any(not 0.8 * h < b[1] - a[1] < 1.4 * h for a, b in zip(cell, cell[1:])):
                continue
            # A capital or a digit starts a label of its own.
            if any(not l[4].strip()[0].islower() for l in cell[1:]):
                continue
            r = _union(cell)
            extra.append((tuple((64, float(v)) for v in (r[0] - 0.5, r[1] - 0.3, r[2] + 0.5, r[3] + 0.3)),
                          TEXT_SCORE, "plain text"))
    return list(boxes) + extra


def _ruled_prose_cells(box, lines, rules, vrules, as_box):
    """Split ruled multi-line prose/bullet tables into per-cell boxes.

    Prevents line-by-line fragmentation in bordered tables (such as tax forms
    and contracts) where the layout model cuts one cell into separate rows.
    Only fires on grids with >=3 spanning horizontal rules, >=1 spanning
    vertical divider (2..6 columns), and at least one multi-line prose cell.
    """
    if not lines or not rules or not vrules:
        return None
    bw, bh = box[2] - box[0], box[3] - box[1]
    if bw < 100 or bh < 35:
        return None
    # Collect horizontal rule segments intersecting this table box.
    hsegs = [(max(box[0], x0), y, min(box[2], x1))
             for x0, y, x1 in rules
             if box[1] - 4 <= y <= box[3] + 4 and min(box[2], x1) - max(box[0], x0) >= 0.22 * bw]
    if not hsegs:
        return None
    by_y = []
    for seg in sorted(hsegs, key=lambda s: s[1]):
        if by_y and seg[1] - by_y[-1][0] <= 2.0:
            by_y[-1][1].append(seg)
        else:
            by_y.append([seg[1], [seg]])
    ys = []
    for _, segs in by_y:
        lo, hi = min(s[0] for s in segs), max(s[2] for s in segs)
        if hi - lo >= 0.80 * bw:
            ys.append(sum(s[1] for s in segs) / len(segs))
    if len(ys) < 3:
        return None
    top, bot = ys[0], ys[-1]
    th = bot - top
    if th < 30:
        return None
    # Collect vertical dividers running through most of the ruled table height.
    vsegs = [(x, max(top, y0), min(bot, y1))
             for x, y0, y1 in vrules
             if box[0] - 4 <= x <= box[2] + 4 and min(bot, y1) - max(top, y0) >= 8.0]
    by_x = []
    for seg in sorted(vsegs, key=lambda s: s[0]):
        if by_x and seg[0] - by_x[-1][0] <= 2.0:
            by_x[-1][1].append(seg)
        else:
            by_x.append([seg[0], [seg]])
    inner_xs = []
    for _, segs in by_x:
        # Measure merged vertical coverage along [top, bot].
        spans = sorted((s[1], s[2]) for s in segs)
        cov, cur_lo, cur_hi = 0.0, spans[0][0], spans[0][1]
        for a, b in spans[1:]:
            if a <= cur_hi + 2.5:
                cur_hi = max(cur_hi, b)
            else:
                cov += cur_hi - cur_lo
                cur_lo, cur_hi = a, b
        cov += cur_hi - cur_lo
        if cov >= 0.60 * th:
            inner_xs.append(sum(s[0] for s in segs) / len(segs))
    if not inner_xs:
        return None
    xs = _cluster_coords([box[0]] + inner_xs + [box[2]], tol=6.0)
    if not 3 <= len(xs) <= 7:
        return None
    # Reject tables that look like numeric matrices or dense plots.
    table_lines = [l for l in lines if _inside(l, (xs[0] - 2, top - 2, xs[-1] + 2, bot + 2), 0.1)]
    if len(table_lines) < 4:
        return None
    if sum(bool(KEEP.search(l[4])) for l in table_lines) < 0.70 * len(table_lines):
        return None
    cells = []
    multiline_prose = 0
    for y0, y1 in zip(ys, ys[1:]):
        for x0, x1 in zip(xs, xs[1:]):
            cl = sorted((l for l in table_lines
                         if x0 - 1.5 <= (l[0] + l[2]) / 2 <= x1 + 1.5
                         and y0 - 1.0 <= (l[1] + l[3]) / 2 <= y1 + 1.0),
                        key=lambda l: (l[1], l[0]))
            if not cl:
                continue
            has_prose = any(KEEP.search(l[4]) for l in cl)
            if has_prose and len(cl) >= 2:
                multiline_prose += 1
            # Keep distinct bullet items inside one cell as separate boxes so
            # each wrapped bullet translates as one intact sentence.
            b_idx = [i for i, l in enumerate(cl) if BULLET_TEXT.match(l[4])]
            if has_prose and len(b_idx) >= 2:
                groups = []
                if b_idx[0] > 0:
                    groups.append(cl[:b_idx[0]])
                for k, start in enumerate(b_idx):
                    end = b_idx[k + 1] if k + 1 < len(b_idx) else len(cl)
                    groups.append(cl[start:end])
                for grp in groups:
                    cells.append((grp, any(KEEP.search(g[4]) for g in grp)))
            else:
                cells.append((cl, has_prose))
    if multiline_prose < 1 or len(cells) < 4:
        return None
    # Require average prose cell length to reflect prose/clauses rather than bare codes.
    long_prose = sum(1 for cl, ok in cells if ok and sum(len(l[4]) for l in cl) >= 24)
    if long_prose < 2:
        return None
    out = []
    for cl, has_prose in cells:
        r = _union(cl)
        pad = (r[0] - 0.5, r[1] - 0.4, r[2] + 0.5, r[3] + 0.4)
        out.append(as_box(pad, "plain text" if has_prose else "isolate_formula"))
    return out


def correct(boxes, blocks, lines=None, rules=None, glyphs=None, code=None, words=None,
            bullets=None, page_height=None, repeat_headers=None, vrules=None):
    """boxes: engine layout list of ((tag, x0), (tag, y0), (tag, x1), (tag, y1)), score, name."""
    rect = lambda item: [c[1] for c in item[0]]
    as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), TEXT_SCORE, name)
    if fixes.on("linemerge"):
        boxes = _merge_line_fragments(boxes, rect)
        boxes = _drop_subsumed(boxes, lines, rect)
        boxes = _expand_cut_captions(boxes, lines, rect, as_box)
    algorithms = algorithm_regions(lines, rules) if lines and rules else []
    if algorithms:
        regions = [a["box"] for a in algorithms]
        boxes = [b for b in boxes if b[2] == "abandon"
                 or not any(_covered(rect(b), r) or _inside(rect(b), r, 0.0) for r in regions)]
    # A numbered program listing looks like a row list to the list detector
    # (line number, gap, statement). Splitting it into cells first would hide
    # its runs of code lines from _split_code, so such boxes skip it.
    listings = [b for b in boxes if fixes.on("code") and _is_listing(b, lines, code, rect)]
    out = (_correct_lists([b for b in boxes if b not in listings], blocks, lines, rect, as_box)
           + [(b[0], b[1], "plain text") for b in listings])
    if fixes.on("columns"):
        out = _split_columns(out, lines, rect, as_box)
    if fixes.on("code"):
        out = _split_code(out, lines, code, rect, as_box)
        out = _keep_algorithm_boxes(out, lines, rect, as_box)
    if fixes.on("refs"):
        out = _split_hanging(out, lines, rect, as_box)
    if fixes.on("numsplit"):
        out = _split_numbered_items(out, lines, rect, as_box)
        out = _split_bullet_items(out, lines, bullets, rect, as_box)
    if fixes.on("refkeep"):
        out = _keep_references(out, lines, rect, as_box)
    if fixes.on("tablevalues"):
        out = [child for item in out for child in
               (((_ruled_cells(rect(item), words, rules, as_box)
                  or _ruled_prose_cells(rect(item), lines, rules, vrules, as_box))
                 if item[2] == "table" else None) or [item])]
        out = _pin_table_values(out, lines, words, rect, as_box, rules)
    if fixes.on("marginkeep"):
        out = _keep_margin_headers(out, lines, page_height, repeat_headers, rect, as_box, glyphs)
    out = _keep_subfig_labels(out, lines, rect, as_box)
    out = _separate_blocks(out, lines, rules, rect, as_box, page_height)
    out = _form_sections(out, lines, rules, rect, as_box, page_height)
    if fixes.on("headingbounds") and fixes.on("sectionsplit"):
        out = _split_leading_section_title(out, lines, rect, as_box)
    out = _repair_prose_edges(out, lines, words, rect, as_box)
    out = _trim_heading_overlap(out, lines, rect, as_box)
    out = out + [as_box(b, "isolate_formula" if keep else "plain text")
                 for a in algorithms for b, keep in a["boxes"]]
    out = cover_glyphs(out, glyphs, rect, as_box) if glyphs and fixes.on("coverglyphs") else out
    if fixes.on("footnotes"):
        out = _split_footnote_runs(out, lines, rect, as_box, glyphs, page_height)
    out = _trim_heading_overlap(out, lines, rect, as_box)
    return _release_body_row(out, glyphs, rect) if fixes.on("headingbounds") else out


def _correct_lists(boxes, blocks, lines, rect, as_box):
    done, replaced, kinds, toc_bands = [], {}, [], []
    order = sorted(range(len(boxes)), key=lambda i: -_area(rect(boxes[i])))
    for second in (False, True):
        if second and not kinds:
            break
        for i in order:
            name = boxes[i][2]
            box = rect(boxes[i])
            if i in replaced or name not in TEXT_LABELS or any(_covered(box, d) for d in done):
                continue
            found = None
            if not second and name == "table":
                found = definition_blocks(blocks, box)
                found = found and [(b, False) for b in found]
            if not found and lines and not second and name != "title":
                rows = _rows([l for l in lines if _inside(l, box)])
                kind = _detect(rows) if rows else None
                found = kind and row_list_cells(lines, box, 5.0 if name == "table" else 2.0, None)
                if found:
                    kinds.append(kind)
                    if kind[0] == "toc":
                        toc_bands.append((kind[1], min(b[0][0] for b in found)))
            if not found and lines and second:
                # Rows the model boxed one by one, on a page that has a list.
                for kind in kinds:
                    # A chapter line is often boxed without its page number.
                    wide = [box[0], box[1], max(box[2], kind[1] + 2), box[3]] if kind[0] == "toc" else box
                    found = row_list_cells(lines, wide, known=kind)
                    if found:
                        if kind[0] == "toc":
                            toc_bands.append((kind[1], min(b[0][0] for b in found)))
                        break
            if found:
                # Drop the original label: inside a table the engine keeps each
                # paragraph at its original width and never lets a short term
                # grow. Cells kept untouched get "isolate_formula", which the
                # engine leaves in its original font and position (unlike
                # "abandon", which BabelDOC still re-typesets and shrinks).
                replaced[i] = [as_box(b, "isolate_formula" if keep else "plain text") for b, keep in found]
                done.append(box)
    out = []
    kept_boxes = []
    for i, item in enumerate(boxes):
        if i in replaced:
            out += replaced[i]
        elif item[2] in TEXT_LABELS and any(_covered(rect(item), d) for d in done):
            continue   # duplicate or nested box of a list that is now split
        else:
            out.append(item)
            kept_boxes.append(rect(item))
    # Rescue uncovered TOC rows missed by low-confidence layout detections on a confirmed TOC page.
    if lines and toc_bands:
        merged_bands = {}
        for rx, lx in toc_bands:
            key = next((k for k in merged_bands if abs(k - rx) <= ALIGN), rx)
            merged_bands[key] = min(merged_bands.get(key, lx), lx)
        covered = done + kept_boxes
        uncovered = [l for l in lines if not any(_inside(l, b) for b in covered)]
        for rx, lx in merged_bands.items():
            cand = [l for l in uncovered if l[0] >= lx - 14 and l[2] <= rx + ALIGN + 2]
            if not cand:
                continue
            ubox = _union(cand)
            found = row_list_cells(cand, ubox, known=("toc", rx))
            if found:
                out += [as_box(b, "isolate_formula" if keep else "plain text") for b, keep in found]
                done.append(ubox)
                uncovered = [l for l in uncovered if not _inside(l, ubox)]
    return out


def _protect_vector_plots(src, boxes, lines):
    """Keep dense scientific vector plots untouched so engine font subsets never corrupt axis labels."""
    if not any(b[2] == "figure" for b in boxes):
        return boxes
    drawings = src.get_drawings()
    if len(drawings) < 25:
        return boxes
    rect = lambda item: [c[1] for c in item[0]]
    as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), TEXT_SCORE, name)
    cap_re = re.compile(r"^(?:Fig\.?|Figure|Table|TABLE|FIG\.?)\s+[\dIVXLC]+[A-Za-z]?[.:]?\s+")
    out = []
    protected = []
    for item in boxes:
        if item[2] != "figure":
            out.append(item)
            continue
        r = rect(item)
        if r[2] - r[0] < 50 or r[3] - r[1] < 50:
            out.append(item)
            continue
        # Count vector paths inside this figure box; bail out early at 25.
        dcount = 0
        for dr in drawings:
            q = dr["rect"]
            if q.x0 >= r[0] - 2 and q.y0 >= r[1] - 2 and q.x1 <= r[2] + 2 and q.y1 <= r[3] + 2:
                dcount += 1
                if dcount >= 25:
                    break
        if dcount < 25:
            out.append(item)
            continue
        ls = [l for l in (lines or ()) if _inside(l, r, 0.1)]
        # Never freeze a box that swallowed a figure caption or full prose sentences.
        if ls and (any(cap_re.match(l[4].strip()) for l in ls)
                   or any(len(l[4]) > 65 for l in ls)
                   or (sum(len(l[4]) for l in ls) / len(ls)) > 32):
            out.append(item)
            continue
        protected.append(r)
        out.append(as_box(r, "isolate_formula"))
    # Pin rotated axis/colorbar labels sitting inside or just beside protected plots
    # so detector boxes that stop at the colorbar edge never drop vertical labels.
    if protected:
        for b in src.get_text("dict").get("blocks", ()):
            for ln in b.get("lines", ()):
                d = ln.get("dir", (1.0, 0.0))
                if abs(d[1]) <= 0.7:
                    continue
                txt = "".join(sp["text"] for sp in ln["spans"]).strip()
                if not txt or len(txt) > 40 or "arXiv:" in txt:
                    continue
                x0, y0, x1, y1 = ln["bbox"]
                if any(y1 > r[1] - 6 and y0 < r[3] + 6 and x1 > r[0] - 28 and x0 < r[2] + 28
                       for r in protected):
                    out.append(as_box((x0 - 1.0, y0 - 1.0, x1 + 1.0, y1 + 1.0), "isolate_formula"))
    return out


def _protect_inverted_badges(src, boxes, lines):
    """Keep short light-on-dark badges (e.g. 'Part I', 'Part II') isolated from adjacent titles."""
    dark_rects = []
    for dr in src.get_drawings():
        fill = dr.get("fill")
        if not fill:
            continue
        comps = fill[:3]
        if sum(comps) / len(comps) >= 0.25:
            continue
        r = dr["rect"]
        if 16.0 <= r.width <= 95.0 and 8.0 <= r.height <= 28.0:
            dark_rects.append(r)
    if not dark_rects:
        return boxes
    badges = []
    for block in src.get_text("dict").get("blocks", ()):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", ()):
            for sp in ln.get("spans", ()):
                txt = sp.get("text", "").strip()
                if not txt or len(txt) > 20:
                    continue
                c = int(sp.get("color", 0))
                if (((c >> 16) & 255) + ((c >> 8) & 255) + (c & 255)) / 3.0 <= 200.0:
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                for dr in dark_rects:
                    if dr.x0 - 1.0 <= cx <= dr.x1 + 1.0 and dr.y0 - 1.0 <= cy <= dr.y1 + 1.0:
                        badges.append((dr, (x0, y0, x1, y1), txt))
                        break
    if not badges:
        return boxes
    rect = lambda item: [c[1] for c in item[0]]
    as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), TEXT_SCORE, name)
    out = []
    seen_badge = set()
    for item in boxes:
        r = rect(item)
        name = item[2]
        if name not in TEXT_LABELS:
            out.append(item)
            continue
        hit = None
        for bi, (dr, sb, _txt) in enumerate(badges):
            scx, scy = (sb[0] + sb[2]) / 2.0, (sb[1] + sb[3]) / 2.0
            if r[0] - 2.0 <= scx <= r[2] + 2.0 and r[1] - 2.0 <= scy <= r[3] + 2.0:
                hit = (bi, dr, sb)
                break
        if hit is None:
            out.append(item)
            continue
        bi, dr, sb = hit
        seen_badge.add(bi)
        # Keep the dark badge isolated as-is so translated CJK never overflows onto white paper.
        out.append(as_box((max(r[0], dr.x0 - 0.5), max(r[1], dr.y0 - 0.5), min(r[2], dr.x1 + 0.5), min(r[3], dr.y1 + 0.5)), "isolate_formula"))
        # Preserve any sibling heading/text sitting strictly to the right of the dark badge.
        if r[2] > dr.x1 + 6.0:
            right_lines = [
                l for l in (lines or ())
                if l[0] >= dr.x1 - 1.0 and _inside(l, (dr.x1, r[1] - 2.0, r[2], r[3] + 2.0), 1.0)
            ]
            if right_lines:
                rx0 = min(l[0] for l in right_lines)
                ry0 = min(l[1] for l in right_lines)
                rx1 = max(l[2] for l in right_lines)
                ry1 = max(l[3] for l in right_lines)
                out.append(as_box((rx0, ry0, max(rx1, r[2]), ry1), name))
            else:
                out.append(as_box((dr.x1 + 2.0, r[1], r[2], r[3]), name))
    for bi, (dr, sb, _txt) in enumerate(badges):
        if bi not in seen_badge:
            out.append(as_box((dr.x0 - 0.5, dr.y0 - 0.5, dr.x1 + 0.5, dr.y1 + 0.5), "isolate_formula"))
    return out


def _trim_watermark_overlap(src, boxes, lines=None):
    """Prevent tall vertical margin `abandon` stamps from biting into adjacent prose first/last letters."""
    if not boxes:
        return boxes
    rect = lambda item: [c[1] for c in item[0]]
    as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), TEXT_SCORE, name)
    rot_rects = []
    for block in src.get_text("dict").get("blocks", ()):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", ()):
            d = ln.get("dir", (1.0, 0.0))
            if abs(d[1]) <= 0.7:
                continue
            txt = "".join(sp.get("text", "") for sp in ln.get("spans", ())).strip()
            if len(txt) >= 3:
                rot_rects.append(ln["bbox"])
    if not rot_rects:
        return boxes
    body_rects = [rect(b) for b in boxes if b[2] in ("plain text", "title", "paragraph", "text")]
    out = []
    for item in boxes:
        if item[2] != "abandon":
            out.append(item)
            continue
        r = list(rect(item))
        bw, bh = r[2] - r[0], r[3] - r[1]
        if bw <= 0 or bh < 2.5 * bw:
            out.append(item)
            continue
        has_rot = any(
            min(r[2], rr[2]) - max(r[0], rr[0]) > 2.0
            and min(r[3], rr[3]) - max(r[1], rr[1]) > 10.0
            for rr in rot_rects
        )
        if not has_rot:
            out.append(item)
            continue
        # Never shrink if it actually encloses a multi-word horizontal line.
        if lines and any(_inside(l, r, 0.2) and len(l[4].strip()) >= 8 for l in lines):
            out.append(item)
            continue
        changed = False
        rcx = (r[0] + r[2]) / 2.0
        for br in body_rects:
            if min(r[3], br[3]) <= max(r[1], br[1]):
                continue
            ox = min(r[2], br[2]) - max(r[0], br[0])
            if not (0.0 < ox <= 16.0):
                continue
            bcx = (br[0] + br[2]) / 2.0
            if rcx < bcx:
                new_x1 = min(r[2], br[0] - 0.5)
                if new_x1 < r[2]:
                    r[2] = new_x1
                    changed = True
            else:
                new_x0 = max(r[0], br[2] + 0.5)
                if new_x0 > r[0]:
                    r[0] = new_x0
                    changed = True
        if changed:
            if r[2] - r[0] >= 2.0:
                out.append(as_box(r, "abandon"))
        else:
            out.append(item)
    return out


def patch() -> None:
    from babeldoc import rust_layout_service as ls

    original = ls.project_result
    if getattr(original, "_definition_lists", False):
        return

    dump = os.environ.get("PDF_LAYOUT_DUMP")
    fixed_dump = os.environ.get("PDF_LAYOUT_FIXED_DUMP")

    header_cache = {}

    def project_result(page, layouts, pdf, index):
        index, mediabox, boxes = original(page, layouts, pdf, index)
        if dump:  # development aid: record what the layout model returned
            with open(dump, "a", encoding="utf-8") as f:
                f.write(json.dumps({"page": page.page_number, "boxes": [[[c[1] for c in b[0]], b[1], b[2]] for b in boxes]}) + "\n")
        try:
            key = id(pdf)
            if key not in header_cache:
                header_cache.clear()
                header_cache[key] = _doc_repeat_headers(pdf)
            src = pdf[page.page_number]
            plines = page_lines(src)
            boxes = correct(boxes, src.get_text("blocks"), plines, page_rules(src), page_glyphs(src),
                            code_lines(src), src.get_text("words"), bullet_marks(src), src.rect.height,
                            header_cache[key], page_vrules(src))
            if fixes.on("tablevalues"):
                boxes = stacked_headers(src, boxes, plines)
            boxes = _protect_vector_plots(src, boxes, plines)
            boxes = _protect_inverted_badges(src, boxes, plines)
            boxes = _trim_watermark_overlap(src, boxes, plines)
            if page.page_number == 0 and not src.rotation and fixes.on('headingbounds'):
                boxes = split_title_block(src, boxes)
            if fixes.on('legalindex'):
                import legal_pre_layout
                try:
                    boxes = legal_pre_layout.protect(src, boxes)
                except (RuntimeError, ValueError, TypeError, KeyError, IndexError):
                    pass
            if fixes.on('headingbounds'):
                import heading_bounds
                try:
                    boxes = heading_bounds.clean_boxes(src, boxes)
                    boxes = heading_bounds.add_missing(src, boxes)
                except (RuntimeError, ValueError, TypeError, KeyError, IndexError):
                    pass
            if fixes.on('prosebounds'):
                import prose_bounds
                try:
                    boxes = prose_bounds.clean_boxes(src, boxes)
                    boxes = _table_note_cells(src, boxes)
                except (RuntimeError, ValueError, TypeError, KeyError, IndexError):
                    pass
            if page.page_number == 0 and not src.rotation and fixes.on("headingbounds"):
                boxes = protect_author_grid(src, boxes, plines)
            if fixes.on("tablevalues"):
                boxes = _protect_dimension_labels(src, boxes, plines)
            if fixes.on("displaymath"):
                boxes = _inline_equation_references(boxes, plines)
            if fixed_dump:
                with open(fixed_dump, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"page": page.page_number, "boxes": [[[c[1] for c in b[0]], b[1], b[2]] for b in boxes]}) + "\n")
            # Short overbar strokes are drawings, not glyphs: say which
            # characters they cover so the engine keeps each variable whole.
            import overbars, script_join
            if fixes.on("overbars"):
                boxes = list(boxes) + overbars.formula_boxes(src)
            if fixes.on("scriptjoin"):
                boxes = list(boxes) + script_join.formula_boxes(src, boxes)
            if fixes.on("accents"):
                import accents
                boxes = list(boxes) + accents.formula_boxes(src)
            if fixes.on("displaymath"):
                import display_math
                boxes = display_math.protect(src, boxes)
                import formula_inline
                boxes = formula_inline.clean_boxes(src, boxes)
                import cid_hints
                boxes = cid_hints.clean_boxes(src, boxes)
        except Exception:  # never fail a page over a layout hint
            pass
        return index, mediabox, boxes

    project_result._definition_lists = True
    ls.project_result = project_result
