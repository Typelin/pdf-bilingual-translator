"""Generic constraint-based layout solver for ruled and booktabs tables.

Infers row bands and column boundaries strictly from source-page horizontal /
vertical rules and whitespace gutters shared by multi-column body rows. Never
references document titles, table labels, words, or fixed coordinates.

Repairs four classes of BabelDOC table defects in the output content stream:
  1. Single-line cell labels wrapped vertically onto 2+ lines and overflowing
     the row border when horizontal space exists inside the owning cell.
  2. Multi-line stacked cells (e.g. two-line headers or label + math unit)
     whose true glyph ink collides vertically or crosses horizontal rules.
  3. Single-line cells crossing cell rules or severely shrunk despite ample
     horizontal space in the owning cell.
  4. Centered multi-column spanning rows pushed off-center or nudged onto a rule.

Ambiguous tables/cells (rotated text, insufficient rule structure, or fits
requiring < 5.0pt font size) are left untouched and reported as unresolved.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import pymupdf

import glyph_keys

import text_order as _to


MIN_FONT_SIZE = 5.0
PAD_X = 1.0
PAD_Y = 0.9
STACK_GAP = 1.2


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0x3000 <= cp <= 0x303F
        or 0xFF00 <= cp <= 0xFFEF
    )


def _is_cjk_font(name: str) -> bool:
    return any(
        k in name
        for k in ("Source Han", "LXGW", "Noto Sans CJK", "Noto Serif CJK", "ZhBody", "ZhHeavy", "DFKai", "JhengHei", "PMing")
    )


def _glyph_ink_box(font: str, ch: str, ox: float, oy: float, sz: float, bb: tuple[float, float, float, float]):
    if _is_cjk_font(font) and ord(ch) > 0x2000:
        return (bb[0], oy - 0.80 * sz, bb[2], oy + 0.14 * sz)
    return (bb[0], bb[1], bb[2], bb[3])


@dataclass
class TableGrid:
    x0: float
    x1: float
    y0: float
    y1: float
    ys: list[float]
    xs: list[float]
    has_vrules: bool


def _cluster_values(vals: list[float], tol: float = 2.0) -> list[float]:
    if not vals:
        return []
    sv = sorted(vals)
    groups = [[sv[0]]]
    for v in sv[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def _extract_rules(page) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Return (hrules [(x0, x1, y)], vrules [(x, y0, y1)])."""
    hrs, vrs = [], []
    for dr in page.get_drawings():
        r = dr["rect"]
        if r.width >= 30.0 and r.height <= 2.5:
            hrs.append((r.x0, r.x1, 0.5 * (r.y0 + r.y1)))
        elif r.height >= 10.0 and r.width <= 2.5:
            vrs.append((0.5 * (r.x0 + r.x1), r.y0, r.y1))
    return hrs, vrs


def _source_tokens(page, rect: pymupdf.Rect) -> list[dict]:
    """Source text tokens inside rect grouped into tight word-like pieces."""
    tokens = []
    for blk in page.get_text("dict", clip=rect, flags=0).get("blocks", ()):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", ()):
            d = ln.get("dir", (1.0, 0.0))
            if abs(d[1]) > 0.05 or d[0] <= 0.0:
                continue
            cur = None
            for sp in ln.get("spans", ()):
                txt = sp.get("text", "")
                if not txt.strip():
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                sz = float(sp["size"])
                oy = float(sp["origin"][1])
                if (
                    cur is not None
                    and abs(oy - cur["oy"]) <= 2.5
                    and x0 - cur["x1"] <= 3.0
                    and x0 >= cur["x0"] - 1.0
                ):
                    cur["x1"] = max(cur["x1"], x1)
                    cur["y0"] = min(cur["y0"], y0)
                    cur["y1"] = max(cur["y1"], y1)
                    cur["sz"] = max(cur["sz"], sz)
                    cur["text"] += txt
                else:
                    if cur is not None:
                        tokens.append(cur)
                    cur = {
                        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                        "oy": oy, "sz": sz, "text": txt,
                    }
            if cur is not None:
                tokens.append(cur)
    return tokens


