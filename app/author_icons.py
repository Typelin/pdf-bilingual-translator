"""Repair omitted vector author badges without importing any page text.

The source URI binds a small, nested vector drawing to an adjacent surname
and affiliation mark. Match those marks independently of author order. If the
badge no longer fits after the name, a clear line-leading margin is acceptable;
never obscure neighboring text, move a surviving badge, or shrink its paths.
"""
from __future__ import annotations

import re
import unicodedata

import pymupdf as fitz


_ID = re.compile(r'https?://orcid\.org/(?:\d{4}-){3}\d{3}[\dX]/?', re.I)
_AUTHOR = re.compile(r"(?<![\w'-])([^\W\d_]{3,}(?:[-’'][^\W\d_]+)*)\s*"
                     r'(\d+(?:\s*,\s*\d+)*)([∗*†‡]?)(?![\d∗*†‡]|\s*,\s*\d)')


def _lines(page, occupied=None):
    for block in page.get_text('rawdict', flags=0)['blocks']:
        for line in block.get('lines', ()):
            chars = [c for span in line['spans'] for c in span['chars']]
            # Even rotated text and compatibility characters whose normalization
            # changes length occupy space, though they cannot serve as anchors.
            if occupied is not None:
                occupied.extend(fitz.Rect(c['bbox']) for c in chars if not c['c'].isspace())
            if line['dir'][0] < .999:
                continue
            text = ''.join(unicodedata.normalize('NFKC', c['c']) for c in chars)
            if len(text) == len(chars):
                yield text, chars


def _authors(lines):
    for text, chars in lines:
        for match in _AUTHOR.finditer(text):
            first = match.start()
            last = match.end()-1
            name = match[1], ''.join(match[2].split()), match[3].replace('∗', '*')
            yield name, text[:first].strip(), fitz.Rect(chars[0]['bbox']).x0, \
                fitz.Rect(chars[last]['bbox']).x1, chars[first]['origin'][1]


def _layers(paths):
    """Accept two opaque vector fills only, not strokes or raster art."""
    for outer, inner in zip(paths, paths[1:]):
        box = outer['rect']
        if (not 3 <= box.width <= 20 or abs(box.width-box.height) > .3
                or inner['rect'] not in box or inner['rect'].is_empty
                or len(outer['items']) != 4 or any(op[0] != 'c' for op in outer['items'])
                or outer.get('fill') == inner.get('fill')):
            continue
        layers = outer, inner
        if all(layer['type'] == 'f' and layer.get('fill_opacity') == 1
               and len(layer.get('fill') or ()) == 3 and 1 <= len(layer['items']) <= 128
               and all(op[0] in ('c', 'l') for op in layer['items']) for layer in layers):
            yield layers


def _same(a, b):
    return all(x['fill'] == y['fill'] and len(x['items']) == len(y['items'])
               and all(m[0] == n[0] for m, n in zip(x['items'], y['items'])) for x, y in zip(a, b))


def _paint(page, layers, move):
    # Keep all subpaths of one fill together, including the mark's counters.
    shape = page.new_shape()
    for layer in layers:
        for op, *args in layer['items']:
            draw = shape.draw_bezier if op == 'c' else shape.draw_line
            draw(*(point + move for point in args))
        shape.finish(color=None, fill=layer['fill'], closePath=False, even_odd=layer['even_odd'])
    shape.commit(overlay=True)


def restore(original, page, links, rects) -> int:
    """Update translated link rectangles in place; return number of badges drawn."""
    ids = [i for i, link in enumerate(links) if _ID.fullmatch(link.get('uri') or '')
           and 3 <= link['from'].width <= 28 and 3 <= link['from'].height <= 28]
    if not ids or original.rotation or page.rotation or len(rects) != len(links):
        return 0
    source = list(_layers(original.get_drawings()))
    if not source:
        return 0
    paths = page.get_drawings()
    existing = list(_layers(paths))
    occupied = []
    raw = list(_lines(page, occupied))
    src, dst = list(_authors(_lines(original))), list(_authors(raw))
    for path in paths:
        pad = (path.get('width') or 0) / 2
        occupied.append(path['rect'] + (-pad, -pad, pad, pad))
    occupied.extend(fitz.Rect(img['bbox']) for img in page.get_image_info())
    occupied.extend(r for i, item in enumerate(rects) if i not in ids and item
                    for r in (item if isinstance(item, tuple) else [item]))
    claimed = set()
    proposals = []
    for i in ids:
        matches = [pair for pair in source if pair[0]['rect'] in links[i]['from']]
        if len(matches) != 1:
            continue
        art = matches[0]
        box = art[0]['rect']
        near = [a for a in src if -.2 <= box.x0-a[3] <= box.width*.45 and abs(box.y1-a[4]) < 2]
        if len(near) != 1:
            continue
        key, prefix, _, _, _ = near[0]
        candidates = [a for a in dst if a[0] == key]
        if len(candidates) != 1 or sum(a[0] == key for a in src) != 1:
            continue
        _, lead, start, end, baseline = candidates[0]
        # The line-leading fallback requires the *entire* prefix to be unchanged.
        # It cannot attach the mark before an earlier author on the same line.
        allow_left = bool(prefix and lead == prefix and not re.search(r'[,;\d、]', prefix))
        found = [pair[0]['rect'] for pair in existing if _same(art, pair)
                 and abs(pair[0]['rect'].y1-baseline) < 2 and (
                     -.2 <= pair[0]['rect'].x0-end < 3 or
                     (allow_left and -.2 <= start-pair[0]['rect'].x1 < 3))]
        if len(found) == 1:
            rects[i] = found[0]
            claimed.add(tuple(found[0]))
            continue
        if found:
            continue
        # Only reconstruct when given name / initials also match. A surname
        # and affiliation can identify an existing badge on a wrapped line.
        given = re.split(r'[,;、]|\band\b', prefix)[-1].strip()
        if not given or not re.search(r'(?<!\w)' + re.escape(given) + r'$', lead):
            continue
        positions = [end + 1]
        if allow_left:
            positions.append(start - box.width - 1)
        proposals.append((i, art, baseline, positions))
    count = 0
    for i, art, baseline, positions in proposals:
        # A matching loose drawing may already be this author's own icon.
        if any(_same(art, pair) and tuple(pair[0]['rect']) not in claimed for pair in existing):
            continue
        box = art[0]['rect']
        for x in positions:
            move = fitz.Point(x-box.x0, baseline-box.y1)
            target = box + (move.x, move.y, move.x, move.y)
            if target not in page.rect or any(target.intersects(r) for r in occupied):
                continue
            _paint(page, art, move)
            rects[i] = target
            occupied.append(target)
            count += 1
            break
    return count
