"""Conservative, source-anchored corrections for dense numeric tables."""
from __future__ import annotations

from collections import Counter
import re

import table_cells as tc

_NUMBER = re.compile(r"[+−-]?(?:[0-9]+\.[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)")
_IDENT = re.compile(r"[a-zA-Z][a-zA-Z0-9]*(?:[+_-][a-zA-Z0-9]+)*")


def _cx(w):
    return (w[0] + w[2]) * 0.5


def _cy(w):
    return (w[1] + w[3]) * 0.5


def _pt(g):
    return round(g['ox'], 1), round(g['oy'], 1)


def _glyphs(word, glyphs):
    # Only accept an entire, unambiguous horizontal word. Never select by
    # the left edge alone: numeric suffixes and superscripts are not cells.
    hits = [g for g in glyphs if word[0] <= _cx(g['bb']) <= word[2]
            and word[1] <= _cy(g['bb']) <= word[3]]
    hits.sort(key=lambda g: g['ox'])
    if ''.join(g['ch'] for g in hits) != word[4] or not hits:
        return []
    if any(abs(g['oy'] - hits[0]['oy']) > .15 or abs(g['size'] - hits[0]['size']) > .1 for g in hits):
        return []
    return hits


def _inside(words, table, lo, hi):
    return [w for w in words if table.x0 <= _cx(w) <= table.x1 and lo < _cy(w) < hi]


def _method(text):
    # Parenthetic qualifiers can be translated, but the identifier preceding
    # them must be the same complete lexical token on both pages.
    if re.fullmatch(r'\([a-zA-Zµμ]{1,6}\)', text):
        return text
    name = re.split(r'[（(]', text, maxsplit=1)[0].replace('‑', '-')
    if len(name) >= 3 and _IDENT.fullmatch(name) and sum(c.isupper() for c in name) >= 2:
        return name
    return None


def _crossed_subheaders(table, rules, src, tgt, glyphs, transforms):
    """Veto re-stacking aligned subcolumns through a partial grouping rule."""
    lo, hi = table.ys[:2]
    for rect in rules:
        y = (rect.y0 + rect.y1) / 2
        if not (lo < y < hi and table.x0 <= rect.x0 < rect.x1 <= table.x1
                and rect.width < .9 * (table.x1-table.x0)):
            continue
        # A title and two independently aligned lower labels distinguish a
        # group from a lone heading or an underline in ordinary text.
        if not any(rect.x0 < _cx(w) < rect.x1 and _cy(w) < y for w in src):
            continue
        lower = [w for w in tgt if rect.x0 < _cx(w) < rect.x1 and _cy(w) > y
                 and any(y < _cy(s) and abs(_cy(s)-_cy(w)) < .5*(s[3]-s[1])
                         and abs(s[0]-w[0]) < .5*(s[3]-s[1]) for s in src)]
        if len(lower) < 2 or max(w[0] for w in lower)-min(w[0] for w in lower) < .3*rect.width:
            continue
        # Use the actual glyph top relative to its baseline, not the font
        # ascender: loose CJK line boxes alone do not constitute a collision.
        for g in glyphs:
            if not (y < g['y0'] < hi and rect.x0 <= g['ox'] <= rect.x1 and g['size'] > 0):
                continue
            if not any(w[0] <= _cx(g['bb']) <= w[2] and w[1] <= _cy(g['bb']) <= w[3] for w in lower):
                continue
            for idx, tr in enumerate(transforms):
                dest = tr['per_glyph'].get(_pt(g))
                if dest and rect.x0 <= dest[0] <= rect.x1 and dest[1] + (g['y0']-g['oy'])*dest[2]/g['size'] <= y:
                    yield idx