def _is_real_table(source_page, tx0: float, ty0: float, tx1: float, ty1: float, ys: list[float], xs: list[float], toks: list[dict]) -> bool:
    """Reject plot/chart grids and miniature embedded diagrams masquerading as tables."""
    n_rows = max(1, len(ys) - 1)
    n_cols = max(1, len(xs) - 1)
    avg_rh = (ty1 - ty0) / n_rows
    avg_cw = (tx1 - tx0) / n_cols
    if avg_rh < 8.5 or avg_cw < 14.0:
        return False
    if toks:
        sizes = sorted(t["sz"] for t in toks if t.get("sz", 0) > 0)
        if sizes and sizes[len(sizes) // 2] < 5.5 and avg_cw < 24.0:
            return False
    if len(ys) > 12:
        curves = 0
        for dr in source_page.get_drawings():
            r = dr["rect"]
            cx, cy = 0.5 * (r.x0 + r.x1), 0.5 * (r.y0 + r.y1)
            if not (tx0 <= cx <= tx1 and ty0 <= cy <= ty1):
                continue
            for it in dr.get("items", ()):
                if it[0] == "c":
                    curves += 1
                    break
                if it[0] == "l" and abs(it[1].x - it[2].x) > 1.5 and abs(it[1].y - it[2].y) > 1.5:
                    curves += 1
                    break
            if curves >= 3:
                return False
    return True


def ruled_lines(page):
    """Horizontal (x0, x1, y) and vertical (x, y0, y1) rules, pieces joined.

    Word draws the border of every cell on its own, so one printed rule is a
    row of short pieces with a small square at each crossing.
    """
    def join(pieces):
        out = []
        for at, lo, hi in sorted(pieces):
            near = [r for r in out if at - r[0] <= 0.8 and lo <= r[2] + 1.7 and hi >= r[1] - 1.7]
            if near:
                near[-1][1], near[-1][2] = min(near[-1][1], lo), max(near[-1][2], hi)
            else:
                out.append([at, lo, hi])
        return out

    flat, upright = [], []
    for dr in page.get_drawings():
        r = dr["rect"]
        if r.height <= 2.5 and r.width >= 4.0:
            flat.append((0.5 * (r.y0 + r.y1), r.x0, r.x1))
        elif r.width <= 2.5 and r.height >= 4.0:
            upright.append((0.5 * (r.x0 + r.x1), r.y0, r.y1))
    return [(lo, hi, y) for y, lo, hi in join(flat)], [(x, lo, hi) for x, lo, hi in join(upright)]


def infer_tables(source_page) -> list[TableGrid]:
    """Detect ruled and booktabs tables from source-page horizontal/vertical rules."""
    hrs, vrs = _extract_rules(source_page)
    if len(hrs) < 3:
        return []
    # Merge collinear horizontal rule segments at similar y.
    by_y: list[list[tuple[float, float, float]]] = []
    for seg in sorted(hrs, key=lambda h: (h[2], h[0])):
        if by_y and abs(seg[2] - by_y[-1][0][2]) <= 1.8:
            by_y[-1].append(seg)
        else:
            by_y.append([seg])
    merged_h: list[tuple[float, float, float]] = []
    for grp in by_y:
        grp.sort(key=lambda s: s[0])
        cx0, cx1, ys_acc = grp[0][0], grp[0][1], [grp[0][2]]
        for x0, x1, y in grp[1:]:
            if x0 <= cx1 + 4.0:
                cx1 = max(cx1, x1)
                ys_acc.append(y)
            else:
                if cx1 - cx0 >= 80.0:
                    merged_h.append((cx0, cx1, sum(ys_acc) / len(ys_acc)))
                cx0, cx1, ys_acc = x0, x1, [y]
        if cx1 - cx0 >= 80.0:
            merged_h.append((cx0, cx1, sum(ys_acc) / len(ys_acc)))
    # Group horizontal rules with matching (x0, x1) spans.
    span_groups: list[list[tuple[float, float, float]]] = []
    for h in sorted(merged_h, key=lambda s: (s[0], s[1], s[2])):
        placed = False
        for sg in span_groups:
            if abs(h[0] - sg[0][0]) <= 8.0 and abs(h[1] - sg[0][1]) <= 8.0:
                sg.append(h)
                placed = True
                break
        if not placed:
            span_groups.append([h])
    tables: list[TableGrid] = []
    ph = source_page.rect.height
    for sg in span_groups:
        ys = _cluster_values([s[2] for s in sg], tol=2.0)
        if len(ys) < 3:
            continue
        tx0 = min(s[0] for s in sg)
        tx1 = max(s[1] for s in sg)
        # Split stacked tables separated by large gaps (> 220pt) or intervening caption/prose bands.
        sub_ys = [ys[0]]
        chunks = []
        for y in ys[1:]:
            if _is_table_break_gap(source_page, tx0, tx1, sub_ys[-1], y, vrs):
                if len(sub_ys) >= 3:
                    chunks.append(sub_ys)
                sub_ys = [y]
            else:
                sub_ys.append(y)
        if len(sub_ys) >= 3:
            chunks.append(sub_ys)
        for cys in chunks:
            ty0, ty1 = cys[0], cys[-1]
            if ty1 - ty0 < 24.0 or ty1 - ty0 > 0.82 * ph:
                continue
            # Check vertical rules spanning this table height.
            tv = [v for v in vrs if tx0 - 4.0 <= v[0] <= tx1 + 4.0 and min(ty1, v[2]) - max(ty0, v[1]) >= 8.0]
            inner_xs: list[float] = []
            if tv:
                by_x: list[list[tuple[float, float, float]]] = []
                for seg in sorted(tv, key=lambda s: s[0]):
                    if by_x and seg[0] - by_x[-1][0][0] <= 2.0:
                        by_x[-1].append(seg)
                    else:
                        by_x.append([seg])
                for segs in by_x:
                    spans = sorted((max(ty0, s[1]), min(ty1, s[2])) for s in segs)
                    cov, lo, hi = 0.0, spans[0][0], spans[0][1]
                    for a, b in spans[1:]:
                        if a <= hi + 2.5:
                            hi = max(hi, b)
                        else:
                            cov += hi - lo
                            lo, hi = a, b
                    cov += hi - lo
                    if cov >= 0.55 * (ty1 - ty0):
                        inner_xs.append(sum(s[0] for s in segs) / len(segs))
            if inner_xs:
                coarse_xs = _cluster_values([tx0] + inner_xs + [tx1], tol=4.0)
                if len(coarse_xs) >= 3:
                    # Subdivide any wide vertical-rule span that holds multiple sub-columns
                    # (hybrid booktabs + group-divider tables).
                    final_xs = [coarse_xs[0]]
                    toks = _source_tokens(source_page, pymupdf.Rect(tx0 - 2.0, ty0 - 1.0, tx1 + 2.0, ty1 + 1.0))
                    for sx0, sx1 in zip(coarse_xs, coarse_xs[1:]):
                        span_w = sx1 - sx0
                        if span_w >= 45.0:
                            stoks = [t for t in toks if sx0 - 1.0 <= 0.5 * (t["x0"] + t["x1"]) <= sx1 + 1.0]
                            srows: list[list[dict]] = []
                            for t in sorted(stoks, key=lambda t: (t["oy"], t["x0"])):
                                if srows and abs(t["oy"] - srows[-1][0]["oy"]) <= 2.5:
                                    srows[-1].append(t)
                                else:
                                    srows.append([t])
                            multi = [r for r in srows if len(r) >= 2]
                            if len(multi) >= 2:
                                ivs = sorted(
                                    (t["x0"], t["x1"])
                                    for r in multi
                                    for t in r
                                    if (t["x1"] - t["x0"]) < 0.48 * span_w
                                )
                                if ivs:
                                    mx = [list(ivs[0])]
                                    for a, b in ivs[1:]:
                                        if a <= mx[-1][1] + 2.8:
                                            mx[-1][1] = max(mx[-1][1], b)
                                        else:
                                            mx.append([a, b])
                                    if 2 <= len(mx) <= 16:
                                        for k in range(len(mx) - 1):
                                            final_xs.append(0.5 * (mx[k][1] + mx[k + 1][0]))
                        final_xs.append(sx1)
                    if _is_real_table(source_page, tx0, ty0, tx1, ty1, cys, final_xs, toks):
                        tables.append(TableGrid(tx0, tx1, ty0, ty1, cys, final_xs, has_vrules=True))
                continue
            # Booktabs / unruled-column inference from shared vertical whitespace gutters.
            toks = _source_tokens(source_page, pymupdf.Rect(tx0 - 2.0, ty0 - 1.0, tx1 + 2.0, ty1 + 1.0))
            if len(toks) < 10:
                continue
            # Group into horizontal source rows and keep only multi-column rows (>= 3 tokens)
            # so merged spanning rows (e.g. notes/descriptions) never erase real column gaps.
            rows: list[list[dict]] = []
            for t in sorted(toks, key=lambda t: (t["oy"], t["x0"])):
                if rows and abs(t["oy"] - rows[-1][0]["oy"]) <= 2.5:
                    rows[-1].append(t)
                else:
                    rows.append([t])
            multi_rows = [r for r in rows if len(r) >= 3]
            if len(multi_rows) < 2:
                continue
            # Build X-projection intervals across multi-column rows, skipping tokens that
            # clearly bridge >= 2 typical narrow columns (wide multi-word spans).
            tw = tx1 - tx0
            intervals = sorted(
                (t["x0"], t["x1"])
                for r in multi_rows
                for t in r
                if (t["x1"] - t["x0"]) < 0.35 * tw
            )
            if not intervals:
                continue
            merged_x = [list(intervals[0])]
            for a, b in intervals[1:]:
                if a <= merged_x[-1][1] + 2.8:
                    merged_x[-1][1] = max(merged_x[-1][1], b)
                else:
                    merged_x.append([a, b])
            if len(merged_x) < 3 or len(merged_x) > 20:
                continue
            xs = [tx0] + [0.5 * (merged_x[i][1] + merged_x[i + 1][0]) for i in range(len(merged_x) - 1)] + [tx1]
            if _is_real_table(source_page, tx0, ty0, tx1, ty1, cys, xs, toks):
                tables.append(TableGrid(tx0, tx1, ty0, ty1, cys, xs, has_vrules=False))
    return tables


_TABLE_BREAK_CAPTION_RE = re.compile(
    r"^\s*(?:Table|TABLE|Tab\.|Figure|Fig\.|FIG\.|Algorithm|Procedure|表|圖)\s*(?:\d+|[IVX]+)\s*[:.]\s*\S"
)


def _is_table_break_gap(
    source_page,
    tx0: float,
    tx1: float,
    y_prev: float,
    y_next: float,
    vrs: list[tuple[float, float, float]],
) -> bool:
    """Return True when two same-width rule groups are separate stacked tables."""
    gap = y_next - y_prev
    if gap > 220.0:
        return True
    if gap < 28.0:
        return False
    # Never split across vertical rules that bridge the gap (ruled grid table).
    if vrs:
        bridge = [
            v for v in vrs
            if tx0 - 4.0 <= v[0] <= tx1 + 4.0
            and min(y_next, v[2]) - max(y_prev, v[1]) >= 0.5 * gap
        ]
        if bridge:
            return False
    clip = pymupdf.Rect(tx0 - 4.0, y_prev + 2.0, tx1 + 4.0, y_next - 2.0)
    span_w = max(1.0, tx1 - tx0)
    prose_lines = 0
    for blk in source_page.get_text("dict", clip=clip).get("blocks", ()):
        for ln in blk.get("lines", ()):
            txt = "".join(sp.get("text", "") for sp in ln.get("spans", ())).strip()
            if not txt:
                continue
            if _TABLE_BREAK_CAPTION_RE.match(txt):
                return True
            bb = ln.get("bbox", (0.0, 0.0, 0.0, 0.0))
            if (bb[2] - bb[0]) >= 0.72 * span_w:
                prose_lines += 1
    return prose_lines >= 2


def _split_merged_header_tokens(glyphs: list[dict], expected_k: int) -> list[list[dict]] | None:
    """Split a merged header glyph run into exactly expected_k logical column labels.

    Splits first on explicit whitespace and visible inter-word gaps, then (only if
    fewer than expected_k segments were produced) splits immediately after a
    balanced closing parenthesis followed by a new word/symbol. Returns None when
    the resulting count does not match expected_k so ambiguous headers stay untouched.
    """
    ordered = sorted(glyphs, key=lambda g: (g["x0"], g["oy"]))
    segs: list[list[dict]] = []
    cur: list[dict] = []
    for g in ordered:
        ch = g["ch"]
        if ch.isspace():
            if cur:
                segs.append(cur)
                cur = []
            continue
        if cur:
            prev = cur[-1]
            # Keep superscripts/subscripts and tightly kerned ASCII ligature tails
            # (e.g. `fi` + `n` in `E_fin`) attached to their parent label.
            same_script = (
                (g["size"] <= 0.80 * prev["size"] or prev["size"] <= 0.80 * g["size"])
                and g["x0"] - prev["x1"] <= 0.45 * max(g["size"], prev["size"])
            )
            same_ascii_sub = (
                prev["ch"].isascii() and prev["ch"].isalpha()
                and g["ch"].isascii() and g["ch"].isalpha()
                and g["x0"] - prev["x1"] <= 0.45 * max(g["size"], prev["size"])
            )
            gap = g["x0"] - prev["x1"]
            if not same_script and not same_ascii_sub and gap > 0.14 * max(g["size"], prev["size"]):
                segs.append(cur)
                cur = []
        cur.append(g)
    if cur:
        segs.append(cur)
    if len(segs) == expected_k:
        return segs
    if len(segs) < expected_k:
        refined: list[list[dict]] = []
        for seg in segs:
            depth = 0
            part: list[dict] = []
            for idx, g in enumerate(seg):
                ch = g["ch"]
                part.append(g)
                if ch in ("(", "（"):
                    depth += 1
                elif ch in (")", "）") and depth > 0:
                    depth -= 1
                    if depth == 0 and idx + 1 < len(seg):
                        nxt = seg[idx + 1]["ch"]
                        if nxt not in (")", "）", ",", "，", ".", "。", ":", "：", ";", "；"):
                            refined.append(part)
                            part = []
            if part:
                refined.append(part)
        if len(refined) == expected_k:
            return refined
    return None


def _split_merged_header_by_slots(
    glyphs: list[dict], columns: list[int], xs: list[float]
) -> list[list[dict]] | None:
    """Keep a balanced unit intact; only accept parallel short CJK labels.

    Reject mixed math and compound headers instead of guessing cuts from
    relative column widths. Preserve an optional standalone acronym.
    """
    import re
    ordered = sorted((g for g in glyphs if not g['ch'].isspace()), key=lambda g: (g['x0'], g['oy']))
    if len(columns) < 3 or columns[0] < 0 or columns[-1] + 1 >= len(xs):
        return None
    text = ''.join(g['ch'] for g in ordered)
    match = re.fullmatch(r'([一-鿿]+(?:（[^（）()]+）|\([^（）()]+\)))([一-鿿]+)([A-Z]{2,6})?', text)
    if not match or len(text) != len(ordered):
        return None
    n = len(columns) - 1 - int(bool(match[3]))
    if n < 2 or len(match[2]) != 2 * n:
        return None
    labels = ordered[match.start(2):match.end(2)]
    if any(abs(g['oy'] - labels[0]['oy']) > .15 * g['size'] for g in labels):
        return None
    parts = [ordered[:match.end(1)]]
    for i, c in enumerate(columns[1:n+1]):
        pair = labels[2*i:2*i+2]
        if pair[-1]['x1'] - pair[0]['x0'] > xs[c+1] - xs[c]:
            return None
        parts.append(pair)
    if match[3]:
        parts.append(ordered[match.start(3):])
    return parts


def _match_header_anchors(vis, source_labels):
    """Preserve exact source labels around a single translated unit label.

    A method or formula can contain its own spaces. Do not infer a new
    boundary inside it if both ends match and the middle is one unit.
    """
    text = ''.join(g['ch'] for g in vis)
    if len(text) != len(vis) or len(source_labels) < 3:
        return None
    labels = [''.join(label.split()) for label in source_labels]
    if not all(labels):
        return None
    units = [i for i, label in enumerate(labels) if re.fullmatch(r'[^()（）]+\([a-zA-Zµμ]+\)', label)]
    if len(units) != 1 or units[0] >= len(labels) - 2:
        return None
    i = units[0]
    prefix, suffix = ''.join(labels[:i]), ''.join(labels[i+1:])
    if not text.startswith(prefix) or not text.endswith(suffix):
        return None
    middle = text[len(prefix):-len(suffix)]
    if not re.fullmatch(r'[一-鿿]+(?:（[^()（）]+）|\([^()（）]+\))', middle):
        return None
    labels[i] = middle
    parts, start = [], 0
    for label in labels:
        parts.append(vis[start:start + len(label)])
        start += len(label)
    return parts


def _repair_merged_booktabs_headers(
    tbl: TableGrid,
    r_idx: int,
    ry0: float,
    ry1: float,
    r_src: list[dict],
    src_toks: list[dict],
    r_tgt: list[dict],
    used_tgt_ids: set[int],
    transforms: list[dict],
    unresolved: list[dict],
) -> None:
    """Re-align horizontally merged/shifted header labels in unruled multi-column tables."""
    if tbl.has_vrules or r_idx != 0 or (ry1 - ry0) > 24.0:
        return
    n_cols = len(tbl.xs) - 1
    if n_cols < 3:
        return
    # Merge source header tokens inside each column into one logical header box.
    src_by_col: dict[int, list[dict]] = {}
    for t in r_src:
        c = _col_index(tbl.xs, 0.5 * (t["x0"] + t["x1"]))
        src_by_col.setdefault(c, []).append(t)
    if len(src_by_col) < 3:
        return
    src_hdr: dict[int, dict] = {}
    for c, ts in src_by_col.items():
        hx0 = min(t["x0"] for t in ts)
        hx1 = max(t["x1"] for t in ts)
        hy0 = min(t["y0"] for t in ts)
        hy1 = max(t["y1"] for t in ts)
        base_t = max(ts, key=lambda t: t["sz"])
        src_hdr[c] = {
            "x0": hx0, "x1": hx1, "cx": 0.5 * (hx0 + hx1),
            "y0": hy0, "y1": hy1, "oy": base_t["oy"], "sz": base_t["sz"],
            "w": hx1 - hx0,
        }
    # Measure data-column extents below the header row to infer true alignment.
    data_ext: dict[int, tuple[float, float, float, str]] = {}
    body_toks = [t for t in src_toks if 0.5 * (t["y0"] + t["y1"]) > ry1 + 0.5]
    for c, sh in src_hdr.items():
        dt = [t for t in body_toks if _col_index(tbl.xs, 0.5 * (t["x0"] + t["x1"])) == c]
        if not dt:
            data_ext[c] = (sh["x0"], sh["x1"], sh["cx"], "center")
            continue
        dx0 = min(t["x0"] for t in dt)
        dx1 = max(t["x1"] for t in dt)
        dcx = 0.5 * (dx0 + dx1)
        if abs(sh["x1"] - dx1) <= 2.5 and abs(sh["x0"] - dx0) > 2.5:
            align = "right"
        elif abs(sh["cx"] - dcx) <= 3.0:
            align = "center"
        elif abs(sh["x0"] - dx0) <= 2.5:
            align = "left"
        else:
            align = "center"
        data_ext[c] = (dx0, dx1, dcx, align)

    # Collect unused target header glyphs and group into horizontally connected runs.
    hdr_tgt = [
        g for g in r_tgt
        if id(g) not in used_tgt_ids and ry0 - 1.5 <= 0.5 * (g["y0"] + g["y1"]) <= ry1 + 1.2
    ]
    if len(hdr_tgt) < 2:
        return
    # Keep scripts attached to their parent baseline line.
    ordered = sorted(hdr_tgt, key=lambda g: (g["x0"], g["oy"]))
    runs: list[list[dict]] = []
    for g in ordered:
        if not runs:
            runs.append([g])
            continue
        prev = runs[-1][-1]
        em = max(g["size"], prev["size"], 5.0)
        dy = abs(g["oy"] - prev["oy"])
        if g["x0"] - prev["x1"] <= 0.85 * em and dy <= 0.9 * em:
            runs[-1].append(g)
        else:
            runs.append([g])

    sorted_cols = sorted(src_hdr)
    for run in runs:
        vis = [g for g in run if not g["ch"].isspace()]
        if len(vis) < 2:
            continue
        gx0 = min(g["x0"] for g in vis)
        gx1 = max(g["x1"] for g in vis)
        # Find the first column whose source header starts near the left of this run.
        c_start = None
        best_dist = 1e9
        for c in sorted_cols:
            sh = src_hdr[c]
            cw = max(sh["w"], tbl.xs[c + 1] - tbl.xs[c])
            dist = abs(gx0 - sh["x0"])
            if dist <= max(8.0, 0.45 * cw) and dist < best_dist:
                c_start = c
                best_dist = dist
        if c_start is None:
            continue
        run_ids = {id(g) for g in run}
        other_vis = [g for g in hdr_tgt if id(g) not in run_ids and not g["ch"].isspace()]
        # Extend rightward across contiguous source-header columns owned by this run:
        # either overlapping the run's span or left empty by a leftward collapse.
        start_pos = sorted_cols.index(c_start)
        cols = [c_start]
        for c in sorted_cols[start_pos + 1:]:
            sh = src_hdr[c]
            overlaps = min(gx1, sh["x1"]) > max(gx0, sh["x0"]) - 2.0
            has_other = any(
                sh["x0"] - 2.0 <= 0.5 * (g["x0"] + g["x1"]) <= sh["x1"] + 2.0
                for g in other_vis
            )
            if has_other:
                break
            if overlaps or gx1 > src_hdr[cols[-1]]["x0"]:
                cols.append(c)
            else:
                break
        if len(cols) < 2:
            continue
        labels = [''.join(t['text'] for t in sorted(src_by_col[c], key=lambda t: t['x0'])) for c in cols]
        segs = _match_header_anchors(vis, labels) or _split_merged_header_tokens(run, len(cols))
        if segs is None:
            segs = _split_merged_header_by_slots(run, cols, tbl.xs)
        if segs is None:
            if any(
                not any(
                    src_hdr[c]["x0"] - 2.0 <= 0.5 * (g["x0"] + g["x1"]) <= src_hdr[c]["x1"] + 2.0
                    for g in other_vis + vis
                )
                for c in cols
            ):
                unresolved.append({
                    "table": (round(tbl.x0, 1), round(tbl.y0, 1), round(tbl.x1, 1), round(tbl.y1, 1)),
                    "cell": (r_idx, cols[0]),
                    "reason": "merged_header_token_count_mismatch",
                    "cols": cols,
                })
            continue
        # Compute safe non-overlapping horizontal slot bounds for each column in cols.
        raw_bounds: list[tuple[float, float]] = []
        for c in cols:
            sh = src_hdr[c]
            dx0, dx1, _dcx, _al = data_ext[c]
            raw_bounds.append((min(sh["x0"], dx0), max(sh["x1"], dx1)))
        slot_bounds: list[list[float]] = [[b[0], b[1]] for b in raw_bounds]
        # Clamp outer left/right against table borders and neighboring uninvolved headers/tokens.
        left_lim = tbl.x0
        prev_idx = start_pos - 1
        if prev_idx >= 0:
            left_lim = max(left_lim, src_hdr[sorted_cols[prev_idx]]["x1"] + 1.5)
        for g in other_vis:
            if g["x1"] <= gx0 + 1.0:
                left_lim = max(left_lim, g["x1"] + 1.5)
        right_lim = tbl.x1
        next_pos = start_pos + len(cols)
        if next_pos < len(sorted_cols):
            right_lim = min(right_lim, src_hdr[sorted_cols[next_pos]]["x0"] - 1.5)
        for g in other_vis:
            if g["x0"] >= gx1 - 1.0:
                right_lim = min(right_lim, g["x0"] - 1.5)
        # Split adjacent interior gutters symmetrically with clearance >= 1.6pt.
        slot_bounds[0][0] = max(left_lim, slot_bounds[0][0] - 2.0)
        slot_bounds[-1][1] = min(right_lim, slot_bounds[-1][1] + 2.0)
        for i in range(len(cols) - 1):
            c_l, c_r = cols[i], cols[i + 1]
            sh_l, sh_r = src_hdr[c_l], src_hdr[c_r]
            mid = 0.5 * (slot_bounds[i][1] + slot_bounds[i + 1][0])
            if slot_bounds[i][1] >= slot_bounds[i + 1][0] - 1.0:
                mid = 0.5 * (sh_l["x1"] + sh_r["x0"])
            slot_bounds[i][1] = mid - 0.8
            slot_bounds[i + 1][0] = mid + 0.8
        # Check if any segment is actually shifted/misaligned or overflows its slot.
        needs_fix = False
        for seg, c, (sx0, sx1) in zip(segs, cols, slot_bounds):
            tx0 = min(g["x0"] for g in seg)
            tx1 = max(g["x1"] for g in seg)
            tcx = 0.5 * (tx0 + tx1)
            sh = src_hdr[c]
            if abs(tcx - sh["cx"]) >= 3.0 or tx0 < sx0 - 0.5 or tx1 > sx1 + 0.5:
                needs_fix = True
                break
        if not needs_fix:
            continue
        # Borrow slack only between adjacent segments when a label exceeds its slot.
        tok_widths = [max(g["x1"] for g in seg) - min(g["x0"] for g in seg) for seg in segs]
        for i in range(len(cols)):
            avail = slot_bounds[i][1] - slot_bounds[i][0]
            if tok_widths[i] <= avail:
                continue
            deficit = tok_widths[i] - avail
            if i == 0 and slot_bounds[0][0] - left_lim > 0.2:
                take = min(deficit, slot_bounds[0][0] - left_lim)
                slot_bounds[0][0] -= take
                deficit -= take
            elif i > 0:
                prev_slack = (slot_bounds[i - 1][1] - slot_bounds[i - 1][0]) - tok_widths[i - 1]
                if prev_slack > 1.0:
                    take = min(deficit, prev_slack - 0.6)
                    slot_bounds[i - 1][1] -= take
                    slot_bounds[i][0] -= take
                    deficit -= take
            if deficit > 0.1 and i + 1 < len(cols):
                next_slack = (slot_bounds[i + 1][1] - slot_bounds[i + 1][0]) - tok_widths[i + 1]
                if next_slack > 1.0:
                    take = min(deficit, next_slack - 0.6)
                    slot_bounds[i][1] += take
                    slot_bounds[i + 1][0] += take
                    deficit -= take
            if deficit > 0.1 and i == len(cols) - 1 and right_lim - slot_bounds[-1][1] > 0.2:
                take = min(deficit, right_lim - slot_bounds[-1][1])
                slot_bounds[-1][1] += take
        # Build per-glyph transforms preserving internal script geometry.
        staged: list[tuple[list[dict], dict, set]] = []
        failed = False
        for seg, c, (sx0, sx1) in zip(segs, cols, slot_bounds):
            avail = max(1.0, sx1 - sx0)
            tx0 = min(g["x0"] for g in seg)
            tx1 = max(g["x1"] for g in seg)
            tw = max(0.1, tx1 - tx0)
            scale = min(1.0, avail / tw)
            base_sz = max(g["size"] for g in seg)
            if scale < 0.99 and (base_sz * scale < MIN_FONT_SIZE or scale < 0.78):
                failed = True
                break
            sw = tw * scale
            sh = src_hdr[c]
            _dx0, _dx1, _dcx, align = data_ext[c]
            if align == "right":
                nx0 = sh["x1"] - sw
            elif align == "left":
                nx0 = sh["x0"]
            else:
                nx0 = sh["cx"] - 0.5 * sw
            nx0 = max(sx0, min(sx1 - sw, nx0))
            base_g = max(seg, key=lambda g: g["size"])
            base_oy = base_g["oy"]
            sy0 = min(g["y0"] for g in seg)
            sy1 = max(g["y1"] for g in seg)
            ny0 = base_oy + (sy0 - base_oy) * scale
            ny1 = base_oy + (sy1 - base_oy) * scale
            dy_shift = 0.0
            if ny0 < ry0 + PAD_Y:
                dy_shift = (ry0 + PAD_Y) - ny0
            elif ny1 > ry1 - PAD_Y:
                dy_shift = (ry1 - PAD_Y) - ny1
            per = {}
            pts = set()
            for g in seg:
                key = (round(g["ox"], 1), round(g["oy"], 1))
                pts.add(key)
                per[key] = (
                    nx0 + (g["ox"] - tx0) * scale,
                    base_oy + (g["oy"] - base_oy) * scale + dy_shift,
                    g["size"] * scale,
                )
            staged.append((seg, per, pts))
        if failed:
            unresolved.append({
                "table": (round(tbl.x0, 1), round(tbl.y0, 1), round(tbl.x1, 1), round(tbl.y1, 1)),
                "cell": (r_idx, cols[0]),
                "reason": "merged_header_below_min_size",
                "cols": cols,
            })
            continue
        for seg, per, pts in staged:
            transforms.append({"match_pts": frozenset(pts), "per_glyph": per})
            for g in seg:
                used_tgt_ids.add(id(g))
        # Mark any whitespace glyphs that belonged solely to this merged run as consumed.
        for g in run:
            if g["ch"].isspace():
                used_tgt_ids.add(id(g))


def _col_index(xs: list[float], cx: float) -> int:
    for i in range(len(xs) - 1):
        if xs[i] <= cx <= xs[i + 1]:
            return i
    return 0 if cx < xs[0] else len(xs) - 2


def _col_span(xs: list[float], x0: float, x1: float) -> tuple[int, int]:
    c0 = _col_index(xs, x0 + 0.5)
    c1 = _col_index(xs, max(x0 + 0.5, x1 - 0.5))
    return c0, max(c0, c1)


def _target_glyphs(page) -> list[dict]:
    out = []
    for sp in page.get_texttrace():
        if sp.get("type") == 3 or sp.get("wmode", 0) != 0:
            continue
        if tuple(round(v, 2) for v in sp.get("dir", (1.0, 0.0))) != (1.0, 0.0):
            continue
        sz = float(sp.get("size") or 0.0)
        if sz <= 0.0:
            continue
        font = sp.get("font") or ""
        for code, gid, (ox, oy), bb in sp.get("chars", ()):
            if code < 0 or code > 0x10FFFF:
                continue
            ch = chr(code)
            if not ch.strip():
                continue
            ix0, iy0, ix1, iy1 = _glyph_ink_box(font, ch, ox, oy, sz, bb)
            out.append({
                "ch": ch, "code": code, "gid": gid, "font": font, "size": sz,
                "ox": ox, "oy": oy,
                "x0": ix0, "y0": iy0, "x1": ix1, "y1": iy1,
                "bb": bb,
            })
    return out


def _group_cell_lines(gs: list[dict]) -> list[dict]:
    """Group glyphs within one cell into horizontal baseline lines.

    Keeps small raised/lowered scripts (e.g. exponent `6` in `×10^6`) attached
    to their parent line instead of splitting them into a separate stacked row.
    """
    if not gs:
        return []
    base_sz = max(g["size"] for g in gs)
    lines: list[list[dict]] = []
    # Pass 1: group full-size (and same-baseline) glyphs.
    # Only treat small non-CJK glyphs as scripts when they are actually shifted
    # vertically from the baseline (e.g. exponent `6` in `×10^6`, subscript `fin`).
    scripts: list[dict] = []
    for g in sorted(gs, key=lambda g: (g["oy"], g["ox"])):
        on_existing_base = any(
            abs(g["oy"] - (sum(x["oy"] for x in ln) / len(ln))) <= 0.12 * base_sz
            for ln in lines
        )
        if g["size"] <= 0.78 * base_sz and not _is_cjk(g["ch"]) and not on_existing_base:
            scripts.append(g)
            continue
        placed = False
        for ln in reversed(lines):
            ref = ln[0]
            tail_g = max(ln, key=lambda x: x["x1"])
            ref_y = sum(x["oy"] for x in ln) / len(ln)
            lx1 = tail_g["x1"]
            same_base = abs(g["oy"] - ref_y) <= max(1.4, 0.25 * max(g["size"], ref["size"]))
            # Keep tightly adjacent Latin/digit glyphs together even when BabelDOC nudges
            # a baseline by ~1.8pt inside a compact cell (e.g. `b` + `g=-6`).
            # Match against the nearest non-CJK peer on the line rather than only the rightmost
            # glyph (since CJK text like `至` after `b=0` may be sorted earlier by oy).
            abut_latin = (
                not _is_cjk(g["ch"])
                and any(
                    not _is_cjk(peer["ch"])
                    and abs(g["oy"] - peer["oy"]) <= max(3.2, 0.62 * max(g["size"], peer["size"]))
                    and -0.6 * max(g["size"], peer["size"]) <= g["x0"] - peer["x1"] <= 0.35 * max(g["size"], peer["size"])
                    for peer in ln
                )
            )
            abut_sym_tail = (
                g["ch"] in ("−", "-", "+", "=", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9")
                and abs(g["oy"] - ref_y) <= max(2.2, 0.38 * max(g["size"], ref["size"]))
                and -0.2 * max(g["size"], ref["size"]) <= g["x0"] - lx1 <= 0.9 * max(g["size"], ref["size"])
            )
            if same_base or abut_latin or abut_sym_tail:
                ln.append(g)
                placed = True
                break
        if not placed:
            lines.append([g])
    # Pass 2: attach small non-CJK scripts to the baseline they abut (prefer
    # tight horizontal attachment right after `lx1`, then vertical proximity).
    for g in sorted(scripts, key=lambda g: (g["oy"], g["ox"])):
        best = None
        for ln in lines:
            ref_oy = sum(x["oy"] for x in ln) / len(ln)
            ref_sz = max(x["size"] for x in ln)
            lx0, lx1 = min(x["x0"] for x in ln), max(x["x1"] for x in ln)
            if (
                abs(g["oy"] - ref_oy) <= 0.72 * ref_sz
                and g["x0"] >= lx0 - 1.5
                and g["x0"] <= lx1 + 0.8 * ref_sz
            ):
                abut = abs(g["x0"] - lx1)
                non_cjk_bonus = 0.0 if not any(_is_cjk(x["ch"]) for x in ln) else 10.0
                score = (non_cjk_bonus + abut, abs(g["oy"] - ref_oy))
                if best is None or score < best[0]:
                    best = (score, ln)
        if best is not None:
            best[1].append(g)
        else:
            placed = False
            for ln in reversed(lines):
                ref = ln[0]
                if abs(g["oy"] - ref["oy"]) <= max(1.4, 0.25 * max(g["size"], ref["size"])):
                    ln.append(g)
                    placed = True
                    break
            if not placed:
                lines.append([g])
    out = []
    for ln in sorted(lines, key=lambda l: sum(g["oy"] for g in l) / len(l)):
        ln.sort(key=lambda g: g["ox"])
        full = [g for g in ln if g["size"] > 0.78 * base_sz or _is_cjk(g["ch"])] or ln
        sz = max(g["size"] for g in full)
        out.append({
            "glyphs": ln,
            "x0": min(g["x0"] for g in ln),
            "y0": min(g["y0"] for g in ln),
            "x1": max(g["x1"] for g in ln),
            "y1": max(g["y1"] for g in ln),
            "oy": sum(g["oy"] for g in full) / len(full),
            "sz": sz,
            "cjk": any(_is_cjk(g["ch"]) for g in ln),
            "text": "".join(g["ch"] for g in ln),
        })
    return out


def _section_band(tbl, tokens, glyphs):
    """Handle a centered section name followed by left stubs and fixed scores.

    A horizontal rule encloses several *rows*, not a stack of cells. Return
    None for ordinary bands, {} to protect an ambiguous section from column
    reflow. Only move labels when the complete numeric suffixes are intact in
    paint order and still in their source slots. Never re-typeset the scores.
    """
    rows = []
    for t in sorted(tokens, key=lambda t: (t['oy'], t['x0'])):
        if not rows or t['oy'] - rows[-1][0]['oy'] > 2.5:
            rows.append([])
        rows[-1].append(t)
    if len(rows) < 2 or len(rows[0]) != 1:
        return None
    title = rows[0][0]
    mid = (tbl.x0 + tbl.x1) / 2
    em = title['sz']
    if abs((title['x0'] + title['x1']) / 2 - mid) > .5 * em or title['x0'] < tbl.x0 + em:
        return None
    for row in rows[1:]:
        if (len(row) < 3 or abs(row[0]['x0'] - tbl.x0) > em or row[1]['x0'] < mid
                or not all(re.fullmatch(r'[+−-]?\d+(?:\.\d+)?|[−—-]', t['text']) for t in row[1:])
                or not any(t['text'][0].isdigit() for t in row[1:])):
            return None
    # Find each score row by an exact sequence at its original baseline.
    # Paint-order boundaries retain wrapped label fragments on their own side.
    gs = [g for g in glyphs if g['ch'].strip()]
    labels = []
    cursor = 0
    for row in rows[1:]:
        scores = ''.join(t['text'] for t in row[1:])
        hits = [i for i in range(cursor, len(gs) - len(scores) + 1)
                if abs(gs[i]['ox'] - row[1]['x0']) < 1.0
                and abs(gs[i]['oy'] - row[1]['oy']) < 1.0
                and ''.join(g['ch'] for g in gs[i:i+len(scores)]) == scores]
        if len(hits) != 1:
            return {}
        end = hits[0]
        labels.append(gs[cursor:end])
        cursor = end
        for score in row[1:]:
            if abs(gs[cursor]['ox'] - score['x0']) >= 1.0 or abs(gs[cursor]['oy'] - score['oy']) >= 1.0:
                return {}
            cursor += len(score['text'])
    if cursor != len(gs):
        return {}
    cut = next((i for i,g in enumerate(labels[0]) if g['ox'] < tbl.x0 + em), 0)
    if not cut:
        return {}
    head, labels[0] = labels[0][:cut], labels[0][cut:]
    if abs(head[0]['oy'] - title['oy']) > .6 * em or not any(_is_cjk(g['ch']) for g in head):
        return {}
    per = {}
    def put(g, x, y, size):
        if max(abs(x-g['ox']), abs(y-g['oy']), abs(size-g['size'])) > .05:
            per[round(g['ox'], 1), round(g['oy'], 1)] = (x, y, size)

    if all(_is_cjk(g['ch']) for g in head):
        if len(head) * em > tbl.x1 - tbl.x0 - 2:
            return {}
        for i, g in enumerate(head):
            put(g, mid + (i - len(head)/2) * em, title['oy'], em)
    else:
        width = head[-1]['x1'] - head[0]['x0']
        if not 0 < width < tbl.x1 - tbl.x0 or any(abs(g['oy'] - head[0]['oy']) > 1 for g in head):
            return {}
        for g in head:
            put(g, mid - width / 2 + g['ox'] - head[0]['x0'], title['oy'], g['size'])
    for row, label in zip(rows[1:], labels):
        stub = row[0]
        if not label or abs(label[0]['ox'] - stub['x0']) > em:
            return {}
        if any(g['ox'] < prev['ox'] - .5 for prev, g in zip(label, label[1:])):
            return {}
        width = max(g['x1'] for g in label) - label[0]['ox']
        if width <= 0 or any(abs(g['oy'] - stub['oy']) > em for g in label):
            return {}
        size = max(g['size'] for g in label)
        # Full-width punctuation can consume the apparent inter-word gap.
        # Reserve one em before the first score for independent extraction.
        scale = min(stub['sz'] / size, (row[1]['x0'] - stub['x0'] - em) / width)
        if scale * size < MIN_FONT_SIZE:
            return {}
        base = next(g['oy'] for g in label if g['size'] == size)
        for g in label:
            dy = g['oy'] - base if g['size'] < .78 * size else 0
            put(g, stub['x0'] + scale * (g['ox'] - label[0]['ox']), stub['oy'] + scale * dy, scale * g['size'])
    return per


def _glyph_transforms_for_table(src_page, tgt_page) -> tuple[list[tuple], list[dict]]:
    """Return (transforms, unresolved) for all detected tables on the page.

    Each transform is a dict:
        {"match_pts": frozenset((round(ox,1), round(oy,1))), "scale": s,
         "per_glyph": {(round(ox,1), round(oy,1)): (new_ox, new_oy, new_sz)}}
    """
    tables = infer_tables(src_page)
    if not tables:
        return [], []
    tgt_all = _target_glyphs(tgt_page)
    if not tgt_all:
        return [], []
    transforms: list[dict] = []
    unresolved: list[dict] = []

    for tbl in tables:
        # Check whether there is real source text directly beneath ty1 (caption/footnote).
        below_src = _source_tokens(
            src_page,
            pymupdf.Rect(tbl.x0 - 4.0, tbl.y1 + 0.5, tbl.x1 + 4.0, tbl.y1 + 16.0),
        )
        bottom_ext = 0.0 if below_src else 14.0
        # Source tokens inside each row band.
        src_toks = _source_tokens(src_page, pymupdf.Rect(tbl.x0 - 3.0, tbl.y0 - 2.0, tbl.x1 + 3.0, tbl.y1 + 2.0))
        if not src_toks:
            continue
        # Target glyphs inside this table (plus safe bottom extension if no caption/footnote below).
        tbl_tgt = [
            g for g in tgt_all
            if tbl.x0 - 3.0 <= 0.5 * (g["x0"] + g["x1"]) <= tbl.x1 + 3.0
            and tbl.y0 - 2.5 <= 0.5 * (g["y0"] + g["y1"]) <= tbl.y1 + bottom_ext
        ]
        if not tbl_tgt:
            continue
        n_rows = len(tbl.ys) - 1
        n_cols = len(tbl.xs) - 1

        for r_idx in range(n_rows):
            ry0, ry1 = tbl.ys[r_idx], tbl.ys[r_idx + 1]
            rh = ry1 - ry0
            if rh < 6.0:
                continue
            r_src = [t for t in src_toks if ry0 - 1.5 <= 0.5 * (t["y0"] + t["y1"]) <= ry1 + 1.5]
            if not r_src:
                continue
            y_hi = ry1 + bottom_ext if r_idx == n_rows - 1 else ry1 + 1.2
            # Assign target glyphs to this row band, avoiding pulling glyphs that belong
            # to a cell in the next row band (match by nearest center when near a border).
            r_tgt = []
            for g in tbl_tgt:
                cy = 0.5 * (g["y0"] + g["y1"])
                if not (ry0 - 1.2 <= cy <= y_hi):
                    continue
                if r_idx > 0 and g["y0"] < ry0 - 0.5 and cy < ry0 + 2.0:
                    # Do not steal a wrapped tail glyph overflowing down from the row above,
                    # while keeping a full row line whose ascender slightly touches ry0 (e.g. Vinyals).
                    continue
                if r_idx + 1 < n_rows and cy > ry1 + 0.1:
                    if cy - ry1 > 4.5:
                        continue
                r_tgt.append(g)
            if not r_tgt:
                continue

            if not tbl.has_vrules and r_idx > 0:
                section = _section_band(tbl, r_src, r_tgt)
                if section is not None:
                    if section:
                        transforms.append({'per_glyph': section, 'match_pts': frozenset(section)})
                    continue

            # Identify multi-column spanning source rows inside this band (e.g. centered description row).
            src_by_col: dict[int, list[dict]] = {c: [] for c in range(n_cols)}
            spanning_src: list[tuple[dict, int, int]] = []
            for t in r_src:
                c0, c1 = _col_span(tbl.xs, t["x0"], t["x1"])
                if c1 > c0 and (t["x1"] - t["x0"]) >= 0.25 * (tbl.x1 - tbl.x0):
                    spanning_src.append((t, c0, c1))
                else:
                    src_by_col[_col_index(tbl.xs, 0.5 * (t["x0"] + t["x1"]))].append(t)

            # Repair 4: multi-column spanning row centering and rule clearance.
            used_tgt_ids: set[int] = set()
            for st, c0, c1 in spanning_src:
                scx = 0.5 * (st["x0"] + st["x1"])
                # Find free X space left/right of this spanning text inside the same baseline.
                peers_left = [t["x1"] for t in r_src if t is not st and abs(t["oy"] - st["oy"]) <= 4.0 and t["x1"] < st["x0"]]
                peers_right = [t["x0"] for t in r_src if t is not st and abs(t["oy"] - st["oy"]) <= 4.0 and t["x0"] > st["x1"]]
                fx0 = max(peers_left, default=tbl.xs[c0]) + 4.0
                fx1 = min(peers_right, default=tbl.xs[c1 + 1]) - 4.0
                span_tgt = [
                    g for g in r_tgt
                    if abs(g["oy"] - st["oy"]) <= max(5.0, 0.65 * st["sz"])
                    and fx0 - 4.0 <= 0.5 * (g["x0"] + g["x1"]) <= fx1 + 4.0
                ]
                if not span_tgt:
                    continue
                left_pad = st["x0"] - fx0
                right_pad = fx1 - st["x1"]
                span_w = max(1.0, fx1 - fx0)
                src_is_centered = (
                    left_pad >= max(10.0, 0.08 * span_w)
                    and right_pad >= max(10.0, 0.08 * span_w)
                    and abs(left_pad - right_pad) <= max(8.0, 0.06 * span_w)
                )
                for ln in _group_cell_lines(span_tgt):
                    if len(ln["glyphs"]) < 2 or not ln["cjk"]:
                        continue
                    lcx = 0.5 * (ln["x0"] + ln["x1"])
                    dx = 0.0
                    if src_is_centered and abs(lcx - scx) >= 6.0:
                        target_x0 = scx - 0.5 * (ln["x1"] - ln["x0"])
                        if fx0 <= target_x0 and target_x0 + (ln["x1"] - ln["x0"]) <= fx1:
                            dx = target_x0 - ln["x0"]
                    dy = 0.0
                    if ln["y0"] < ry0 + PAD_Y:
                        dy = (ry0 + PAD_Y) - ln["y0"]
                    elif ln["y1"] > ry1 - PAD_Y:
                        dy = (ry1 - PAD_Y) - ln["y1"]
                    # Only nudge baseline to source baseline when source is genuinely centered
                    # or the line violates vertical rule clearance.
                    if (
                        src_is_centered
                        and abs(ln["oy"] - st["oy"]) > 1.2
                        and ry0 + PAD_Y <= ln["y0"] - (ln["oy"] - st["oy"])
                        and ln["y1"] - (ln["oy"] - st["oy"]) <= ry1 - PAD_Y
                    ):
                        dy = st["oy"] - ln["oy"]
                    if abs(dx) >= 0.4 or abs(dy) >= 0.4:
                        per = {}
                        pts = set()
                        for g in ln["glyphs"]:
                            key = (round(g["ox"], 1), round(g["oy"], 1))
                            pts.add(key)
                            per[key] = (g["ox"] + dx, g["oy"] + dy, g["size"])
                            used_tgt_ids.add(id(g))
                        transforms.append({"match_pts": frozenset(pts), "per_glyph": per})

            # Repair 6: re-align horizontally merged/shifted header labels on unruled booktabs tables.
            _repair_merged_booktabs_headers(
                tbl, r_idx, ry0, ry1, r_src, src_toks, r_tgt, used_tgt_ids, transforms, unresolved
            )

            # Never treat a multi-row unruled booktabs body band (e.g. 5 stacked numeric
            # rows grouped between two horizontal rules without inner row rules) as a
            # single stacked cell for Repairs 1/2/3/5; doing so vertically re-spaces
            # individual columns independently and shifts numbers out of row alignment.
            if not tbl.has_vrules and r_idx > 0 and rh > 22.0:
                multi_row_cols = 0
                for c_toks in src_by_col.values():
                    seen_ys: list[float] = []
                    for t in sorted(c_toks, key=lambda x: (-x["sz"], x["oy"], x["x0"])):
                        if not any(abs(t["oy"] - y) <= 2.5 for y in seen_ys):
                            seen_ys.append(t["oy"])
                    if len(seen_ys) >= 3:
                        multi_row_cols += 1
                if multi_row_cols >= 2:
                    continue

            # Build per-column target glyph buckets, keeping any spilled closing
            # bracket (`）`/` )`) with its unclosed opener in the left column.
            col_tgt: dict[int, list[dict]] = {c: [] for c in range(n_cols)}
            for g in r_tgt:
                if id(g) in used_tgt_ids:
                    continue
                ci = _col_index(tbl.xs, 0.5 * (g["x0"] + g["x1"]))
                col_tgt[ci].append(g)
            for c_idx in range(1, n_cols):
                left_gs = col_tgt[c_idx - 1]
                if not left_gs:
                    continue
                left_open = sum(g["ch"] in ("(", "（") for g in left_gs) - sum(g["ch"] in (")", "）") for g in left_gs)
                if left_open <= 0:
                    continue
                moved_back = []
                for g in list(col_tgt[c_idx]):
                    if g["ch"] not in (")", "）"):
                        continue
                    same_line = [x for x in left_gs if abs(x["oy"] - g["oy"]) <= 2.5 and x["x1"] <= g["x0"] + 1.5]
                    if same_line and g["x0"] - max(x["x1"] for x in same_line) <= 6.0:
                        moved_back.append(g)
                        left_open -= 1
                        if left_open <= 0:
                            break
                for g in moved_back:
                    col_tgt[c_idx].remove(g)
                    left_gs.append(g)

            # Also map single-column target glyphs strictly inside [cx0, cx1] across horizontal header/data bands.
            # Per-column cell constraints (Repairs 1, 2, 3).
            for c_idx in range(n_cols):
                stoks = src_by_col[c_idx]
                if not stoks:
                    continue
                cx0, cx1 = tbl.xs[c_idx], tbl.xs[c_idx + 1]
                cell_w = cx1 - cx0
                ctgt = list(col_tgt[c_idx])
                if not ctgt:
                    continue
                # Also pull any bottom-overflowed CJK char that wrapped immediately under a single-line cell.
                if r_idx == n_rows - 1 and bottom_ext > 0:
                    for g in tbl_tgt:
                        if id(g) in used_tgt_ids or g in ctgt:
                            continue
                        if cx0 - 1.5 <= 0.5 * (g["x0"] + g["x1"]) <= cx1 + 1.5 and ry1 - 1.0 <= g["y0"] <= ry1 + bottom_ext:
                            ctgt.append(g)

                # Group source lines by baseline (process largest tokens first so an
                # attached superscript like `6` in `×10^6` merges into its parent line).
                src_lines = []
                for t in sorted(stoks, key=lambda t: (-t["sz"], t["oy"], t["x0"])):
                    placed_sl = False
                    for sl in src_lines:
                        is_script = (
                            t["sz"] <= 0.78 * sl["sz"]
                            and abs(t["oy"] - sl["oy"]) <= 0.72 * sl["sz"]
                            and sl["x0"] - 1.5 <= t["x0"] <= sl["x1"] + 0.8 * sl["sz"]
                        )
                        if abs(t["oy"] - sl["oy"]) <= 2.5 or is_script:
                            sl["x0"] = min(sl["x0"], t["x0"])
                            sl["x1"] = max(sl["x1"], t["x1"])
                            sl["y0"] = min(sl["y0"], t["y0"])
                            sl["y1"] = max(sl["y1"], t["y1"])
                            if not is_script:
                                sl["sz"] = max(sl["sz"], t["sz"])
                            placed_sl = True
                            break
                    if not placed_sl:
                        src_lines.append(dict(t))
                src_lines.sort(key=lambda sl: sl["oy"])
                max_src_sz = max(sl["sz"] for sl in src_lines)
                src_single_line = (len(src_lines) == 1 and rh <= 1.75 * max_src_sz)

                # Keep target glyphs grouped into lines inside this cell.
                tlines = _group_cell_lines(ctgt)
                # Guard: never treat distinct body-row lines inside a tall unruled row band
                # as a single stacked cell. Detect stacked cell only when either:
                #   (a) row height <= 52pt (single row, multi-line header, or compact ruled row), OR
                #   (b) source itself has <= 2 lines in this cell.
                if rh > 52.0 and len(src_lines) > 2:
                    continue

                # REPAIR 1: Single-line cell wrapped onto 2+ lines (e.g. "big" -> "大" / "型" overflowing bottom rule).
                if src_single_line and len(tlines) >= 2:
                    all_g = [g for ln in tlines for g in ln["glyphs"]]
                    overflows = any(ln["y0"] < ry0 + PAD_Y or ln["y1"] > ry1 - PAD_Y for ln in tlines)
                    collides = any(
                        tlines[k + 1]["y0"] < tlines[k]["y1"] + 0.5
                        for k in range(len(tlines) - 1)
                    )
                    if (overflows or collides) and 2 <= len(all_g) <= 12:
                        # Compute horizontal advance in em units for each glyph.
                        advs = [1.0 if _is_cjk(g["ch"]) else max(0.35, (g["x1"] - g["x0"]) / max(g["size"], 0.1)) for g in all_g]
                        total_adv = sum(advs)
                        avail_w = max(1.0, cell_w - 2.0 * PAD_X)
                        avail_h = max(1.0, rh - 2.0 * PAD_Y)
                        new_sz = min(max_src_sz, avail_w / total_adv, avail_h / 0.96)
                        if new_sz < MIN_FONT_SIZE:
                            unresolved.append({
                                "table": (round(tbl.x0, 1), round(tbl.y0, 1), round(tbl.x1, 1), round(tbl.y1, 1)),
                                "cell": (r_idx, c_idx),
                                "reason": "single_line_wrap_below_min_size",
                                "required_sz": round(new_sz, 2),
                            })
                            continue
                        total_w = total_adv * new_sz
                        sl = src_lines[0]
                        src_cx = 0.5 * (sl["x0"] + sl["x1"])
                        # Keep centered alignment inside the cell if source was centered.
                        tx0_new = src_cx - 0.5 * total_w
                        tx0_new = max(cx0 + PAD_X, min(cx1 - PAD_X - total_w, tx0_new))
                        # Vertical baseline matching source baseline, clamped inside [ry0+PAD_Y, ry1-PAD_Y].
                        new_oy = sl["oy"]
                        if new_oy - 0.80 * new_sz < ry0 + PAD_Y:
                            new_oy = ry0 + PAD_Y + 0.80 * new_sz
                        if new_oy + 0.14 * new_sz > ry1 - PAD_Y:
                            new_oy = ry1 - PAD_Y - 0.14 * new_sz
                        per = {}
                        pts = set()
                        cx_cur = tx0_new
                        for g, adv in zip(all_g, advs):
                            key = (round(g["ox"], 1), round(g["oy"], 1))
                            pts.add(key)
                            per[key] = (cx_cur, new_oy, new_sz)
                            cx_cur += adv * new_sz
                            used_tgt_ids.add(id(g))
                        transforms.append({"match_pts": frozenset(pts), "per_glyph": per})
                        continue

                # REPAIR 2: Stacked cell (2+ lines in header or multi-line cell) with collision or rule overflow.
                if len(tlines) >= 2 and rh <= 52.0 and len(src_lines) >= 2:
                    has_overflow = any(
                        ln["y0"] < ry0 + PAD_Y or ln["y1"] > ry1 - PAD_Y
                        or ln["x0"] < cx0 + 0.5 or ln["x1"] > cx1 - 0.5
                        for ln in tlines
                    )
                    has_collision = any(
                        tlines[k + 1]["y0"] < tlines[k]["y1"] + 0.8
                        for k in range(len(tlines) - 1)
                    )
                    if has_overflow or has_collision:
                        # Regroup wrapped short CJK continuation fragments back onto their
                        # parent logical line when BabelDOC split a translated cell line
                        # (e.g. `初始 b=-6` + wrapped `化` -> `初始化 b=-6`) so the cell fits
                        # cleanly in `len(src_lines)` rows instead of shrinking below 5pt.
                        work_lines = tlines
                        if len(tlines) > len(src_lines):
                            merged = []
                            for ln in tlines:
                                is_cjk_frag = (
                                    merged
                                    and all(_is_cjk(g["ch"]) for g in ln["glyphs"])
                                    and 1 <= len(ln["glyphs"]) <= 3
                                    and ln["y0"] - merged[-1]["y1"] <= max(4.0, 0.8 * merged[-1]["sz"])
                                    and ln["sz"] <= merged[-1]["sz"] + 0.3
                                )
                                if is_cjk_frag:
                                    prev_ln = merged[-1]
                                    base_sz = max(prev_ln["sz"], ln["sz"])
                                    # Insert right after the leading CJK prefix if the parent
                                    # line continues into ASCII/digits, otherwise append.
                                    lead_cjk = [g for g in prev_ln["glyphs"] if _is_cjk(g["ch"])]
                                    rest = [g for g in prev_ln["glyphs"] if not _is_cjk(g["ch"])]
                                    if lead_cjk and rest and prev_ln["glyphs"][0] is lead_cjk[0]:
                                        # Only splice before ASCII when leading CJK glyphs are contiguous.
                                        k_split = 0
                                        while k_split < len(prev_ln["glyphs"]) and _is_cjk(prev_ln["glyphs"][k_split]["ch"]):
                                            k_split += 1
                                        head_g = prev_ln["glyphs"][:k_split]
                                        tail_g = prev_ln["glyphs"][k_split:]
                                        # Compute synthetic uniform-advance horizontal offsets.
                                        comb = []
                                        cx_acc = 0.0
                                        for grp_i, grp_gs in enumerate((head_g, ln["glyphs"], tail_g)):
                                            if grp_i == 2 and grp_gs:
                                                cx_acc += 0.25 * base_sz
                                            for gg in grp_gs:
                                                g_adv = (1.0 * base_sz) if _is_cjk(gg["ch"]) else max(0.32 * gg["size"], gg["x1"] - gg["x0"])
                                                comb.append((gg, cx_acc, g_adv))
                                                cx_acc += g_adv
                                        prev_ln["glyphs"] = [x[0] for x in comb]
                                        prev_ln["rel_x"] = [x[1] for x in comb]
                                        prev_ln["rel_w"] = cx_acc
                                        prev_ln["sz"] = base_sz
                                        prev_ln["cjk"] = True
                                        prev_ln["text"] = "".join(x[0]["ch"] for x in comb)
                                        prev_ln["x0"] = prev_ln["x0"]
                                        prev_ln["x1"] = prev_ln["x0"] + cx_acc
                                        prev_ln["y0"] = min(prev_ln["y0"], prev_ln["oy"] - 0.80 * base_sz)
                                        prev_ln["y1"] = max(prev_ln["y1"], prev_ln["oy"] + 0.14 * base_sz)
                                        continue
                                    # Append at end of previous line.
                                    comb_gs = list(prev_ln["glyphs"]) + list(ln["glyphs"])
                                    comb = []
                                    cx_acc = 0.0
                                    for gg in comb_gs:
                                        g_adv = (1.0 * base_sz) if _is_cjk(gg["ch"]) else max(0.32 * gg["size"], gg["x1"] - gg["x0"])
                                        comb.append((gg, cx_acc, g_adv))
                                        cx_acc += g_adv
                                    prev_ln["glyphs"] = [x[0] for x in comb]
                                    prev_ln["rel_x"] = [x[1] for x in comb]
                                    prev_ln["rel_w"] = cx_acc
                                    prev_ln["sz"] = base_sz
                                    prev_ln["cjk"] = True
                                    prev_ln["text"] = "".join(x[0]["ch"] for x in comb)
                                    prev_ln["x1"] = prev_ln["x0"] + cx_acc
                                    prev_ln["y0"] = min(prev_ln["y0"], prev_ln["oy"] - 0.80 * base_sz)
                                    prev_ln["y1"] = max(prev_ln["y1"], prev_ln["oy"] + 0.14 * base_sz)
                                    continue
                                merged.append(dict(ln))
                            if len(merged) < len(tlines):
                                work_lines = merged
                        # Compute natural ink metrics per line relative to its current font size.
                        metrics = []
                        for ln in work_lines:
                            sz = ln["sz"]
                            asc = max(0.0, ln["oy"] - ln["y0"]) / max(sz, 0.1)
                            desc = max(0.0, ln["y1"] - ln["oy"]) / max(sz, 0.1)
                            span_w = ln.get("rel_w", ln["x1"] - ln["x0"])
                            w_ratio = max(0.1, span_w / max(sz, 0.1))
                            metrics.append((sz, asc, desc, w_ratio))
                        usable_h = max(1.0, rh - 2.0 * PAD_Y)
                        avail_w = max(1.0, cell_w - 2.0 * PAD_X)
                        gaps = STACK_GAP * (len(work_lines) - 1)
                        # First compute uniform scale for all lines (respecting width too).
                        total_h = sum(sz * (asc + desc) for sz, asc, desc, _ in metrics)
                        s_h = (usable_h - gaps) / max(total_h, 0.1)
                        # Try keeping non-CJK (pinned math/unit) lines at 1.0x if shrinking only CJK fits cleanly!
                        cjk_idxs = [i for i, ln in enumerate(work_lines) if ln["cjk"]]
                        non_cjk_h = sum(metrics[i][0] * (metrics[i][1] + metrics[i][2]) for i in range(len(work_lines)) if i not in cjk_idxs)
                        cjk_h = sum(metrics[i][0] * (metrics[i][1] + metrics[i][2]) for i in cjk_idxs)
                        target_sizes = []
                        if cjk_idxs and non_cjk_h + gaps < usable_h - 4.0 and s_h < 0.99:
                            s_cjk = min(1.0, (usable_h - gaps - non_cjk_h) / max(cjk_h, 0.1))
                            if all(metrics[i][0] * s_cjk >= MIN_FONT_SIZE for i in cjk_idxs) and s_cjk >= 0.65:
                                for i, (sz, _a, _d, wr) in enumerate(metrics):
                                    sc = s_cjk if i in cjk_idxs else 1.0
                                    sc = min(sc, avail_w / max(sz * wr, 0.1))
                                    target_sizes.append(sz * sc)
                        if not target_sizes:
                            s_global = min(1.0, s_h)
                            for sz, _a, _d, wr in metrics:
                                sc = min(s_global, avail_w / max(sz * wr, 0.1))
                                target_sizes.append(sz * sc)
                        # Enforce min font size, first allowing a line that BabelDOC already
                        # shrank below MIN_FONT_SIZE to grow back up when cell space allows.
                        for i, ts in enumerate(target_sizes):
                            if ts < MIN_FONT_SIZE:
                                sz_i, a_i, d_i, wr_i = metrics[i]
                                other_h = sum(
                                    target_sizes[k] * (metrics[k][1] + metrics[k][2])
                                    for k in range(len(target_sizes)) if k != i
                                )
                                max_w_sz = avail_w / max(wr_i, 0.1)
                                max_h_sz = (usable_h - gaps - other_h) / max(a_i + d_i, 0.1)
                                boosted = min(max_src_sz, max_w_sz, max_h_sz)
                                if boosted >= MIN_FONT_SIZE:
                                    target_sizes[i] = boosted
                        if any(ts < MIN_FONT_SIZE for ts in target_sizes):
                            unresolved.append({
                                "table": (round(tbl.x0, 1), round(tbl.y0, 1), round(tbl.x1, 1), round(tbl.y1, 1)),
                                "cell": (r_idx, c_idx),
                                "reason": "stacked_cell_below_min_size",
                                "target_sizes": [round(ts, 2) for ts in target_sizes],
                            })
                            continue
                        # Check total height and stack vertically centered inside [ry0 + PAD_Y, ry1 - PAD_Y].
                        used_h = sum(ts * (a + d) for ts, (_, a, d, _) in zip(target_sizes, metrics)) + gaps
                        cur_y = ry0 + PAD_Y + max(0.0, 0.5 * (usable_h - used_h))
                        # Column center: match mean source line center if stacked lines were aligned.
                        src_cx = sum(0.5 * (sl["x0"] + sl["x1"]) for sl in src_lines) / len(src_lines)
                        src_centered = max(abs(0.5 * (sl["x0"] + sl["x1"]) - src_cx) for sl in src_lines) <= 5.0
                        src_x0s = [sl["x0"] for sl in src_lines]
                        src_left_aligned = (
                            not src_centered
                            and len(src_lines) >= 2
                            and (max(src_x0s) - min(src_x0s)) <= 4.0
                            and (min(src_x0s) - cx0) <= 0.30 * cell_w
                        )
                        col_anchor_x0 = sum(src_x0s) / len(src_x0s) if src_left_aligned else None
                        per = {}
                        pts = set()
                        for ln_idx, (ln, (old_sz, asc, desc, _wr), new_sz) in enumerate(zip(work_lines, metrics, target_sizes)):
                            scale = new_sz / max(old_sz, 0.1)
                            new_oy = cur_y + asc * new_sz
                            cur_y += (asc + desc) * new_sz + STACK_GAP
                            rel_xs = ln.get("rel_x")
                            # Normalize anomalously shrunk CJK runs inside a line (e.g. `初始化`
                            # rendered at 2.99pt or 4.78pt beside 5.98pt math/symbols) when room exists.
                            has_shrunk_cjk = (
                                rel_xs is None
                                and ln["cjk"]
                                and new_sz >= MIN_FONT_SIZE
                                and any(_is_cjk(g["ch"]) and g["size"] * scale < 0.85 * new_sz for g in ln["glyphs"])
                            )
                            if has_shrunk_cjk:
                                built = []
                                cx_acc = 0.0
                                prev_g = None
                                for g in ln["glyphs"]:
                                    is_cj = _is_cjk(g["ch"])
                                    gsz0 = g["size"] * scale
                                    if is_cj:
                                        gsz = new_sz if gsz0 < 0.85 * new_sz else gsz0
                                        g_adv = 1.0 * gsz
                                    else:
                                        is_sub = g["size"] < 0.85 * ln["sz"] and abs(g["oy"] - ln["oy"]) > 0.12 * ln["sz"]
                                        if is_sub:
                                            gsz = gsz0 * (new_sz / max(min(x["size"] for x in ln["glyphs"] if not _is_cjk(x["ch"]) and abs(x["oy"] - ln["oy"]) <= 0.12 * ln["sz"]), 0.1) if any(not _is_cjk(x["ch"]) and abs(x["oy"] - ln["oy"]) <= 0.12 * ln["sz"] for x in ln["glyphs"]) else 1.0)
                                            # Cap subscript at reasonable ratio relative to new_sz.
                                            gsz = min(gsz, 0.85 * new_sz)
                                        elif gsz0 < 0.85 * new_sz:
                                            gsz = new_sz
                                        else:
                                            gsz = gsz0
                                        g_adv = max(0.32 * gsz, (g["x1"] - g["x0"]) * (gsz / max(g["size"], 0.1)))
                                    if prev_g is not None:
                                        prev_cj = _is_cjk(prev_g["ch"])
                                        raw_gap = (g["x0"] - prev_g["x1"]) * scale
                                        if prev_cj != is_cj:
                                            cx_acc += 0.22 * new_sz
                                        elif not prev_cj and not is_cj and raw_gap > 0.18 * new_sz:
                                            cx_acc += min(raw_gap, 0.28 * new_sz)
                                    # Keep baseline aligned with full-size line baseline (subscripts keep slight drop).
                                    if not is_cj and g["size"] < 0.85 * ln["sz"] and abs(g["oy"] - ln["oy"]) > 0.12 * ln["sz"]:
                                        dy_off = (g["oy"] - ln["oy"]) * scale
                                    else:
                                        dy_off = 0.0
                                    built.append((g, cx_acc, dy_off, gsz))
                                    cx_acc += g_adv
                                    prev_g = g
                                if cx_acc <= avail_w:
                                    if src_centered:
                                        nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - cx_acc, src_cx - 0.5 * cx_acc))
                                    elif col_anchor_x0 is not None:
                                        nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - cx_acc, col_anchor_x0))
                                    else:
                                        nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - cx_acc, ln["x0"]))
                                    for g, rx, dy_off, gsz in built:
                                        key = (round(g["ox"], 1), round(g["oy"], 1))
                                        pts.add(key)
                                        per[key] = (nx0 + rx, new_oy + dy_off, gsz)
                                        used_tgt_ids.add(id(g))
                                    continue
                            line_w = ln.get("rel_w", ln["x1"] - ln["x0"]) * scale
                            if src_centered:
                                nx0 = src_cx - 0.5 * line_w
                                nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - line_w, nx0))
                            elif col_anchor_x0 is not None:
                                nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - line_w, col_anchor_x0))
                            else:
                                nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - line_w, ln["x0"]))
                            for gi, g in enumerate(ln["glyphs"]):
                                key = (round(g["ox"], 1), round(g["oy"], 1))
                                pts.add(key)
                                if rel_xs is not None:
                                    gx = nx0 + rel_xs[gi] * scale
                                    gy = new_oy
                                    gsz = new_sz if _is_cjk(g["ch"]) else g["size"] * scale
                                else:
                                    gx = nx0 + (g["ox"] - ln["x0"]) * scale
                                    gy = new_oy + (g["oy"] - ln["oy"]) * scale
                                    gsz = g["size"] * scale
                                per[key] = (gx, gy, gsz)
                                used_tgt_ids.add(id(g))
                        # Tag sibling CJK stacked header cells so sibling rows unify font sizes.
                        transforms.append({
                            "match_pts": frozenset(pts),
                            "per_glyph": per,
                            "_row": (id(tbl), r_idx, c_idx, src_centered, src_cx, cx0, cx1, ry0, ry1),
                            "_lines": [
                                (
                                    ln["cjk"],
                                    [(round(g["ox"], 1), round(g["oy"], 1), g["ch"], g["size"], g["ox"], g["oy"]) for g in ln["glyphs"]],
                                    old_sz, asc, desc, new_sz, ln.get("rel_x"), ln.get("rel_w", ln["x1"] - ln["x0"]),
                                    ln["x0"], ln["oy"],
                                )
                                for ln, (old_sz, asc, desc, _wr), new_sz in zip(work_lines, metrics, target_sizes)
                            ],
                        })
                        continue

                # REPAIR 3: Single-line cell overflow OR severe shrink with ample cell width.
                if len(tlines) == 1 and src_single_line:
                    ln = tlines[0]
                    sl = src_lines[0]
                    overflows_y = ln["y0"] < ry0 + 0.6 or ln["y1"] > ry1 - 0.6
                    overflows_x = ln["x0"] < cx0 + 0.6 or ln["x1"] > cx1 - 0.6
                    severely_shrunk = ln["sz"] < 0.78 * max_src_sz and max_src_sz >= 7.0
                    if overflows_y or overflows_x or severely_shrunk:
                        avail_w = max(1.0, cell_w - 2.0 * PAD_X)
                        avail_h = max(1.0, rh - 1.4)
                        cur_w = max(0.5, ln["x1"] - ln["x0"])
                        cur_h = max(0.5, ln["y1"] - ln["y0"])
                        if severely_shrunk and not overflows_y:
                            desired_scale = min(max_src_sz / ln["sz"], avail_w / cur_w, avail_h / cur_h)
                            if desired_scale < 1.18:
                                continue
                            scale = desired_scale
                        else:
                            scale = min(1.0, avail_w / cur_w, avail_h / cur_h)
                        new_sz = ln["sz"] * scale
                        if new_sz < MIN_FONT_SIZE:
                            unresolved.append({
                                "table": (round(tbl.x0, 1), round(tbl.y0, 1), round(tbl.x1, 1), round(tbl.y1, 1)),
                                "cell": (r_idx, c_idx),
                                "reason": "single_cell_below_min_size",
                                "target_sz": round(new_sz, 2),
                            })
                            continue
                        new_w = cur_w * scale
                        src_cx = 0.5 * (sl["x0"] + sl["x1"])
                        nx0 = max(cx0 + PAD_X, min(cx1 - PAD_X - new_w, src_cx - 0.5 * new_w))
                        new_oy = sl["oy"]
                        asc = max(0.0, ln["oy"] - ln["y0"]) * scale
                        desc = max(0.0, ln["y1"] - ln["oy"]) * scale
                        if new_oy - asc < ry0 + 0.6:
                            new_oy = ry0 + 0.6 + asc
                        if new_oy + desc > ry1 - 0.6:
                            new_oy = ry1 - 0.6 - desc
                        per = {}
                        pts = set()
                        for g in ln["glyphs"]:
                            key = (round(g["ox"], 1), round(g["oy"], 1))
                            pts.add(key)
                            gx = nx0 + (g["ox"] - ln["x0"]) * scale
                            gy = new_oy + (g["oy"] - ln["oy"]) * scale
                            per[key] = (gx, gy, g["size"] * scale)
                            used_tgt_ids.add(id(g))
                        transforms.append({"match_pts": frozenset(pts), "per_glyph": per})
                        continue

                # REPAIR 5: Single-line (or parallel-row) anomalously shrunk CJK glyphs
                # (e.g. BabelDOC shrinking `初始化` to 2.99pt or 4.78pt beside 5.98pt math).
                if len(tlines) >= 1 and rh <= 52.0 and 0 < len(src_lines) <= 8:
                    avail_w = max(1.0, cell_w - 2.0 * PAD_X)
                    # Detect whether source column is consistently left-aligned across parallel rows.
                    src_x0s = [sl["x0"] for sl in src_lines]
                    src_left_aligned = (
                        len(src_lines) >= 2
                        and (max(src_x0s) - min(src_x0s)) <= 4.0
                        and (min(src_x0s) - cx0) <= 0.30 * cell_w
                    )
                    col_anchor_x0 = sum(src_x0s) / len(src_x0s) if src_left_aligned else None
                    for li_idx, ln in enumerate(tlines):
                        if not ln["cjk"] or len(ln["glyphs"]) < 2:
                            continue
                        if any(id(g) in used_tgt_ids for g in ln["glyphs"]):
                            continue
                        target_sz = max(ln["sz"], max_src_sz) if (len(src_lines) == 1 or max_src_sz <= 12.0) else ln["sz"]
                        if target_sz < MIN_FONT_SIZE or target_sz > 12.0:
                            continue
                        # Trigger only when at least one CJK glyph is clearly shrunk (< 85% of target_sz).
                        shrunk_cjk = [g for g in ln["glyphs"] if _is_cjk(g["ch"]) and g["size"] < 0.85 * target_sz]
                        if not shrunk_cjk:
                            continue
                        # Keep adjacent sibling lines vertically clear if we grow.
                        prev_bot = tlines[li_idx - 1]["y1"] if li_idx > 0 else ry0
                        next_top = tlines[li_idx + 1]["y0"] if li_idx + 1 < len(tlines) else ry1
                        # Match each glyph's natural advance at its restored size.
                        new_gs = []
                        cur_x = 0.0
                        prev_g = None
                        for g in ln["glyphs"]:
                            is_cj = _is_cjk(g["ch"])
                            if is_cj:
                                g_new_sz = target_sz if g["size"] < 0.85 * target_sz else g["size"]
                                g_adv = 1.0 * g_new_sz
                            else:
                                # Preserve relative size of subscripts (e.g. `g` under `b`) while restoring
                                # full-baseline Latin tokens shrunk alongside CJK.
                                is_sub = g["size"] < 0.85 * ln["sz"] and abs(g["oy"] - ln["oy"]) > 0.12 * ln["sz"]
                                if is_sub:
                                    base_scale = target_sz / max(ln["sz"], 0.1)
                                    g_new_sz = g["size"] * base_scale
                                elif g["size"] < 0.85 * target_sz and g["size"] >= 0.72 * target_sz:
                                    g_new_sz = target_sz
                                else:
                                    g_new_sz = g["size"]
                                g_scale = g_new_sz / max(g["size"], 0.1)
                                g_adv = max(0.32 * g_new_sz, (g["x1"] - g["x0"]) * g_scale)
                            if prev_g is not None:
                                prev_cj = _is_cjk(prev_g["ch"])
                                raw_gap = g["x0"] - prev_g["x1"]
                                if prev_cj != is_cj:
                                    cur_x += 0.22 * target_sz
                                elif not prev_cj and not is_cj and raw_gap > 0.18 * target_sz:
                                    cur_x += min(raw_gap, 0.30 * target_sz)
                            new_oy_off = g["oy"] - ln["oy"]
                            new_gs.append((g, cur_x, new_oy_off, g_new_sz))
                            cur_x += g_adv
                            prev_g = g
                        total_w = cur_x
                        if total_w > avail_w:
                            fit_s = avail_w / max(total_w, 0.1)
                            if target_sz * fit_s < MIN_FONT_SIZE:
                                continue
                            new_gs = [(g, rx * fit_s, dy * fit_s, gsz * fit_s) for g, rx, dy, gsz in new_gs]
                            total_w *= fit_s
                            eff_sz = target_sz * fit_s
                        else:
                            eff_sz = target_sz
                        # Vertical clearance check (do not collide with sibling lines or borders).
                        new_oy = ln["oy"]
                        top_need = 0.80 * eff_sz
                        bot_need = 0.18 * eff_sz
                        if new_oy - top_need < prev_bot + 0.3 or new_oy + bot_need > next_top - 0.3:
                            mid_y = 0.5 * ((prev_bot + 0.3) + (next_top - 0.3))
                            if (next_top - prev_bot) - 0.6 >= top_need + bot_need:
                                new_oy = mid_y + 0.5 * (top_need - bot_need)
                            else:
                                continue
                        # Horizontal start: match left-aligned source column anchor if consistent.
                        if col_anchor_x0 is not None:
                            nx0 = max(cx0 + PAD_X, min(cx1 - PAD_X - total_w, col_anchor_x0))
                        else:
                            nx0 = max(cx0 + PAD_X, min(cx1 - PAD_X - total_w, ln["x0"]))
                        per = {}
                        pts = set()
                        for g, rx, dy, gsz in new_gs:
                            key = (round(g["ox"], 1), round(g["oy"], 1))
                            pts.add(key)
                            per[key] = (nx0 + rx, new_oy + dy, gsz)
                            used_tgt_ids.add(id(g))
                        transforms.append({"match_pts": frozenset(pts), "per_glyph": per})

    # Unify CJK header font sizes across sibling stacked cells in the same table row
    # (only down-scaling the larger sibling, never shrinking below MIN_FONT_SIZE).
    row_groups: dict[tuple[int, int], list[dict]] = {}
    for tr in transforms:
        meta = tr.get("_row")
        if meta is not None:
            row_groups.setdefault((meta[0], meta[1]), []).append(tr)
    for grp in row_groups.values():
        if len(grp) < 2:
            continue
        # Group lines by line-index when both cells have the same stacked line count.
        n_counts = {len(tr["_lines"]) for tr in grp}
        if len(n_counts) != 1:
            continue
        n_ln = next(iter(n_counts))
        # Find minimum CJK size per line index across siblings with compatible line width/length.
        min_cjk = {}
        for li in range(n_ln):
            c_entries = [(tr["_lines"][li][5], len(tr["_lines"][li][1])) for tr in grp if tr["_lines"][li][0]]
            if len(c_entries) < 2:
                continue
            max_sz = max(s for s, _ in c_entries)
            min_sz = min(s for s, _ in c_entries)
            if max_sz - min_sz < 0.35 or min_sz < MIN_FONT_SIZE:
                continue
            # Unify only when siblings share similar label length (e.g. two 2-char labels
            # or two parenthesized sub-labels), or when the gap is minor (<= 1.2pt).
            min_len = min(n for _, n in c_entries)
            max_len = max(n for _, n in c_entries)
            if max_sz - min_sz <= 1.2 or max_len - min_len <= 1:
                min_cjk[li] = min_sz
        # Apply per-cluster size unification so e.g. `（驗證集）` siblings unify without shrinking `步數`.
        unify_plan: dict[int, dict[int, float]] = {}
        for li in range(n_ln):
            c_grp = [(gi, tr["_lines"][li][5], len(tr["_lines"][li][1])) for gi, tr in enumerate(grp) if tr["_lines"][li][0]]
            if len(c_grp) < 2:
                continue
            if li in min_cjk:
                for gi, sz, _ in c_grp:
                    unify_plan.setdefault(gi, {})[li] = min_cjk[li]
            else:
                # Bucket by label length +/- 1.
                for gi, sz, n in c_grp:
                    peers = [s for _, s, pn in c_grp if abs(pn - n) <= 1]
                    if len(peers) >= 2 and max(peers) - min(peers) >= 0.35 and min(peers) >= MIN_FONT_SIZE:
                        unify_plan.setdefault(gi, {})[li] = min(peers)
        if not unify_plan:
            continue
        for gi, tr in enumerate(grp):
            plan = unify_plan.get(gi)
            if not plan:
                continue
            _tid, _ri, _ci, src_centered, src_cx, cx0, cx1, ry0, ry1 = tr["_row"]
            lines = tr["_lines"]
            new_ts = [plan[li] if (li in plan and lines[li][0] and lines[li][5] > plan[li]) else lines[li][5] for li in range(n_ln)]
            if new_ts == [l[5] for l in lines]:
                continue
            gaps = STACK_GAP * (n_ln - 1)
            usable_h = max(1.0, (ry1 - ry0) - 2.0 * PAD_Y)
            used_h = sum(ts * (l[3] + l[4]) for ts, l in zip(new_ts, lines)) + gaps
            cur_y = ry0 + PAD_Y + max(0.0, 0.5 * (usable_h - used_h))
            per = {}
            for l, nsz in zip(lines, new_ts):
                _is_c, glyphs_info, old_sz, asc, desc, _prev_nsz, rel_xs, raw_w, lx0, loy = l
                scale = nsz / max(old_sz, 0.1)
                new_oy = cur_y + asc * nsz
                cur_y += (asc + desc) * nsz + STACK_GAP
                line_w = raw_w * scale
                if src_centered:
                    nx0 = src_cx - 0.5 * line_w
                    nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - line_w, nx0))
                else:
                    nx0 = max(cx0 + 0.8, min(cx1 - 0.8 - line_w, lx0))
                for gi, (kx, ky, ch, gsz0, gox, goy) in enumerate(glyphs_info):
                    if rel_xs is not None:
                        gx = nx0 + rel_xs[gi] * scale
                        gy = new_oy
                        gsz = nsz if _is_cjk(ch) else gsz0 * scale
                    else:
                        gx = nx0 + (gox - lx0) * scale
                        gy = new_oy + (goy - loy) * scale
                        gsz = gsz0 * scale
                    per[(kx, ky)] = (gx, gy, gsz)
            tr["per_glyph"] = per
    for tr in transforms:
        tr.pop("_row", None)
        tr.pop("_lines", None)

    return transforms, unresolved


