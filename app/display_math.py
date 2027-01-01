"""Protect standalone equations before BabelDOC composes paragraphs.

Work in unrotated top-down page points. Existing isolated displays can have
small overlapping inline formula hints. Consolidate only after recovering an
independent math band from the source. No PDF content or text is rewritten.
"""
from __future__ import annotations

import re
from statistics import median
from typing import NamedTuple

import pymupdf as fitz


class _Glyph(NamedTuple):
    char: str
    x: float
    y: float
    size: float
    box: tuple
    math: bool
    mono: bool


_MATH_FONT = re.compile(r'math|symbol|^(?:cmmi|cmsy|cmex|txsy|txmi|txex|msam|msbm)', re.I)
_RELATIONS = set('=≡≠≈≤≥∝∼∈↔→←⇒⇔≔')
_OPERATORS = set('+−±×÷∑∏∫√∂∇⊤⊗⋅∥∞∩∪∧∨∓∗')
_LABEL = re.compile(r'\((?:[A-Za-z]\.)?\d+(?:\.\d+)*[a-z]?\)$')


def _glyphs(page):
    for span in page.get_texttrace():
        if span.get('type') == 3 or span.get('opacity', 1) == 0:
            continue
        font = span['font'].split('+')[-1]
        math = bool(_MATH_FONT.search(font))
        mono = bool(span.get('flags', 0) & 8) or 'mono' in font.lower() or 'courier' in font.lower()
        horizontal = span.get('dir', (1, 0))[0] > .99 and not span.get('wmode')
        for code, _, (x, y), box in span['chars']:
            if not 0 <= code <= 0x10ffff or chr(code).isspace() or span['size'] <= 0:
                continue
            ch = chr(code)
            yield _Glyph(ch, x, y, span['size'], tuple(box),
                         math or 0x1d400 <= code <= 0x1d7ff or 0x370 <= code <= 0x3ff,
                         mono or not horizontal)


