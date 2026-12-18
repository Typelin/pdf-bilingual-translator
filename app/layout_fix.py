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


def correct(boxes, blocks, lines=None, rules=None):
    """boxes: engine layout list of ((tag, x0), (tag, y0), (tag, x1), (tag, y1)), score, name."""
    rect = lambda item: [c[1] for c in item[0]]
    as_box = lambda b, name="plain text": (tuple((64, float(v)) for v in b), TEXT_SCORE, name)
    algorithms = algorithm_regions(lines, rules) if lines and rules else []
    if algorithms:
        regions = [a["box"] for a in algorithms]
        boxes = [b for b in boxes if b[2] == "abandon"
                 or not any(_covered(rect(b), r) or _inside(rect(b), r, 0.0) for r in regions)]
    out = _correct_lists(boxes, blocks, lines, rect, as_box)
    return out + [as_box(b, "isolate_formula" if keep else "plain text")
                  for a in algorithms for b, keep in a["boxes"]]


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


def patch() -> None:
    from babeldoc import rust_layout_service as ls

    original = ls.project_result
    if getattr(original, "_definition_lists", False):
        return

    dump = os.environ.get("PDF_LAYOUT_DUMP")

    def project_result(page, layouts, pdf, index):
        index, mediabox, boxes = original(page, layouts, pdf, index)
        if dump:  # development aid: record what the layout model returned
            with open(dump, "a", encoding="utf-8") as f:
                f.write(json.dumps({"page": page.page_number, "boxes": [[[c[1] for c in b[0]], b[1], b[2]] for b in boxes]}) + "\n")
        try:
            src = pdf[page.page_number]
            boxes = correct(boxes, src.get_text("blocks"), page_lines(src), page_rules(src))
        except Exception:  # never fail a page over a layout hint
            pass
        return index, mediabox, boxes

    project_result._definition_lists = True
    ls.project_result = project_result