def _apply_per_glyph_transforms(data: bytes, page_height: float, transforms: list[dict]) -> tuple[bytes, int]:
    """Rewrite matching single-glyph BT/ET blocks using exact (new_ox, new_oy, new_sz)."""
    if not transforms or b"BT" not in data:
        return data, 0
    lookup: dict[tuple[float, float], tuple[float, float, float]] = {}
    for tr in transforms:
        for k, v in tr["per_glyph"].items():
            lookup[k] = v
    if not lookup:
        return data, 0

    def _find(ox: float, oy: float):
        for key in glyph_keys.near(ox, oy):
            hit = lookup.get(key)
            if hit is not None:
                return hit
        return None

    # Parse BT ... ET blocks cleanly using simple regex matching typical BabelDOC/PyMuPDF shows.
    # Handles both `1 0 0 1 x y Tm` and `x y TD` / `Td` inside a block containing one Tf and one show.
    _BT = re.compile(rb"BT\b.*?\bET", re.S)
    _TM = re.compile(rb"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+Tm")
    _TD = re.compile(rb"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(TD|Td)\b")
    _TF = re.compile(rb"(/[^\s/<>\[\]()]+)\s+(-?\d+(?:\.\d+)?)\s+Tf\b")

    edits = 0

    def _repl(m: re.Match) -> bytes:
        nonlocal edits
        blk = m.group(0)
        # Only rewrite blocks with paired Tf + Tm/Td sequences (handles both single-glyph
        # BT/ET blocks and multi-Tf inline subscript blocks such as `b` + `g` in BtxOriginal).
        tfs = list(_TF.finditer(blk))
        tms = list(_TM.finditer(blk))
        tds = list(_TD.finditer(blk))
        if len(tfs) >= 2 and len(tfs) == len(tms) and not tds:
            spans = []
            for tf_m, tm_m in zip(tfs, tms):
                if not (tf_m.end() <= tm_m.start()):
                    return blk
                a, b, c, d, tx, ty = (float(tm_m.group(i)) for i in range(1, 7))
                if abs(b) > 0.01 or abs(c) > 0.01 or a <= 0 or d <= 0:
                    continue
                oy = page_height - ty
                hit = _find(tx, oy)
                if hit is None:
                    continue
                new_ox, new_oy, new_sz = hit
                old_sz = float(tf_m.group(2))
                if abs(d - 1.0) <= 0.01 and abs(a - 1.0) <= 0.01:
                    ntf = f"{new_sz:.5f}".encode()
                    na, nd = 1.0, 1.0
                else:
                    ratio = new_sz / max(old_sz * d, 1e-6)
                    ntf = tf_m.group(2)
                    na, nd = a * ratio, d * ratio
                new_tm = f"{na:.5f} 0 0 {nd:.5f} {new_ox:.5f} {page_height - new_oy:.5f} Tm".encode()
                spans.append((tf_m.start(), tf_m.end(), tf_m.group(1) + b" " + ntf + b" Tf"))
                spans.append((tm_m.start(), tm_m.end(), new_tm))
                edits += 1
            if not spans:
                return blk
            out = blk
            for s0, s1, rep in sorted(spans, key=lambda s: -s[0]):
                out = out[:s0] + rep + out[s1:]
            return out
        if len(tfs) != 1:
            return blk
        if len(tms) == 1 and not tds:
            a, b, c, d, tx, ty = (float(tms[0].group(i)) for i in range(1, 7))
            if abs(b) > 0.01 or abs(c) > 0.01 or a <= 0 or d <= 0:
                return blk
            oy = page_height - ty
            hit = _find(tx, oy)
            if hit is None:
                return blk
            new_ox, new_oy, new_sz = hit
            old_sz = float(tfs[0].group(2))
            # Handle scaled text matrix (where effective size = old_sz * d) vs unit matrix.
            if abs(d - 1.0) <= 0.01 and abs(a - 1.0) <= 0.01:
                ntf = f"{new_sz:.5f}".encode()
                na, nd = 1.0, 1.0
            else:
                ratio = new_sz / max(old_sz * d, 1e-6)
                ntf = tfs[0].group(2)
                na, nd = a * ratio, d * ratio
            new_tm = f"{na:.5f} 0 0 {nd:.5f} {new_ox:.5f} {page_height - new_oy:.5f} Tm".encode()
            out = blk
            # Apply replacements from end to start.
            spans = sorted(
                [
                    (tfs[0].start(), tfs[0].end(), tfs[0].group(1) + b" " + ntf + b" Tf"),
                    (tms[0].start(), tms[0].end(), new_tm),
                ],
                key=lambda s: -s[0],
            )
            for s0, s1, rep in spans:
                out = out[:s0] + rep + out[s1:]
            edits += 1
            return out
        if len(tds) == 1 and not tms:
            tx, ty = float(tds[0].group(1)), float(tds[0].group(2))
            oy = page_height - ty
            hit = _find(tx, oy)
            if hit is None:
                return blk
            new_ox, new_oy, new_sz = hit
            new_td = f"{new_ox:.5f} {page_height - new_oy:.5f} {tds[0].group(3).decode()}".encode()
            out = blk
            spans = sorted(
                [
                    (tfs[0].start(), tfs[0].end(), tfs[0].group(1) + f" {new_sz:.5f} Tf".encode()),
                    (tds[0].start(), tds[0].end(), new_td),
                ],
                key=lambda s: -s[0],
            )
            for s0, s1, rep in spans:
                out = out[:s0] + rep + out[s1:]
            edits += 1
            return out
        return blk

    updated = _BT.sub(_repl, data)
    return updated, edits


