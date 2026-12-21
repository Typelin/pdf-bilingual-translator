"""Bind independently clipped URI strokes to their rewrapped visible label."""
from collections import defaultdict
import re

from legal_layout import _glyphs, _inside, _runs, _text


# Only the isolated, reflected writer path. No arbitrary content, text, forms,
# shared graphics state or other objects inside the clip are accepted.
_N = rb'-?(?:\d{1,6}(?:\.\d{1,9})?|\.\d{1,9})'
_STROKE = re.compile(
    rb'(?<!\S)q n 1 0 0 -1 (' + _N + rb') (' + _N + rb') cm '
    rb'((?:' + _N + rb' ){4}k ((?:' + _N + rb' ){4}K [012] J (' + _N + rb') w ))'
    rb'(?:(' + _N + rb' ' + _N + rb' m (?:' + _N + rb' ' + _N + rb' l ){5})'
    rb'|(' + _N + rb') (' + _N + rb') (' + _N + rb') (' + _N + rb') re )W\* n '
    rb'(' + _N + rb') (' + _N + rb') m (' + _N + rb') \12 l S n Q(?!\S)')


def _paths(data, height):
    for m in _STROKE.finditer(data):
        tx, ty, _, _, width, clip, rx, ry, rw, rh, a, y, b = m.groups()
        a, y, b = map(float, (a, y, b))
        if not (.1 <= float(width) <= 1 and a < b):
            continue
        if clip is not None:
            pts = list(map(float, re.findall(_N, clip)))
            if not (pts[1] == pts[7] == y
                    and pts[::2] == [a, a, b, b, b, a] and pts[3] == pts[5] < y < pts[9] == pts[11]
                    and .1 < pts[9]-pts[3] <= 4):
                continue
        else:
            cx, cy, cw, ch = map(float, (rx, ry, rw, rh))
            if cw < 0:
                cx += cw; cw = -cw
            if ch < 0:
                cy += ch; ch = -ch
            if not (abs(cx - a) <= .1 and abs((cx + cw) - b) <= .1
                    and cy < y < cy + ch and .1 < ch <= 4):
                continue
        yield m, a+float(tx), b+float(tx), height-float(ty)+y


def _segments(boxes, uri, paths, rules, src, tgt):
    hits = []
    labels = []
    offsets = []
    for box in sorted(boxes, key=lambda r: r.y0):
        gs = [g for g in src if _inside(g, box)]
        if not gs or any(abs(g.y-gs[0].y) > .2 for g in gs):
            return
        label = _text(gs).rstrip()
        if not label or re.search(r'\s', label):
            return
        found = [(m, y) for m, x, end, y in paths
                 if abs(x-box.x0) < .15 and abs(end-box.x1) < .15 and .2 < y-gs[0].y < .25*gs[0].size]
        if len(found) != 1:
            return
        m, y = found[0]
        if sum(abs(r.y0-y)<.1 and abs(r.x0-box.x0)<.15 and abs(r.x1-box.x1)<.15 for r in rules) != 1:
            return
        hits.append(m)
        labels.append(label)
        offsets.append((y-gs[0].y)/gs[0].size)
    label = ''.join(labels)
    if (len({m[4] for m in hits}) != 1 or len(set(hits)) != len(hits)
            or not 24 <= len(label) <= 256 or not uri.casefold().endswith(label.casefold())):
        return
    text = _text(tgt)
    if text.count(label) != 1:
        return
    start = text.index(label)
    glyphs = tgt[start:start+len(label)]
    if len({(g.font, g.color, round(g.size, 2)) for g in glyphs}) != 1:
        return
    runs = _runs(glyphs)
    em = glyphs[0].size
    if (not 1 <= len(runs) <= 6 or any(len(row)<2 for row in runs)
            or any(not .95*em < b[0].y-a[0].y < 2*em for a,b in zip(runs,runs[1:]))):
        return
    segments = []
    for row in runs:
        x, end = row[0].x, row[-1].x + row[-1].w
        y = row[0].y + em * sum(offsets)/len(offsets)
        if (x < min(b.x0 for b in boxes)-2*em or end > max(b.x1 for b in boxes)+2*em
                or not min(b.y0 for b in boxes)-3*em < y < max(b.y1 for b in boxes)+3*em
                or any(abs(b.x-a.x-a.w) > .18*em for a,b in zip(row,row[1:]))
                or any(not start <= i < start+len(label) and g.ch.strip() and g.x+g.w > x+.1
                       and g.x < end-.1 and -.14*g.size < g.y-y < .88*g.size for i,g in enumerate(tgt))):
            return
        segments.append((x, end, y))
    return hits, segments


def relocate(data, source, target):
    """Only replace a complete set of witnessed URI decorations; never move text."""
    if b'W* n ' not in data or source.rotation or target.rotation or source.rect != target.rect:
        return data, 0
    height = target.rect.height
    paths = list(_paths(data, height))
    if len(paths)<2:
        return data, 0
    groups = defaultdict(list)
    for link in source.get_links():
        uri = link.get('uri') or ''
        if uri.startswith(('https://', 'http://')):
            groups[uri].append(link['from'])
    edits = {}
    rules = [d['rect'] for d in source.get_drawings() if d['type']=='s' and d['rect'].height<.1]
    # The writer carries discretionary breaks until after reflow. Compare
    # visible URI glyphs without changing the stream or discarding spaces.
    src = _glyphs(source)
    tgt = [g for g in _glyphs(target) if g.ch != '\u200b']
    for uri, boxes in groups.items():
        if not 2 <= len(boxes) <= 6:
            continue
        pair = _segments(boxes, uri, paths, rules, src, tgt)
        if not pair:
            continue
        matches, segments = pair
        if edits.keys() & set(matches):
            return data, 0
        replacement = []
        for a,b,y in segments:
            if not 0 <= a < b <= target.rect.width or not 0 < y < height:
                return data, 0
            # Keep original line width and CMYK stroke; clip the cap at each edge.
            replacement.append(b'q n 1 0 0 -1 0 %.5f cm ' % height + matches[0][3] +
                               b'%.5f %.5f %.5f 2 re W* n %.5f %.5f m %.5f %.5f l S n Q' %
                               (a,y-1,b-a,a,y,b,y))
        edits.update(dict.fromkeys(matches,b''))
        edits[matches[0]] = b' '.join(replacement)
    for m in sorted(edits,key=lambda m:m.start(),reverse=True):
        data = data[:m.start()] + edits[m] + data[m.end():]
    return data, len(edits)