def _columns(gs, width, em):
    """Split only at a persistent interior gutter, never at one row's gap."""
    step = max(1., em / 3)
    bins = [0] * (int(width / step) + 1)
    for g in gs:
        a, b = int(g.box[0] / step), int(g.box[2] / step)
        for i in range(max(a, 0), min(b + 1, len(bins))):
            bins[i] += 1
    # Headers can cross the gutter. Both sides must be populated on several
    # shared baselines, unlike the indents and tags of a centered equation.
    runs = []
    for i, n in enumerate(bins):
        if n > max(1, len(gs) // 1100) or not .3 < i * step / width < .7:
            continue
        if not runs or runs[-1][-1] + 1 != i:
            runs.append([])
        runs[-1].append(i)
    for run in sorted(runs, key=len, reverse=True):
        if len(run) * step < 1.45 * em:
            break
        cut = (run[0] + run[-1] + 1) * step / 2
        sides = [[g for g in gs if (g.x < cut) == left] for left in (True, False)]
        shared = [{int(g.y / (2 * em)) for g in side if g.char.isalpha() and not g.math}
                  for side in sides]
        if len(shared[0] & shared[1]) >= 4 and min(map(len, sides)) >= .15 * len(gs):
            return sides
    return [gs]


def _rows(gs, em):
    rows = []
    for g in sorted(gs, key=lambda c: c.y):
        if not rows or g.y - rows[-1][0].y > em * .21:
            rows.append([])
        rows[-1].append(g)
    return [sorted(row, key=lambda g: g.x) for row in rows]


def _prose(row, em):
    text = ''.join(g.char if g.char.isalpha() and not g.math and g.size >= .81 * em else ' '
                   for g in row)
    words = list(re.finditer(r'[^\W\d_]{2,}', text))
    # Short upright operators can be embedded in a display. Ordinary words,
    # including sentences with many inline equations, form hard boundaries.
    raw = ''.join(g.char for g in row)
    if (any(g.mono or g.char in '•。；，' or '\u3400' <= g.char <= '\u9fff' for g in row)
            or re.match(r'^\d+[:：]', raw) or raw.endswith((':', ';')) or '//' in raw):
        return True
    for match in words:
        word = match.group()
        # A short upright name between math glyphs may be a function. Reject
        # leading/trailing ordinary words even when the rest is all symbols.
        if word.isupper() and len(word) <= 3:
            continue
        if word in {'sin', 'cos', 'tan', 'log', 'exp', 'min', 'max', 'lim', 'det', 'tr', 'var',
                    'sinh', 'cosh', 'tanh', 'asinh', 'acosh', 'atanh', 'median', 'limsup', 'liminf'}:
            continue
        if (len(word) <= 3 and match.start() > 0 and match.end() < len(row)
                and row[match.start()-1].math and row[match.end()].char in '([{'):
            continue
        return True
    return False


def _bands(gs, em):
    rows = _rows(gs, em)
    prose = [row[0].y for row in rows if _prose(row, em)]
    band = []
    for row in rows:
        y = row[0].y
        if any(-.73 * em < y - base < .55 * em for base in prose):
            if band:
                yield band
                band = []
            continue
        if band and y - band[-1][0].y > 1.85 * em:
            yield band
            band = []
        band.append(row)
    if band:
        yield band


def _tagged_bands(side, em):
    """Separate aligned numbered derivations before applying the height limit."""
    for rows in _bands(side, em):
        tags = []
        for row in rows:
            label = _LABEL.search(''.join(g.char for g in row))
            if label and label.start() and row[label.start()].x - row[label.start()-1].box[2] > em:
                tags.append(row[label.start()])
        if (len(tags) < 2 or max(g.x for g in tags) - min(g.x for g in tags) > em
                or any(b.y - a.y < 2*em for a, b in zip(tags, tags[1:]))):
            yield rows
            continue
        start = 0
        for a, b in zip(tags, tags[1:]):
            # Tall TeX brackets have an origin at the top of the glyph.
            cut = (a.y + b.y) / 2 - .25*em
            end = next((i for i in range(start, len(rows))
                        if median((g.box[1]+g.box[3])/2 for g in rows[i]) > cut), len(rows))
            if end > start:
                yield rows[start:end]
            start = end
        if start < len(rows):
            yield rows[start:]


def _rules(page, em):
    """Horizontal strokes, filled strips and inline TeX image-mask rules."""
    for kind, rect, *_ in page.get_bboxlog():
        if kind not in ('fill-path', 'fill-imgmask'):
            continue
        r = fitz.Rect(rect)
        # bboxlog expands strokes by the miter limit. Use the actual paths below.
        if r.height <= .18 * em and .4 * em <= r.width <= 18 * em:
            yield r
    for path in page.get_drawings():
        r = fitz.Rect(path['rect'])
        if path['type'] == 's' and r.height <= .1 * em and .4 * em <= r.width <= 18 * em:
            yield r + (0, -.15, 0, .15)


def _candidate(rows, em, rules):
    # Preserve standalone equation numbers in the engine's separate caption
    # boxes. Never use the number as evidence that arbitrary text is math.
    gs = []
    for row in rows:
        m = _LABEL.search(''.join(g.char for g in row))
        if m and (not m.start() or row[m.start()].x - row[m.start()-1].box[2] >= .7 * em):
            row = row[:m.start()]
        gs.extend(row)
    if len(gs) < 6 or any(g.mono for g in gs):
        return None
    r = fitz.Rect(gs[0].box)
    for g in gs[1:]:
        r.include_rect(g.box)
    if r.width < 3 * em or r.height > 12 * em:
        return None
    relations = sum(g.char in _RELATIONS for g in gs)
    ops = sum(g.char in _OPERATORS for g in gs)
    math = sum(g.math and g.char not in _OPERATORS and g.char not in _RELATIONS for g in gs)
    if not relations or math + ops < 3 or (math + ops + relations) < .22 * len(gs):
        return None
    if any(g.char == '←' for g in gs) and any(g.char == ';' for g in gs):
        return None
    # A rule is only a fraction bar if there are symbols on both sides of it.
    fraction = False
    for rule in rules:
        if not r.intersects(rule) or rule.x0 < r.x0 - em or rule.x1 > r.x1 + em:
            continue
        mid = (rule.y0 + rule.y1) / 2
        offsets = [(g.box[1] + g.box[3]) / 2 - mid for g in gs if rule.x0 <= g.x <= rule.x1]
        if any(-1.5 * em < y < -.13 * em for y in offsets) and any(.13 * em < y < 1.5 * em for y in offsets):
            fraction = True
            r.include_rect(rule)
    if not fraction and (math < 3 or (ops == 0 and math < 6)):
        return None
    return r + (-.4, -.4, .4, .4), fraction


def _rect(box):
    return fitz.Rect([c[1] for c in box[0]])


def _clear_descenders(r, merged, rows, side, em):
    """Limit upward expansion when a prose baseline has no layout box.

    A tall radical can have a font envelope well above the actual ink.
    Keep its center, but don't acquire descenders on the preceding line.
    """
    if not merged:
        return r
    old_top = min(_rect(b).y0 for b in merged)
    if old_top <= r.y0:
        return r
    members = {g for row in rows for g in row}
    previous = [g for g in side if g not in members and not g.math and not g.mono
                and r.x0 <= g.x < r.x1 and .78*em < g.size < 1.25*em
                and r.y0-.4*g.size < g.y < r.y0 and g.char.isalpha()]
    if len(previous) < 4:
        return r
    limit = min(old_top, max(g.y+.38*g.size for g in previous))
    if any((g.box[1]+g.box[3])/2 <= limit for g in members):
        return None
    return fitz.Rect(r.x0, limit, r.x1, r.y1)


def _protect(page, boxes):
    gs = list(_glyphs(page))
    if len(gs) < 6 or not any(g.char in _RELATIONS for g in gs):
        return boxes
    em = median(g.size for g in gs)
    rules = list(_rules(page, em))
    result = list(boxes)
    for side in _columns(gs, page.rect.width, em):
        for rows in _tagged_bands(side, em):
            candidate = _candidate(rows, em, rules)
            if not candidate:
                continue
            r, fraction = candidate
            r &= page.rect
            # Existing math boxes can have padding outside the tight glyph
            # envelope. Retain that padding and avoid crossing a model boundary.
            merged = [b for b in result if b[2] == 'isolate_formula' and
                      (r & _rect(b)).get_area() > .8 * _rect(b).get_area()]
            if len(merged) > 1 and any(not _rect(b).intersects(_rect(merged[0])) for b in merged[1:]):
                continue
            if not merged:
                # Without model support require a separate tag, a stacked
                # fraction or an independently centered dense math row.
                center = (min(g.x for g in side) + max(g.box[2] for g in side)) / 2
                tagged = any(_LABEL.search(''.join(g.char for g in row)) for row in rows)
                if not fraction and not tagged and abs((r.x0 + r.x1) / 2 - center) > 2 * em:
                    continue
            for b in merged:
                r.include_rect(_rect(b))
            r = _clear_descenders(r, merged, rows, side, em)
            if r is None or r.is_empty or r.height > 12.5 * em:
                continue
            remove = list(merged)
            for b in result:
                br = _rect(b)
                if b in merged or not br.intersects(r):
                    continue
                if b[2] == 'formula' and (r + (-1, -1, 1, 1)).contains(br):
                    remove.append(b)
                    continue
                if b[2] == 'plain text' and (r + (-1, -1, 1, 1)).contains(br):
                    remove.append(b)
                    continue
                # The model may already overlap a neighboring isolated tag.
                # Preserve the tag independently and never enlarge this overlap.
                if b[2] == 'isolate_formula' and any(_rect(old).contains(r & br) for old in merged):
                    continue
                # Adjacent numbered displays can share a fraction of a point
                # of padding. Trim only empty padding, never a glyph centre.
                if (not merged and b[2] == 'isolate_formula' and fraction
                        and 0 < r.y1 - br.y0 < .12 * em
                        and all((g.box[1]+g.box[3])/2 < br.y0-.2 for row in rows for g in row)):
                    r.y1 = br.y0 - .1
                    continue
                if b[2] == 'formula_caption':
                    continue
                if b[2] == 'plain text' and (r & br).height < .3 * em:
                    # The native classifier uses ink descenders, not centers.
                    # Expanding into prose can detach g, commas, and brackets.
                    if any(_rect(old).contains(r & br) for old in merged):
                        continue
                break
            else:
                # The padded region must not acquire any foreign glyph centers.
                members = {g for row in rows for g in row}
                if any(g not in members and ((g.box[0]+g.box[2])/2, (g.box[1]+g.box[3])/2) in r for g in gs):
                    continue
                new = (tuple((64, float(v)) for v in r), .995, 'isolate_formula')
                at = next((i for i, b in enumerate(result) if b in remove), len(result))
                result = [b for b in result if b not in remove]
                result.insert(at, new)
    return result


def protect(page, boxes):
    """Return native layout boxes. Unsupported or unreadable pages pass through."""
    if getattr(page, 'rotation', 0):
        return boxes
    try:
        return _protect(page, boxes)
    except (AttributeError, IndexError, TypeError, ValueError, RuntimeError, ZeroDivisionError):
        return boxes