def _attach_moved_glyphs(transforms: list[dict], source_page, target_page) -> list[dict]:
    """Attach exact old-bbox -> new-bbox records so moved LINK_GOTO rects follow glyphs."""
    all_g = _target_glyphs(target_page)
    by_key: dict[tuple[float, float], list[dict]] = {}
    for g in all_g:
        by_key.setdefault((round(g["ox"], 1), round(g["oy"], 1)), []).append(g)
    moved = []
    for tr in transforms:
        for (kx, ky), (nx, ny, nsz) in tr["per_glyph"].items():
            cands = by_key.get((kx, ky))
            if not cands:
                continue
            g = cands[0]
            scale = nsz / max(g["size"], 0.1)
            old_w = max(0.5, g["x1"] - g["x0"])
            old_h = max(0.5, g["y1"] - g["y0"])
            asc = max(0.0, g["oy"] - g["y0"]) * scale
            desc = max(0.0, g["y1"] - g["oy"]) * scale
            moved.append((
                0.5 * (g["x0"] + g["x1"]),
                0.5 * (g["y0"] + g["y1"]),
                nx,
                ny - asc,
                nx + old_w * scale,
                ny + max(desc, 0.14 * nsz if _is_cjk(g["ch"]) else 0.0),
                g["ch"],
            ))
    return moved