def protect_header_tokens(source_page, target_page, transforms):
    """Discard a cell transform if its boundary cuts a complete identifier.

    Treat each proposed cell transform as atomic, including its subheader.
    A uniform move or resize of an entire identifier remains allowed.
    """
    if not transforms or source_page is None:
        return transforms
    tables = tc.infer_tables(source_page)
    if not tables:
        return transforms
    sw, tw = source_page.get_text('words'), target_page.get_text('words')
    glyphs = tc._target_glyphs(target_page)
    reject = set()
    rules = [dr['rect'] for dr in source_page.get_drawings()
             if dr['rect'].width > 15 and dr['rect'].height < 1.0]
    for table in tables:
        lo, hi = table.ys[:2]
        src = _inside(sw, table, lo, hi)
        tgt = _inside(tw, table, lo, hi)
        reject.update(_crossed_subheaders(table, rules, src, tgt, glyphs, transforms))
        source_names = Counter(_method(s[4]) for s in src)
        target_names = Counter(_method(t[4]) for t in tgt)
        for w in tgt:
            name = _method(w[4])
            if not name:
                continue
            # Translation can shift an entire run of method names. A unique
            # identifier on both sides needs no horizontal proximity guess.
            unique = source_names[name] == target_names[name] == 1
            if not any(_method(s[4]) == name and abs(_cy(s)-_cy(w)) < 5
                       and (unique or abs(s[0]-w[0]) < 2*(s[3]-s[1])) for s in src):
                continue
            gs = _glyphs(w, glyphs)[:len(name)]
            if not gs:
                continue
            pts = {_pt(g) for g in gs}
            for idx, tr in enumerate(transforms):
                touched = pts.intersection(tr['per_glyph'])
                if touched and touched != pts:
                    reject.add(idx)
        # A source-aligned uncertainty following ± is part of a pair. A
        # guessed gutter can group this pair with the independent left stub;
        # stacking that pseudo-cell then shrinks or displaces intact values.
        if not table.has_vrules:
            body = _inside(tw, table, hi, table.y1)
            for sign in (w for w in body if w[4] == '±'):
                adjacent = [w for w in body if _NUMBER.fullmatch(w[4]) and
                            0 <= w[0]-sign[2] < .6*(sign[3]-sign[1]) and abs(_cy(w)-_cy(sign)) < 1]
                if len(adjacent) != 1:
                    continue
                value = adjacent[0]
                if not all(any(s[4] == w[4] and max(abs(s[k]-w[k]) for k in range(4)) < .25
                               for s in sw) for w in (sign, value)):
                    continue
                pts = {_pt(g) for g in _glyphs(value, glyphs)}
                for idx, tr in enumerate(transforms):
                    if pts.intersection(tr['per_glyph']):
                        reject.add(idx)
    return [tr for i, tr in enumerate(transforms) if i not in reject]


def _numeric_plans(src, tgt, glyphs):
    """Require independent evidence of dense rows, repeated column anchors,
    exact identity and safe room before moving an individual metric.
    """
    nums = [w for w in src if _NUMBER.fullmatch(w[4])]
    if len(nums) < 6:
        return
    for s in nums:
        height = s[3]-s[1]
        row = [w for w in nums if abs(_cy(w)-_cy(s)) < .55*height]
        if len(row) < 4 or sum(w[4] == s[4] for w in row) != 1:
            continue
        if not any(abs(w[2]-s[2]) < 1 and abs(_cy(w)-_cy(s)) > .75*height for w in nums):
            continue
        matches = [w for w in tgt if w[4] == s[4] and abs(_cy(w)-_cy(s)) < .55*height]
        if len(matches) != 1:
            continue
        t = matches[0]
        dx = _cx(s)-_cx(t)
        if abs(dx) > height:
            continue
        # Body metrics are standalone columns, not part of prose or a formula.
        if any(w is not s and abs(_cy(w)-_cy(s)) < .55*height and
               w[0] < s[2]+.4*height and w[2] > s[0]-.4*height for w in src):
            continue
        sw, tw = s[2]-s[0], t[2]-t[0]
        if not .7*sw <= tw <= 1.15*sw:
            continue
        # The target font can have a different advance. Restore occupied width
        # only for severe shrinkage; avoid inflating unaffected numbers.
        scale = sw/tw if tw < .88*sw else 1.0
        if abs(dx) < 3.5 and scale == 1.0:
            continue
        gs = _glyphs(t, glyphs)
        if not gs or gs[0]['size'] >= .93*height:
            continue
        if scale != 1 and gs[0]['size'] >= .78*height:
            continue
        left, right = _cx(s)-tw*scale/2, _cx(s)+tw*scale/2
        if any(w is not t and w[0] < right+.2*height and w[2] > left-.2*height
               and abs(_cy(w)-_cy(t)) < .75*height for w in tgt):
            continue
        # Align to the row's original baseline only when restoring small type.
        # A simple shift must preserve the translated row's shared baseline.
        yield s, gs, scale, _cx(t)


def fix_page(data: bytes, source_page, target_page) -> tuple[bytes, int]:
    """Return revised stream and glyph count. target_page must reflect data."""
    if not data or source_page is None or b'BT' not in data:
        return data, 0
    tables = tc.infer_tables(source_page)
    if not tables:
        return data, 0
    src, tgt = source_page.get_text('words'), target_page.get_text('words')
    glyphs = tc._target_glyphs(target_page)
    counts = Counter(map(_pt, glyphs))
    original = tc._target_glyphs(source_page)
    plans = []
    for table in tables:
        lo, hi = table.ys[1], table.y1
        for s, gs, scale, center in _numeric_plans(_inside(src, table, lo, hi),
                                                  _inside(tgt, table, lo, hi), glyphs):
            ref = _glyphs(s, original)
            if not ref or any(counts[_pt(g)] != 1 for g in gs):
                continue
            if scale != 1 and abs(ref[0]['oy']-gs[0]['oy']) > 1.5:
                continue
            per = {_pt(g): (_cx(s)+(g['ox']-center)*scale,
                            ref[0]['oy'] if scale != 1 else g['oy'],
                            g['size']*scale) for g in gs}
            plans.append({'match_pts': frozenset(per), 'per_glyph': per})
    if not plans:
        return data, 0
    result, edits = tc._apply_per_glyph_transforms(data, target_page.rect.height, plans)
    if edits != sum(len(t['per_glyph']) for t in plans):
        return data, 0
    return result, edits