def sync_moved_links(page, moved_glyphs: list[tuple]) -> int:
    """Shift LINK_GOTO rectangles whose glyphs were relocated by table_cells."""
    if not moved_glyphs:
        return 0
    updated = 0
    for link in page.get_links():
        if link.get("kind") != pymupdf.LINK_GOTO:
            continue
        rect = link.get("from")
        if rect is None:
            continue
        cur_txt = page.get_textbox(rect + (-1.0, -1.0, 1.0, 1.0)).strip()
        hits = [
            mg for mg in moved_glyphs
            if rect.x0 - 1.5 <= mg[0] <= rect.x1 + 1.5
            and rect.y0 - 1.5 <= mg[1] <= rect.y1 + 1.5
        ]
        if not hits:
            continue
        new_rect = pymupdf.Rect(
            min(mg[2] for mg in hits) - 0.5,
            min(mg[3] for mg in hits) - 0.5,
            max(mg[4] for mg in hits) + 0.5,
            max(mg[5] for mg in hits) + 0.5,
        )
        if new_rect.is_empty:
            continue
        new_txt = page.get_textbox(new_rect + (-0.5, -0.5, 0.5, 0.5)).strip()
        if not new_txt:
            continue
        shifted = abs(new_rect.x0 - rect.x0) >= 2.0 or abs(new_rect.y0 - rect.y0) >= 2.0
        if not cur_txt or (shifted and len(hits) >= 2 and len(new_txt) > len(cur_txt)):
            link["from"] = new_rect
            page.update_link(link)
            updated += 1
    return updated


def fix_page(data: bytes, source_page, target_page, *, moved_out: list | None = None) -> tuple[bytes, int, list[dict]]:
    """Enforce cell geometry constraints for ruled/booktabs tables on one page."""
    if source_page is None or not data or b"BT" not in data:
        return data, 0, []
    transforms, unresolved = _glyph_transforms_for_table(source_page, target_page)
    import table_metrics
    transforms = table_metrics.protect_header_tokens(source_page, target_page, transforms)
    if not transforms:
        return data, 0, unresolved
    moved = _attach_moved_glyphs(transforms, source_page, target_page) if moved_out is not None else []
    updated, edits = _apply_per_glyph_transforms(data, target_page.rect.height, transforms)
    if edits and moved_out is not None and moved:
        moved_out.extend(moved)
    return updated, edits, unresolved


def center_ruled_labels(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Re-center a shorter translated label in a cell that infer_tables did not see.

    Word draws the rules of a table cell by cell, so narrow columns have no rule
    long enough for the grid. The cell is measured directly: a rule right above,
    vertical rules at the sides (or the end of that rule), one source line set
    in its middle, and one translated line starting where the source did.
    """
    if source_page is None or not data or b"BT" not in data:
        return data, 0
    flat, upright = [], []
    for dr in source_page.get_drawings():
        r = dr["rect"]
        if r.width >= 12.0 and r.height <= 2.5:
            flat.append((r.x0, r.x1, 0.5 * (r.y0 + r.y1)))
        elif r.height >= 8.0 and r.width <= 2.5:
            upright.append((0.5 * (r.x0 + r.x1), r.y0, r.y1))
    if not flat or not upright:
        return data, 0
    grids = infer_tables(source_page)
    words = [w for w in source_page.get_text("words")]
    glyphs = [g for g in _target_glyphs(target_page) if g["ch"].strip()]
    moves, seen = [], set()
    for x0, x1, y in flat:
        first = [w for w in words if x0 - 1.0 <= 0.5 * (w[0] + w[2]) <= x1 + 1.0 and 0 < 0.5 * (w[1] + w[3]) - y < 14.0]
        if not first:
            continue
        cy = 0.5 * (first[0][1] + first[0][3])
        em = first[0][3] - first[0][1]
        if any(t.x0 - 2 <= 0.5 * (x0 + x1) <= t.x1 + 2 and t.y0 - 2 <= cy <= t.y1 + 2 for t in grids):
            continue
        sides = [v[0] for v in upright if v[1] - 1 <= cy <= v[2] + 1]
        left = max([v for v in sides if v <= x0 + 1.5], default=None)
        right = min([v for v in sides if v >= x1 - 1.5], default=None)
        # At least one side must be ruled; the other may end with the rule above.
        left = x0 if left is None or x0 - left > 2.0 else left
        right = x1 if right is None or right - x1 > 2.0 else right
        if not any(abs(v - e) < 0.1 for v in sides for e in (left, right)):
            continue
        if any(left + 2.0 < v < right - 2.0 for v in sides):
            continue
        row = [w for w in words if left < 0.5 * (w[0] + w[2]) < right and abs(0.5 * (w[1] + w[3]) - cy) < 0.3 * em]
        sx0, sx1 = min(w[0] for w in row), max(w[2] for w in row)
        if sx0 < left - 0.5 or sx1 > right + 0.5 or abs((sx0 + sx1) - (left + right)) > 3.0:
            continue
        cell = [g for g in glyphs if left - 1 < 0.5 * (g["x0"] + g["x1"]) < right + 1
                and abs(0.5 * (g["bb"][1] + g["bb"][3]) - cy) < 0.6 * em]
        if not cell or not any(_is_cjk(g["ch"]) for g in cell):
            continue
        base = max(cell, key=lambda g: g["size"])
        if any(abs(g["oy"] - base["oy"]) > 0.35 * base["size"] for g in cell):
            continue
        tx0, tx1 = min(g["bb"][0] for g in cell), max(g["bb"][2] for g in cell)
        dx = 0.5 * (left + right) - 0.5 * (tx0 + tx1)
        if abs(tx0 - sx0) > 1.5 or not 1.0 < dx < 0.5 * (right - left) or tx1 + dx > right:
            continue
        pts = frozenset((round(g["ox"], 1), round(g["oy"], 1)) for g in cell)
        if pts & seen:
            continue
        seen |= pts
        moves.append((dx, 0.0, lambda x, y, _sz, pset=pts: glyph_keys.among(x, y, pset)))
    if not moves:
        return data, 0
    from reflow import _apply_glyph_moves
    return _apply_glyph_moves(data, target_page.rect.height, moves)
