"""Restore source-backed runs in translated PDF text, before navigation is rebuilt."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import logging
import re

import pymupdf

log = logging.getLogger(__name__)

# Only accept independent, absolute, horizontal glyphs. Never edit images,
# clipping, forms, arbitrary text objects or multi-character show operations.
_GLYPH = re.compile(
    rb'(?<!\S)q(?:\s++|/[\w.-]++|[-.\d]++|\[[\s\d.-]*+\]|gs\b|[gG]\b|[rR][gG]\b|[kK]\b|[cC][sS]\b|[sS][cC][nN]?\b|[wjJMdi]\b|ri\b)*+'
    rb'BT\s*/[^\s]+\s+(?P<size>[.\d]+)\s+Tf\s+(?P<x>[-.\d]+)\s+(?P<y>[-.\d]+)\s+TD\s*'
    rb'(?:<[\da-fA-F]{2,4}>|\((?:\\(?:[0-7]{1,3}|.)|[^()\\]){1,2}\))\s*Tj\s*ET\s*Q\b')


@dataclass(frozen=True)
class Glyph:
    i: int
    ch: str
    x: float
    y: float
    w: float
    size: float
    font: str
    color: tuple


def _glyphs(page):
    out = []
    for s in page.get_texttrace():
        if s['type'] != 0 or s['dir'] != (1., 0.):
            continue
        for code, _, (x, y), box in s['chars']:
            if 0 <= code <= 0x10ffff:
                out.append(Glyph(len(out), chr(code), x, y, box[2]-box[0],
                                 s['size'], s['font'], tuple(s['color'])))
    return out


def _text(gs):
    return ''.join(g.ch for g in gs)


def _runs(gs):
    rows = []
    for g in gs:
        if (not rows or abs(g.y - rows[-1][0].y) > .35 or g.x < rows[-1][-1].x - .5
                or g.x > rows[-1][-1].x + rows[-1][-1].w + 1.6*g.size):
            rows.append([])
        rows[-1].append(g)
    return rows


def _duplicates(src, tgt, height):
    """One source line overprinted twice can lead to two differently translated footers."""
    sources = defaultdict(list)
    for row in _runs(g for g in src if height*.9 < g.y < height):
        if len(row) >= 10:
            key = (_text(row), round(row[0].x, 1), round(row[0].y, 1), row[0].font)
            sources[key].append(row)
    discard = set()
    for (text, x, y, _), originals in sources.items():
        if len(originals) != 2:
            continue
        digits = re.sub(r'\D', '', text)
        right = originals[0][-1].x + originals[0][-1].w
        rows = [r for r in _runs(g for g in tgt if abs(g.y-y) < .65*originals[0][0].size)
                if abs(r[0].x-x) < 1.0 and r[-1].x+r[-1].w <= right+5 and
                r[-1].x-x > .45*(right-x) and re.sub(r'\D', '', _text(r)) == digits]
        if len(rows) != 2 or abs(rows[0][0].y-rows[1][0].y) > 1.0:
            continue
        a, b = [re.sub(r'\s', '', _text(r)) for r in rows]
        if not a or not b or (a != b and (len(digits) < 6 or a[:3] != b[:3]
                                         or a[-6:] != b[-6:])):
            continue
        # Keep the foreground copy; an earlier one can be covered by intervening art.
        discard.update(g.i for g in rows[0])
    return discard


def _duplicate_periods(src, tgt):
    """Drop a redundant fullwidth period immediately after a formula-owned ASCII period."""
    src_text = _text(src)
    if re.search(r'\.[ \u00a0]?。', src_text):
        return set()
    discard = set()
    for i, g in enumerate(tgt):
        if g.ch != '。' or i == 0:
            continue
        j = i - 1
        while j >= 0 and tgt[j].ch in (' ', '\u00a0') and i - 1 - j < 1:
            j -= 1
        if j < 0:
            continue
        prev = tgt[j]
        if (prev.ch != '.' or not re.search(r'math', prev.font, re.I)
                or abs(prev.y - g.y) > .5
                or g.x - (prev.x + prev.w) > .9 * max(g.size, prev.size)):
            continue
        if j > 0 and tgt[j - 1].ch == '.':
            continue
        if i + 1 < len(tgt):
            nxt = tgt[i + 1]
            if nxt.ch not in (' ', '\u00a0') and ord(nxt.ch) < 0x2e80 and abs(nxt.y - g.y) <= .5:
                continue
        discard.add(g.i)
    return discard


def _inside(g, r):
    return r.x0 <= g.x + .5*g.w <= r.x1 and r.y0 <= g.y - .28*g.size <= r.y1


def _wrapped_urls(src, tgt, links, page):
    """Fit complete, uniquely identified URI runs to their original underlines."""
    groups = defaultdict(list)
    for link in links:
        if (link.get('uri') or '').lower().startswith(('https://','http://')):
            groups[link['uri']].append(link['from'])
    if not any(2<=len(boxes)<=6 for boxes in groups.values()):
        return {}
    lines = [d['rect'] for d in page.get_drawings() if d['type']=='s' and d['rect'].height<.1]
    text = _text(tgt)
    moves = {}
    for uri, boxes in groups.items():
        if not 2<=len(boxes)<=6:
            continue
        boxes = sorted(boxes,key=lambda r:r.y0)
        rows = [[g for g in src if _inside(g,b)] for b in boxes]
        if any(not r or not any(abs(ln.x0-b.x0)<.2 and abs(ln.x1-b.x1)<.2
                and .3<ln.y0-r[0].y<.25*r[0].size for ln in lines) for b,r in zip(boxes,rows)):
            continue
        labels = [_text(r).rstrip() for r in rows]
        label = ''.join(labels)
        if (not 24<=len(label)<=256 or label.casefold() not in uri.casefold() or
                not all(r and not re.search(r'\s',r) for r in labels) or
                any(not .9*a[0].size < b[0].y-a[0].y < 1.7*a[0].size for a,b in zip(rows,rows[1:]))):
            continue
        # BabelDOC sometimes emits a space at the source wrap; keep it at
        # the end of its line, never delete text or split a new URI segment.
        found = list(re.finditer(''.join('('+re.escape(part)+r'[ \u00a0]?)' for part in labels),text))
        if len(found)!=1:
            continue
        match = found[0]
        url = tgt[match.start():match.end()]
        if (len({g.font for g in url if g.ch.strip()})!=1 or
                any(abs(g.y-r[0].y)>3*r[0].size for k,r in enumerate(rows,1)
                    for g in tgt[match.start(k):match.end(k)]) or
                max(g.size for g in url)>1.1*rows[0][0].size):
            continue
        # Require damage: a fragmented run or a baseline miss on an actual
        # underline. A correctly aligned URI must be stable on a second pass.
        if all(abs(g.y-r[0].y)<.15 for k,r in enumerate(rows,1)
               for g in tgt[match.start(k):match.end(k)]):
            continue
        if any(g.color!=url[0].color for g in url if g.ch.strip()):
            continue
        measures = []
        for k,r in enumerate(rows,1):
            unit = sum(g.w/g.size for g in tgt[match.start(k):match.end(k)] if g.ch.strip())
            measures.append((r[len(labels[k-1])-1].x+r[len(labels[k-1])-1].w-r[0].x)/unit)
        fs = min(min(measures),rows[0][0].size)
        if fs<max(7,.85*rows[0][0].size) or max(measures)>1.2*fs:
            continue
        plans = {}
        for k,r in enumerate(rows,1):
            x = r[0].x
            for g in tgt[match.start(k):match.end(k)]:
                plans[g.i] = x,r[0].y,fs
                x += g.w*fs/g.size
        tail = tgt[match.end():match.end()+1]
        if tail and tail[0].ch in '，。.,；;' and abs(tail[0].y-url[-1].y)<.5:
            plans[tail[0].i] = x,rows[-1][0].y,tail[0].size
        elif tail and match[0][-1].isspace() and rows[-1][-1].ch.isspace():
            # If a single following line was pulled above the source URL's
            # last line, put it back beside the original final segment.
            end = _runs(tgt[match.end():match.end()+100])[0]
            next_g = tgt[end[-1].i+1] if end[-1].i+1<len(tgt) else None
            if (not 3<=len(end)<90 or abs(end[0].x-min(r[0].x for r in rows))>2 or
                    not 0<end[0].y-url[-1].y<2*fs or not any('\u3400'<=g.ch<='\u9fff' for g in end)
                    or x+end[-1].x+end[-1].w-end[0].x>max(r[-1].x+r[-1].w for r in rows) or
                    next_g and next_g.y<rows[-1][0].y+fs):
                continue
            for g in end:
                plans[g.i] = x+g.x-end[0].x,rows[-1][0].y,g.size
        else:
            continue
        spans = defaultdict(list)
        for i,(x,y,size) in plans.items():
            spans[y].extend([x,x+tgt[i].w*size/tgt[i].size])
        if any(g.i not in plans and g.ch.strip() and abs(g.y-y)<.92*max(fs,g.size)
               and g.x+g.w>min(xs)-.75 and g.x<max(xs)+.75 for y,xs in spans.items() for g in tgt):
            continue
        if not plans.keys() & moves.keys():
            moves.update(plans)
    return moves


def _urls(src, tgt, links):
    """Reconstruct a stacked prefix only when all linked fragments match, in order."""
    by_uri = defaultdict(list)
    for link in links:
        if (link.get('uri') or '').lower().startswith(('https://', 'http://')):
            by_uri[link['uri']].append(link['from'])
    moves = {}
    text = _text(tgt)
    for uri, boxes in by_uri.items():
        if len(boxes) < 2 or len(boxes) > 8:
            continue
        boxes.sort(key=lambda r: r.y0)
        rows = [[g for g in src if _inside(g, r)] for r in boxes]
        if any(not r for r in rows):
            continue
        template = sum(rows, [])
        label = _text(template)
        if (len(label) < 12 or label not in uri or text.count(label) != 1
                or not all(0 < b[0].y-a[0].y <= 1.8*a[0].size for a,b in zip(rows,rows[1:]))):
            continue
        start = text.index(label)
        url = tgt[start:start+len(label)]
        if not (len(url) >= 3 and all(abs(g.x-url[0].x) < .6 for g in url[:3])
                and all(.7*a.size < b.y-a.y < 2.1*a.size for a,b in zip(url[:2],url[1:3]))
                and all(g.font == s.font and abs(g.y-s.y) < 3*s.size for g,s in zip(url,template))):
            continue
        # An engine may use the original glyph at a smaller font size. Require
        # matching advances before putting back the source's original type size.
        if any(g.size <= 0 or abs(g.w*s.size/g.size - s.w) > .2 for g,s in zip(url,template)):
            continue
        end = start + len(label)
        tail = tgt[end:end+1]
        if tail and tail[0].ch in '。.,，；;、' and abs(tail[0].y-url[-1].y) < 1:
            url += tail
            last = template[-1]
            template.append(Glyph(-1, tail[0].ch, last.x+last.w, last.y,
                                  tail[0].w, tail[0].size, tail[0].font, tail[0].color))
        owned = {g.i for g in url}
        if any(g.i not in owned and g.ch.strip() and abs(g.y-row[0].y) < .92*row[0].size
               and g.x+g.w > row[0].x+.3 and g.x < row[-1].x + row[-1].w-.3
               for row in rows for g in tgt):
            continue
        moves.update({g.i: (s.x,s.y,s.size) for g,s in zip(url,template)})
        # If the preceding list item was squeezed against the previous line,
        # restore its source baseline too, within the same column.
        back = tgt[max(0, start-100):start]
        prefix = [g for g in back if abs(g.y-back[-1].y)<.5 and g.x>=url[0].x-1]
        if prefix and prefix[0].ch == '•' and prefix[-1].i-prefix[0].i+1 == len(prefix):
            before = tgt[prefix[0].i-1] if prefix[0].i else None
            marks = [g for g in src if g.ch == prefix[0].ch and abs(g.x-url[0].x)<2
                     and 0 < rows[0][0].y-g.y < 1.6*rows[0][0].size]
            if before and len(marks) == 1 and 0 < prefix[-1].y-before.y < .85*before.size:
                dy = marks[0].y-prefix[0].y
                if 0 < dy < prefix[-1].size and prefix[-1].y+dy < rows[0][0].y-rows[0][0].size:
                    moves.update({g.i: (g.x, g.y+dy, g.size) for g in prefix})
    return dict(sorted(moves.items()))


_FOLIO = re.compile(r'[-‐‑–—−](\d{1,5})[-‐‑–—−]')


def _folio(src, tgt, rect):
    """A centered, dash-delimited printed number was broken onto two baselines."""
    center = rect.width / 2
    sources = [r for r in _runs(g for g in src if .92*rect.height < g.y < rect.height)
               if _FOLIO.fullmatch(_text(r)) and abs((r[0].x+r[-1].x+r[-1].w)/2-center) < 2]
    if len(sources) != 1:
        return {}
    row = sources[0]
    y, size = row[0].y, row[0].size
    gs = [g for g in tgt if abs(g.x-center) < 3*size and abs(g.y-y) < 1.7*size]
    rows = _runs(gs)
    if len(rows) != 2 or len(gs) != len(row) or gs[-1].i-gs[0].i+1 != len(gs):
        return {}
    a, b = rows[0][0], rows[1][0]
    match = _FOLIO.fullmatch(_text(gs))
    if (not match or match[1] != _text(row)[1:-1] or abs(a.x-b.x) > 1
            or abs(a.y-y) > .4*size or not .6*size < b.y-a.y < 1.7*size
            or any(g.font != a.font or abs(g.size-a.size) > .1 for g in gs)):
        return {}
    width = sum(g.w for g in gs)
    if width <= 0:
        return {}
    scale = min(size/a.size, (row[-1].x+row[-1].w-row[0].x)/width)
    if not 1 <= scale <= 2:
        return {}
    x = center-width*scale/2
    moves = {}
    for g in gs:
        moves[g.i] = x, y, g.size*scale
        x += g.w*scale
    return moves


def _note_orphan(src, tgt, rect):
    """Move the last sentence fragment with a lone wrapped CJK glyph, not its wording."""
    moves = {}
    rows = _runs(g for g in tgt if .84*rect.height < g.y < .95*rect.height)
    for line, tail in zip(rows, rows[1:]):
        if (len(tail) != 1 or len(line) < 10 or tail[0].i != line[-1].i + 1
                or line[-1].i-line[0].i+1 != len(line)
                or not '\u3400' <= tail[0].ch <= '\u9fff'):
            continue
        a, b = line[0], tail[0]
        if (abs(a.x-b.x) > 1 or not 1.1*a.size < b.y-a.y < 1.8*a.size
                or a.font != b.font or abs(a.size-b.size) > .1):
            continue
        # A source line on both baselines, and a short adjacent callout label,
        # distinguish this from an isolated cell, equation or centered footer.
        source = _runs(g for g in src if a.y-1.5*a.size < g.y < b.y+1.5*a.size
                       and g.x > a.x-5*a.size)
        if not any(1 <= len(r) <= 5 and r[-1].x+r[-1].w < a.x-1 for r in source):
            continue
        if not all(any(abs(r[0].x-a.x)<1 and abs(r[0].y-y)<.4*a.size and len(r)>10
                       for r in source) for y in (a.y,b.y)):
            continue
        cut = max((i+1 for i,g in enumerate(line) if g.ch in '。！？；'), default=0)
        if cut < len(line)/2 or len(line)-cut < 2:
            continue
        fragment = line[cut:] + tail
        if any(g.font != a.font or abs(g.size-a.size)>.1 for g in fragment):
            continue
        x, end = a.x, a.x+sum(g.w for g in fragment)
        if any(g.i != b.i and abs(g.y-b.y)<.85*a.size and g.x < end and g.x+g.w > x
               for g in tgt):
            continue
        for g in fragment:
            moves[g.i] = x, b.y, g.size
            x += g.w
    return moves


def _serialize(data, height, tgt, moves, discard):
    wanted = set(moves) | discard
    if not wanted:
        return data, 0
    # Quantized trace coordinates may collide on overprinted content. Refuse
    # an ambiguous match rather than touching the adjacent run.
    slots = defaultdict(list)
    for g in tgt:
        slots[round(g.x, 2), round(g.y, 2), round(g.size, 2)].append(g.i)
    edits = {}
    blocks = list(_GLYPH.finditer(data))
    # With coincident copies at identical sizes use paint order only if
    # every block on the page corresponds to exactly one trace glyph.
    exact_order = len(blocks) == len(tgt) and all(
        abs(float(m['x'])-g.x) < .001 and abs(height-float(m['y'])-g.y) < .001
        and abs(float(m['size'])-g.size) < .001 for m,g in zip(blocks,tgt))
    for seq, m in enumerate(blocks):
        key = (round(float(m['x']), 2), round(height-float(m['y']), 2), round(float(m['size']), 2))
        ids = slots.get(key, ())
        if not ids or not wanted.intersection(ids):
            continue
        if len(ids) == 1:
            i = ids[0]
        elif (exact_order and seq in ids and len(ids) == 2 and ids[0] in discard
              and ids[1] not in wanted and tgt[ids[0]].ch == tgt[ids[1]].ch
              and tgt[ids[0]].font == tgt[ids[1]].font):
            if seq == ids[1]:
                continue
            i = ids[0]
        else:
            return data, 0
        if i in edits:
            return data, 0
        replacement = b''
        if i not in discard:
            x, y, size = moves[i]
            replacement = (data[m.start():m.start('size')] + ('%.5f Tf %.5f %.5f' %
                           (size, x, height-y)).encode('ascii') + data[m.end('y'):m.end()])
        edits[i] = (m.start(), m.end(), replacement)
    if set(edits) != wanted:
        return data, 0
    # Only reorder fully mapped independent text objects in a contiguous
    # trace. Restoring positions alone would leave a late label in the wrong
    # entry in the PDF text layer. Keep all drawing operators in place.
    ordered = list(moves)
    if ordered != sorted(ordered):
        if discard or sorted(ordered) != list(range(min(ordered), max(ordered)+1)):
            return data, 0
        stream_order = sorted(edits, key=lambda i: edits[i][0])
        if stream_order != sorted(ordered):
            return data, 0
        edits = {i: (*edits[i][:2], edits[j][2]) for i,j in zip(stream_order, ordered)}
    out, prev = [], 0
    for start, end, repl in sorted(edits.values()):
        out.extend((data[prev:start], repl))
        prev = end
    out.append(data[prev:])
    return b''.join(out), len(edits)


_NOTE_FORM = re.compile(
    rb'(?<!\S)q\s+([.\d]+)\s+0\s+0\s+([.\d]+)\s+([.\d]+)\s+([.\d]+)\s+'
    rb'cm\s+0\s+g\s+0\s+G\s+/([\w.-]+)\s+Do\s+Q\b')


def _note_shapes(source_page, target_page):
    # A translated, square, vector form must still occupy the original frame.
    src = {name: (ref, box) for ref,name,parent,box in source_page.get_xobjects() if not parent}
    forms = {name: (ref, box) for ref,name,parent,box in target_page.get_xobjects() if not parent}
    for m in _NOTE_FORM.finditer(target_page.read_contents()):
        name = m[5].decode('ascii')
        if name not in src or name not in forms or src[name][1] != forms[name][1]:
            continue
        _, box = src[name]
        if box[:2] != (0.,0.) or box[2]!=box[3] or m[1]!=m[2]:
            continue
        w = box[2]*float(m[1])
        if not 20 <= w <= 44:
            continue
        x, y = float(m[3]), target_page.rect.height-float(m[4])
        rect = pymupdf.Rect(x,y-w,x+w,y)
        def outer(page):
            return [pymupdf.Rect(b) for k,b in page.get_bboxlog() if k=='fill-path'
                    and abs(b[0]-x)<.05 and abs(b[1]-rect.y0)<.05
                    and .8*w < b[2]-x <= w+.1 and .8*w < b[3]-rect.y0 <= w+.1]
        before, after = outer(source_page), outer(target_page)
        if len(before)==len(after)==1 and max(abs(v) for v in before[0]-after[0])<.05:
            yield m, rect, src[name][0], forms[name][0]


_FORM_GLYPH = re.compile(
    rb'q\s+(?P<a>[-.\d]+)\s+(?P<b>[-.\d]+)\s+(?P<c>[-.\d]+)\s+(?P<d>[-.\d]+)\s+'
    rb'(?P<e>[-.\d]+)\s+(?P<f>[-.\d]+)\s+cm/\w+ gs 1 i (?P<gray>[01]) g '
    rb'BT/(?P<font>[\w.-]+) (?P<size>[.\d]+) Tf (?P<tx>[-.\d]+) (?P<ty>[-.\d]+) TD '
    rb'(?P<show><[a-fA-F0-9]{2,4}>|\((?:\\(?:[0-7]{1,3}|.)|[^()\\]){1,6}\))\s*Tj ET Q')


def _pdf_literal_bytes(token):
    if token.startswith(b'<'):
        return bytes.fromhex(token[1:-1].decode('ascii'))
    raw, out, i = token[1:-1], bytearray(), 0
    while i < len(raw):
        b = raw[i]
        if b == 92 and i + 1 < len(raw):
            i += 1
            nxt = raw[i]
            if 48 <= nxt <= 55:
                octal = bytes([nxt])
                for _ in range(2):
                    if i + 1 < len(raw) and 48 <= raw[i + 1] <= 55:
                        i += 1
                        octal += bytes([raw[i]])
                    else:
                        break
                out.append(int(octal, 8) & 0xFF)
            else:
                out.append({ord('n'): 10, ord('r'): 13, ord('t'): 9,
                            ord('b'): 8, ord('f'): 12}.get(nxt, nxt))
        else:
            out.append(b)
        i += 1
    return bytes(out)


def _form_fills(stream):
    """Parse closed 0 g / 1 g vector fills in a source Form stream."""
    fills, gray = [], None
    tok_re = re.compile(rb'([01])\s+g\b|([-.\d]+)\s+([-.\d]+)\s+([ml])\b|'
                        rb'([-.\d]+)\s+([-.\d]+)\s+([-.\d]+)\s+([-.\d]+)\s+([-.\d]+)\s+([-.\d]+)\s+c\b|'
                        rb'([-.\d]+)\s+([-.\d]+)\s+([-.\d]+)\s+([-.\d]+)\s+re\b|\b(f\*?|F)\b')
    pts, curves = [], 0
    for m in tok_re.finditer(stream):
        if m[1] is not None:
            gray = int(m[1])
        elif m[4] is not None:
            pts.append((float(m[2]), float(m[3])))
        elif m[5] is not None:
            pts.extend([(float(m[5]), float(m[6])), (float(m[7]), float(m[8])),
                        (float(m[9]), float(m[10]))])
            curves += 1
        elif m[11] is not None:
            x, y, w, h = map(float, m.group(11, 12, 13, 14))
            pts.extend([(x, y), (x + w, y + h)])
        elif m[15] is not None:
            if gray is not None and pts:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
                is_round = curves >= 4 and x1 - x0 > 0 and abs((x1 - x0) - (y1 - y0)) <= 0.1 * (x1 - x0)
                fills.append((gray, (x0, y0, x1, y1), is_round))
            pts, curves = [], 0
    return fills


def _form_source_items(stream):
    """Parse text items from a single BT...ET block in a source Form stream."""
    bt = re.search(rb'\bBT\b(.*?)\bET\b', stream, re.S)
    if not bt or len(re.findall(rb'\bBT\b', stream)) != 1:
        return []
    before = re.findall(rb'\b([01])\s+g\b', stream[:bt.start()])
    gray = int(before[-1]) if before else 0
    font = None
    size = tx = ty = None
    items = []
    tok_re = re.compile(
        rb'\b([01])\s+g\b|/([\w.-]+)\s+([.\d]+)\s+Tf\b|'
        rb'([.\d]+)\s+0\s+0\s+\4\s+([-.\d]+)\s+([-.\d]+)\s+Tm\b|'
        rb'(<[0-9a-fA-F]+>|\((?:\\(?:[0-7]{1,3}|.)|[^()\\])*\))\s*Tj\b')
    for m in tok_re.finditer(bt[1]):
        if m[1] is not None:
            gray = int(m[1])
        elif m[2] is not None:
            font = m[2]
            size = float(m[3])
        elif m[4] is not None:
            if size is not None:
                size = float(m[4])
            tx, ty = float(m[5]), float(m[6])
        elif m[7] is not None:
            if font is None or size is None or tx is None:
                return []
            items.append((font, size, tx, ty, gray, _pdf_literal_bytes(m[7])))
    return items


def _match_form_blocks(page, rect, sx, blocks):
    """Match translated Form text objects to exact texttrace glyph metrics."""
    raw = []
    for sp in page.get_texttrace():
        if sp['type'] != 0:
            continue
        for code, _, (gx, gy), bb in sp['chars']:
            if rect.x0 - 0.5 <= (bb[0] + bb[2]) / 2 <= rect.x1 + 0.5 and rect.y0 - 0.5 <= (bb[1] + bb[3]) / 2 <= rect.y1 + 0.5:
                raw.append((chr(code), gx, gy, sp['size'], bb[2] - bb[0], tuple(sp['color'])))
    used, matched = set(), []
    for m in blocks:
        a, b, c, d, e, f = (float(m[k]) for k in ('a', 'b', 'c', 'd', 'e', 'f'))
        if abs(b) > 1e-4 or abs(c) > 1e-4 or abs(a - d) > 1e-3 or a <= 0:
            return None
        tx, ty, sz = float(m['tx']), float(m['ty']), float(m['size'])
        # Map Form-local point through inner cm and outer page Do placement.
        lx = a * tx + e
        ly = d * ty + f
        px = rect.x0 + lx * sx
        py = rect.y1 - ly * sx
        pg_sz = a * sz * sx
        want_gray = float(m['gray'])
        hits = [
            idx for idx, (_, gx, gy, gsz, _, gcol) in enumerate(raw)
            if idx not in used and abs(gx - px) < 0.25 and abs(gy - py) < 0.25
            and abs(gsz - pg_sz) < 0.25 and len(gcol) == 3
            and all(abs(ch - want_gray) < 0.08 for ch in gcol)
        ]
        if len(hits) != 1:
            return None
        idx = hits[0]
        used.add(idx)
        ch, _, _, gsz, gw, _ = raw[idx]
        matched.append({
            'm': m, 'a': a, 'e': e, 'f': f,
            'lx': lx, 'ly': ly, 'lsz': a * sz,
            'ch': ch, 'adv': gw / gsz if gsz > 0 else 1.0,
        })
    return matched


def _form_text(source_page, page, sref, tref, data):
    """Restore single-byte symbols and center translated captions in callout Forms."""
    blocks = list(_FORM_GLYPH.finditer(data))
    if (not 1 <= len(blocks) <= 16 or blocks[-1].end() != len(data.rstrip()) or
            any(data[u.end():v.start()].strip() for u, v in zip(blocks, blocks[1:])) or
            data.count(b'BT') != len(blocks)):
        return None
    original = source_page.parent.xref_stream(sref)
    src_items = _form_source_items(original)
    if len(src_items) not in (1, 2):
        return None
    info = next(((r, op) for op, r, si, ti in _note_shapes(source_page, page)
                 if si == sref and ti == tref), None)
    if not info:
        return None
    rect, op = info
    sx = float(op[1])
    if sx <= 0:
        return None
    fills = _form_fills(original)
    outer = next((bb for g, bb, _ in fills if g == 0), None)
    inner = next(((bb, is_round) for g, bb, is_round in fills if g == 1), None)
    fonts = {i[4].encode(): i for i in page.get_fonts(full=True) if i[-1] == tref}
    src_fonts = {i[4].encode(): i for i in source_page.get_fonts(full=True) if i[-1] == sref}
    src_glyphs = [g for g in _glyphs(source_page) if _inside(g, rect)]
    prefix = data[:blocks[0].start()]

    def paint_local(entry, fs, lx, ly, show):
        m = entry['m']
        state = re.search(rb'cm(/\w+ gs 1 i [01] g )BT', m[0])[1]
        a, e, f = entry['a'], entry['e'], entry['f']
        td_x = (lx - e) / a
        td_y = (ly - f) / a
        return (b'q %.6f 0 0 %.6f %.5f %.5f cm' % (a, a, e, f) + state +
                b'BT/' + m['font'] + b' %.5f Tf %.5f %.5f TD ' % (fs / a, td_x, td_y) +
                show + b'Tj ET Q')

    def unchanged(plans):
        return all(
            abs(fs - entry['lsz']) < 0.05 and abs(lx - entry['lx']) < 0.05 and
            abs(ly - entry['ly']) < 0.05 and show == entry['m']['show']
            for entry, fs, lx, ly, show in plans
        )

    # Case 1: Symbol + caption callout (e.g., CAUTION stripe + single-byte '!').
    if len(src_items) == 2:
        sym_items = [it for it in src_items if len(it[5]) == 1 and 0x21 <= it[5][0] <= 0x7E]
        lbl_items = [it for it in src_items if len(it[5]) >= 2]
        if len(sym_items) != 1 or len(lbl_items) != 1:
            return None
        sym_font, sym_sz, sym_tx, sym_ty, sym_gray, sym_bytes = sym_items[0]
        lbl_font, lbl_sz, lbl_tx, lbl_ty, lbl_gray, lbl_bytes = lbl_items[0]
        if sym_gray == lbl_gray or not re.fullmatch(rb'[A-Za-z ]{2,12}', lbl_bytes):
            return None
        s_font = fonts.get(sym_font)
        if (not s_font or s_font[2] not in ('Type1', 'TrueType') or s_font[5] != 'WinAnsiEncoding'
                or not src_fonts.get(sym_font) or src_fonts[sym_font][2:6] != s_font[2:6]):
            return None
        sym_matches = [m for m in blocks if m['font'] == sym_font and int(m['gray']) == sym_gray]
        if len(sym_matches) != 1:
            return None
        sym_m = sym_matches[0]
        show_tok = sym_m['show']
        if show_tok.startswith(b'<') and len(show_tok) == 6:
            # Never drop a nonzero high byte or rewrite a different character.
            if not show_tok.startswith(b'<00') or int(show_tok[3:5], 16) != sym_bytes[0]:
                return None
            new_sym_show = b'<' + show_tok[3:]
        elif show_tok.startswith(b'<') and len(show_tok) == 4:
            if int(show_tok[1:3], 16) != sym_bytes[0]:
                return None
            new_sym_show = show_tok
        else:
            return None
        cap_blocks = [m for m in blocks if m is not sym_m]
        if (not cap_blocks or any(int(m['gray']) != lbl_gray or
                m['font'] != cap_blocks[0]['font'] for m in cap_blocks)):
            return None
        cap_font = fonts.get(cap_blocks[0]['font'])
        if not cap_font or cap_font[2] != 'Type0':
            return None
        src_lbl = [g for g in src_glyphs if all(abs(c - lbl_gray) < 0.08 for c in g.color)]
        if _text(src_lbl).encode('utf-8') != lbl_bytes or lbl_ty >= sym_ty:
            return None
        cap_entries = _match_form_blocks(page, rect, sx, cap_blocks)
        if not cap_entries:
            return None
        if any(not (en['ch'].isascii() or '\u3400' <= en['ch'] <= '\u9fff') for en in cap_entries):
            return None
        # Keep caption centered on the original stripe without entering the icon region.
        src_xc = (((src_lbl[0].x + src_lbl[-1].x + src_lbl[-1].w) / 2) - rect.x0) / sx
        src_w = (src_lbl[-1].x + src_lbl[-1].w - src_lbl[0].x) / sx
        if outer:
            cx = (outer[0] + outer[2]) / 2 if abs(src_xc - (outer[0] + outer[2]) / 2) < 1.5 else src_xc
            avail_w = min(outer[2] - outer[0] - 4.4, max(src_w, (outer[2] - outer[0]) * 0.88))
        else:
            cx = src_xc
            avail_w = src_w
        total_adv = sum(en['adv'] for en in cap_entries)
        if total_adv <= 0:
            return None
        fs = min(lbl_sz, avail_w / total_adv)
        if fs < 2.2:
            return None
        sym_a = float(sym_m['a'])
        sym_entry = {
            'm': sym_m, 'a': sym_a, 'e': float(sym_m['e']), 'f': float(sym_m['f']),
            'lx': sym_a * float(sym_m['tx']) + float(sym_m['e']),
            'ly': float(sym_m['d']) * float(sym_m['ty']) + float(sym_m['f']),
            'lsz': sym_a * float(sym_m['size']),
        }
        plans = [(sym_entry, sym_sz, sym_tx, sym_ty, new_sym_show)]
        x = cx - total_adv * fs / 2
        for en in cap_entries:
            plans.append((en, fs, x, lbl_ty, en['m']['show']))
            x += en['adv'] * fs
        if unchanged(plans):
            return None
        return prefix + b' '.join(paint_local(*p) for p in plans)

    # Case 2: Single centered badge caption (e.g., TIP inside a white circle).
    lbl_font, lbl_sz, lbl_tx, lbl_ty, lbl_gray, lbl_bytes = src_items[0]
    if (not re.fullmatch(rb'[A-Za-z ]{2,12}', lbl_bytes) or not inner or
            any(int(m['gray']) != lbl_gray or m['font'] != blocks[0]['font'] for m in blocks)):
        return None
    cap_font = fonts.get(blocks[0]['font'])
    if not cap_font or cap_font[2] != 'Type0':
        return None
    entries = _match_form_blocks(page, rect, sx, blocks)
    if not entries:
        return None
    ibb, is_round = inner
    cx = (ibb[0] + ibb[2]) / 2
    cy = (ibb[1] + ibb[3]) / 2
    iw, ih = ibb[2] - ibb[0], ibb[3] - ibb[1]
    if iw <= 0 or ih <= 0:
        return None
    # Visual center offset for upright CJK/Latin bold glyphs relative to baseline.
    mid_ratio = 0.36
    # Group into existing visual lines (top-to-bottom in Form y coordinates).
    lines = []
    for en in entries:
        if not lines or abs(en['ly'] - lines[-1][0]['ly']) > 0.4 * max(en['lsz'], lines[-1][0]['lsz']):
            lines.append([])
        lines[-1].append(en)
    lines.sort(key=lambda ln: -ln[0]['ly'])
    if len(lines) not in (1, 2):
        return None

    # Compare 1-line layout vs existing 2-line layout; keep whichever fits larger cleanly.
    total_adv = sum(en['adv'] for en in entries)
    if total_adv <= 0:
        return None
    max_single_fs = min(lbl_sz, (iw * (0.80 if is_round else 0.86)) / total_adv)
    cur_avg_fs = sum(en['lsz'] for en in entries) / len(entries)
    plans = []
    if len(lines) == 1:
        # Preserve an already-comfortable caption scale; only lift/center cleanly.
        fs = min(max_single_fs, max(cur_avg_fs, lbl_sz * 0.86))
        if fs < 2.2:
            return None
        x = cx - total_adv * fs / 2
        y = cy - mid_ratio * fs
        for en in entries:
            plans.append((en, fs, x, y, en['m']['show']))
            x += en['adv'] * fs
    else:
        w0 = sum(en['adv'] for en in lines[0])
        w1 = sum(en['adv'] for en in lines[1])
        max_w = max(w0, w1)
        if is_round:
            safe_r = 0.78 * (iw / 2)
            # Outer text corners sit ~±1.02*fs from center vertically and max_w*fs/2 horizontally.
            fs_two = min(lbl_sz, ih * 0.38, safe_r / ((max_w / 2) ** 2 + 1.02 ** 2) ** 0.5)
        else:
            fs_two = min(lbl_sz, (ih * 0.78) / 2.15, (iw * 0.86) / max_w)
        if fs_two >= max_single_fs and fs_two >= 2.2:
            gap = 1.12 * fs_two
            for row_idx, ln in enumerate(lines):
                row_w = sum(en['adv'] for en in ln) * fs_two
                x = cx - row_w / 2
                y_center = cy + (gap / 2 if row_idx == 0 else -gap / 2)
                y = y_center - mid_ratio * fs_two
                for en in ln:
                    plans.append((en, fs_two, x, y, en['m']['show']))
                    x += en['adv'] * fs_two
        elif max_single_fs >= 2.2:
            x = cx - total_adv * max_single_fs / 2
            y = cy - mid_ratio * max_single_fs
            for en in entries:
                plans.append((en, max_single_fs, x, y, en['m']['show']))
                x += en['adv'] * max_single_fs
        else:
            return None
    if unchanged(plans):
        return None
    return prefix + b' '.join(paint_local(*p) for p in plans)


def repair_note_forms(source_page, target_page):
    """Clone a repaired Form into a direct page resource, never edit a shared xref."""
    edits = 0
    try:
        if (target_page.rotation or source_page.rotation or target_page.rect!=source_page.rect
                or not target_page.get_xobjects()):
            return 0
        doc, ref = target_page.parent, target_page.xref
        if any(doc.xref_get_key(ref,k)[0]!='dict' for k in ('Resources','Resources/XObject')):
            return 0
        contents = target_page.read_contents()
        done = set()
        for op, _, sref, tref in list(_note_shapes(source_page,target_page)):
            name = op[5].decode('ascii')
            key = 'Resources/XObject/'+name
            if (name in done or doc.xref_get_key(ref,key)!=('xref',f'{tref} 0 R') or
                    doc.xref_get_key(tref,'Matrix')[0]!='null' or
                    len(re.findall(rb'/'+re.escape(op[5])+rb'\s+Do\b',contents)) !=
                    sum(1 for m,r,si,ti in _note_shapes(source_page,target_page) if ti==tref and si==sref and m[5]==op[5])):
                continue
            done.add(name)
            updated = _form_text(source_page,target_page,sref,tref,doc.xref_stream(tref))
            if updated is None:
                continue
            clone = doc.get_new_xref()
            doc.update_object(clone,doc.xref_object(tref))
            doc.update_stream(clone,updated)
            doc.xref_set_key(ref,key,f'{clone} 0 R')
            edits += 1
    except (RuntimeError, ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
        log.warning('Skipped unrecognized callout Form', exc_info=True)
    return edits


def _note_layout(data, src, tgt, source_page, target_page):
    """Reserve each retained icon's original margin; keep its single Form invocation."""
    if b' Do' not in data or b' cm' not in data:
        return {}, []
    height = target_page.rect.height
    blocks = list(_GLYPH.finditer(data))
    keys = defaultdict(list)
    for m in blocks:
        keys[round(float(m['x']),2),round(height-float(m['y']),2),round(float(m['size']),2)].append(m)
    moves, anchors = {}, []
    for form, box, _, _ in _note_shapes(source_page, target_page):
        icon = [g for g in src if _inside(g,box)]
        if not 1 <= len(icon) <= 12 or not any(g.ch.isalpha() for g in icon):
            continue
        # Source lines share a left inset beside the icon, then return to
        # their full column width immediately below. Reject unrelated figures.
        lines = _runs(g for g in src if box.y0<g.y<box.y1 and g.x>=box.x1-.25)
        lines = [r for r in lines if 0 <= r[0].x-box.x1 <= .3*r[0].size and len(r)>=8]
        if not 2 <= len(lines) <= 5 or any(abs(r[0].x-lines[0][0].x)>.5 for r in lines):
            continue
        x0, size = lines[0][0].x, lines[0][0].size
        # A measured column right edge is preferable to a page-width guess.
        end = max(r[-1].x+r[-1].w for r in _runs(g for g in src if
                  box.y0-6*size < g.y < box.y1+6*size and g.x>=box.x0-2)
                  if r[0].x <= x0+1 and len(r)>=8)
        candidates = []
        for row in _runs(g for g in tgt if box.y0<g.y<box.y1+.25*size and
                         box.x0-2<=g.x<=end+size):
            has_cjk = any('\u3400'<=g.ch<='\u9fff' for g in row)
            overlaps_box = row[0].x < box.x1 - .05
            if (len(row)<4 or row[0].x>x0+2 or (not has_cjk and not overlaps_box)
                    or row[-1].x+row[-1].w<x0+2*size):
                continue
            if any(len(keys[round(g.x,2),round(g.y,2),round(g.size,2)])!=1 for g in row):
                continue
            candidates.append(row)
        if not candidates or abs(candidates[0][0].y-lines[0][0].y)>.55*size:
            continue
        plans = {}
        for row in candidates:
            if row[0].x>=box.x1-.05:
                continue
            scale = min(1.,(end-x0)/(row[-1].x+row[-1].w-row[0].x))
            if (scale<.8 or min(g.size for g in row)*scale<6 or
                    any(abs(g.size-row[0].size)>.2 for g in row)):
                break
            for g in row:
                plans[g.i]=(x0+(g.x-row[0].x)*scale,g.y,g.size*scale)
        else:
            if plans.keys() & moves.keys():
                continue
            moves.update(plans)
            first = candidates[0][0]
            block = keys[round(first.x,2),round(first.y,2),round(first.size,2)][0]
            # Anchor by original glyph ordinal, not byte offset: the geometry
            # pass can change byte lengths but never adds text objects here.
            if form.start()>block.start():
                anchors.append((blocks.index(block),form))
    return moves, anchors


def _note_order(data, anchors):
    """Only move balanced, standalone icon operations through isolated chunks."""
    if not anchors:
        return data, 0
    blocks = list(_GLYPH.finditer(data))
    forms = list(_NOTE_FORM.finditer(data))
    # Neither a persistent transform nor a clipping context may span the move.
    residual = _NOTE_FORM.sub(b'', _GLYPH.sub(b'',data))
    if re.sub(rb'(?<!\S)q\s+n\s+[-.\d\s]+cm\s+[-.\d\skKJwmnlreWS*]+Q\b',b'',residual).strip():
        return data, 0
    insert, drop = {}, []
    for i,m in anchors:
        found = [k for k in forms if k[0]==m[0]]
        if len(found)!=1 or i>=len(blocks) or blocks[i].start() in insert:
            return data, 0
        start = blocks[i].start()
        if start>=found[0].start():
            continue
        insert[start] = found[0][0]+b' '
        drop.append((found[0].start(),found[0].end(),b''))
    parts, at = [], 0
    for start,end,chunk in sorted(drop+[(i,i,m) for i,m in insert.items()]):
        parts.extend((data[at:start],chunk))
        at = end
    return b''.join(parts)+data[at:], len(drop)


def repair_stream(data, source_page, target_page):
    """Plan against the trace and commit only fully mapped groups."""
    if (b'TD' not in data or source_page.rotation or target_page.rotation
            or target_page.rect != source_page.rect or len(target_page.get_contents()) != 1):
        return data, 0
    try:
        src = _glyphs(source_page)
        tgt = _glyphs(target_page)
        links = source_page.get_links()
        anchors = []
        moves = _index_moves(src, tgt, links, target_page.rect.height)
        if not moves:
            moves = _urls(src, tgt, links)
            wrapped = _wrapped_urls(src, tgt, links, target_page)
            if not wrapped.keys() & moves.keys():
                moves.update(wrapped)
            for extra in (_folio(src, tgt, target_page.rect), _note_orphan(src, tgt, target_page.rect)):
                if not moves.keys() & extra.keys():
                    moves.update(extra)
            notes, order = _note_layout(data, src, tgt, source_page, target_page)
            if not notes.keys() & moves.keys():
                moves.update(notes)
                anchors = order
            moves = dict(sorted(moves.items()))
        discard = _duplicates(src, tgt, target_page.rect.height) | _duplicate_periods(src, tgt)
        stream, edits = _serialize(data, target_page.rect.height, tgt, moves, discard)
        if anchors and not discard and (not moves or edits):
            stream, reordered = _note_order(stream, anchors)
            edits += reordered
        return stream, edits
    except (RuntimeError, ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
        log.warning('Skipped unrecognized legal layout', exc_info=True)
        return data, 0


def _entries(rows, labels):
    """Collect leading headings and wrapped rows up to each source page label."""
    headers, body, result = [], [], []
    for row in rows:
        ref = labels.get(row[-1].i)
        if not ref and 'bold' in row[0].font.lower():
            if body:
                return []
            headers.append(row)
            continue
        body.append(row[:-len(ref)] if ref else row)
        if not body[-1]:
            return []
        if ref:
            result.append((headers, body, ref))
            headers, body = [], []
    return [] if headers or body else result


def _split_labels(entries, gs):
    """Match page numbers by their distinctive paint and order."""
    refs = [entry[-1] for entry in entries]
    styles = defaultdict(list)
    for g in gs:
        styles[g.font, g.color].append(g)
    options = [v for v in styles.values() if len(v) == sum(map(len, refs))
               and _text(v).isascii() and _text(v).isdigit()]
    if len(options) != 1:
        return []
    label_ids = {g.i for g in options[0]}
    prose, runs = [], []
    for g in gs:
        if g.i not in label_ids:
            prose.append(g)
        elif runs and runs[-1][0] == len(prose) and abs(runs[-1][1][0].y - g.y) < .3:
            runs[-1][1].append(g)
        else:
            runs.append((len(prose), [g]))
    if len(runs) != len(entries):
        return []
    # Labels pinned by a separate rendering pass may come late. Detach only
    # the exact source matches if the order is demonstrably wrong.
    matched = {}
    if [_text(r) for _,r in runs] != list(map(_text, refs)):
        for j, r in enumerate(refs):
            fixed = [(i, glyphs) for i, glyphs in runs if _text(glyphs) == _text(r)
                     and abs(glyphs[0].x-r[0].x) < .15 and abs(glyphs[0].y-r[0].y) < .15]
            if len(fixed) == 1:
                matched[j] = fixed[0][1]
                runs.remove(fixed[0])
    parts, at = [], 0
    for j, (headers, body, ref) in enumerate(entries):
        if j in matched:
            if not runs or body[-1][-1].ch not in '.。':
                return []
            stops = [i+1 for i in range(at, runs[0][0]) if prose[i].ch in '。.'
                     and (i+1 == len(prose) or not prose[i+1].ch.isdigit())]
            if len(stops) != 1:
                return []
            end, number = stops[0], matched[j]
        else:
            end, number = runs.pop(0)
        if _text(number) != _text(ref) or end <= at:
            return []
        for head in headers:
            if len(head) == 1 and at < end and prose[at].ch == head[0].ch:
                split = at+1
            elif head[-1].ch in ')）' and any(g.ch in ')）' for g in prose[at:end]):
                split = next(i for i in range(at, end) if prose[i].ch in ')）')+1
            else:
                return []
            parts.append(([head], prose[at:split], [], []))
            at = split
        if end <= at or re.findall(r'\d+', _text(sum(body, []))) != re.findall(r'\d+', _text(prose[at:end])):
            return []
        parts.append((body, prose[at:end], ref, number))
        at = end
    return parts if at == len(prose) else []


def _place(rows, gs, ref, number, right):
    """Fit the translated entry within the original indents and line budget."""
    moves = {}
    for row_no, row in enumerate(rows):
        last = row_no == len(rows)-1
        limit = ref[0].x - 1.8 if last and ref else right
        width = limit - row[0].x
        if width <= 0 or not gs:
            return {}
        widths = [g.w for g in gs]
        if last:
            split = len(gs)
        else:
            total = width + sum(right-r[0].x for r in rows[row_no+1:])
            if ref:
                total -= right-ref[0].x+1.8
            candidates = [i for i in range(1, len(gs)) if gs[i].ch not in '。）、，：；'
                          and not all(g.ch.isascii() and g.ch.isalnum() for g in gs[i-1:i+1])]
            if not candidates or total <= 0:
                return {}
            split = min(candidates, key=lambda i: abs(sum(widths[:i])-sum(widths)*width/total))
        scale = min(1., width/max(.01, sum(widths[:split])))
        if scale < .72:
            return {}
        x = row[0].x
        for g in gs[:split]:
            moves[g.i] = x, row[0].y, g.size*scale
            x += g.w*scale
        gs = gs[split:]
    for g, original in zip(number, ref):
        moves[g.i] = original.x, original.y, original.size
    return moves


def _anchored_labels(labels, tgt):
    """Recognize an intact label layer; separate it from numbers in prose."""
    styles = defaultdict(list)
    for g in tgt:
        styles[g.font, g.color].append(g)
    refs = [g for _, ref in sorted(labels.items()) for g in ref]
    choices = [seq for seq in styles.values() if len(seq)==len(refs) and _text(seq)==_text(refs)]
    if len(choices) != 1 or not refs:
        return {}
    matches = choices[0]
    if any(abs(g.y-o.y)>.15 or abs(g.size-o.size)>.15 or abs(g.w-o.w)>.15
           for g,o in zip(matches,refs)):
        return {}
    fixed, at, moved = {}, 0, 0
    for key, ref in sorted(labels.items()):
        num = matches[at:at+len(ref)]
        at += len(ref)
        delta = num[0].x-ref[0].x
        if (num[-1].i-num[0].i+1 != len(num) or delta>.15 or delta < -3*ref[0].size
                or any(abs(g.x-o.x-delta)>.15 for g,o in zip(num,ref))):
            return {}
        if abs(delta)>.15:
            # A generic gap-closing pass may have moved a handful of labels
            # left, keeping their baselines. Never move one onto other text.
            moved += 1
            if any(g.i not in range(num[0].i,num[-1].i+1) and g.ch.strip() and
                   abs(g.y-ref[0].y)<.85*g.size and g.x<ref[-1].x+ref[-1].w
                   and g.x+g.w>ref[0].x for g in tgt):
                return {}
        fixed[key] = num
    return fixed if moved <= .05*len(labels) else {}


def has_pinned_index(source_page, target_page):
    """Do not close intentional whitespace between an index and its labels."""
    try:
        links = source_page.get_links()
        if (len(links)<12 or source_page.rect!=target_page.rect or target_page.rotation
                or any(x['kind'] not in (pymupdf.LINK_GOTO,pymupdf.LINK_NAMED) for x in links)):
            return False
        src, labels = _glyphs(source_page), {}
        for link in links:
            ref = [g for g in src if _inside(g,link['from'])]
            if not ref or _text(ref) != str(link.get('page',-1)+1):
                return False
            labels[ref[-1].i] = ref
        rows = _runs(g for g in src if 0<g.y<source_page.rect.height*.94)
        if (len(rows)>2.5*len(links) or len(labels)!=len(links) or
                sum(r[-1].i in labels for r in rows)!=len(links) or
                not 1<=sum(b[0].y<a[0].y-2 for a,b in zip(rows,rows[1:]))<=4):
            return False
        return bool(_anchored_labels(labels, _glyphs(target_page)))
    except (RuntimeError, ValueError, TypeError, KeyError, IndexError):
        return False


def _pinned_overlaps(cols, labels, tgt):
    """Refit a two/three-row caption only if it touches a verified label."""
    fixed = _anchored_labels(labels, tgt)
    if not fixed:
        return {}
    moves = {g.i:(o.x,o.y,o.size) for key, num in fixed.items()
             for g,o in zip(num,labels[key]) if abs(g.x-o.x)>.15}
    for col in cols:
        right = max(r[-1].x+r[-1].w for r in col)
        for j, row in enumerate(col):
            ref = labels.get(row[-1].i)
            if not ref or not j or col[j-1][-1].i in labels or len(row)<=len(ref):
                continue
            first = j
            while first and col[first-1][-1].i not in labels:
                prev = col[first-1]
                if 'bold' in prev[0].font.lower() or _text(prev).rstrip().endswith((':','：')):
                    break
                first -= 1
            rows = col[first:j] + [row[:-len(ref)]]
            a, b = rows[0][0], row[0]
            if (len(rows) not in (2,3) or b.x < a.x-1 or any(
                    not .95*a.size < v[0].y-u[0].y < 1.5*a.size for u,v in zip(rows,rows[1:]))):
                continue
            num = fixed[row[-1].i]
            words = [g for g in tgt if a.y-.45*a.size < g.y < b.y+.45*b.size
                     and a.x-1 <= g.x <= right+1 and not num[0].i <= g.i <= num[-1].i]
            if (not words or words[-1].i+1 != num[0].i or num[0].i-words[0].i != len(words)
                    or abs(words[0].x-a.x)>1 or abs(words[0].y-a.y)>.45*a.size
                    or not any('\u3400' <= g.ch <= '\u9fff' for g in words)
                    or any(g.size>a.size+.1 or g.color==num[0].color for g in words)):
                continue
            if not any(g.ch.strip() and abs(g.y-b.y)<.92*b.size and g.x+g.w>ref[0].x-1.5
                       and g.x<ref[-1].x+ref[-1].w for g in words):
                continue
            if re.findall(r'\d+', _text(sum(rows,[]))) != re.findall(r'\d+', _text(words)):
                continue
            # Compressed translations may occupy fewer lines than the source.
            # Keep their natural wrapping, aligned to the first free baselines.
            lines = _runs(g for g in words if g.ch.strip())
            ys = sorted(set(g.y for g in words if g.ch.strip()))
            if len(ys)==1 and len(lines)>1 and a.x+sum(g.w for g in words)<=right:
                # Undo a gap-closing move that left a single caption out of
                # order without splitting a short parenthesized expression.
                x, changes = a.x, {}
                for g in words:
                    changes[g.i] = x,a.y,g.size
                    x += g.w
            elif len(ys)<len(rows) and len(lines)==len(ys) and all(
                    abs(r[0].x-a.x)<=1 and r[-1].x+r[-1].w<=right+1 for r in lines):
                changes = {g.i:(g.x,rows[ys.index(g.y)][0].y,g.size) for g in words if g.y in ys}
            else:
                changes = _place(rows, words, ref, num, right)
            if changes and not moves.keys() & changes.keys():
                moves.update({g.i:changes[g.i] for g in words if g.i in changes})
    return dict(sorted(moves.items()))


def _index_moves(src, tgt, links, height):
    """Use labels confirmed by link destinations to restore collapsed index entries."""
    if len(links) < 12 or any(l['kind'] not in (pymupdf.LINK_NAMED, pymupdf.LINK_GOTO) for l in links):
        return {}
    rows = _runs(g for g in src if 0 < g.y < height*.94)
    labels = {}
    for link in links:
        gs = [g for g in src if _inside(g,link['from'])]
        if not gs or _text(gs) != str(link.get('page', -1)+1):
            return {}
        labels[gs[-1].i] = gs
    if len(labels) != len(links) or len(rows) > 2.5*len(labels):
        return {}
    cols = []
    for row in rows:
        if not cols or row[0].y < cols[-1][-1][0].y-2:
            cols.append([])
        cols[-1].append(row)
    if not 2 <= len(cols) <= 5:
        return {}
    if sum(row[-1].i in labels for row in rows) != len(labels):
        return {}
    pinned = _pinned_overlaps(cols, labels, tgt)
    if pinned:
        return pinned
    moves = {}
    for col in cols:
        left = min(r[0].x for r in col)
        right = max(r[-1].x+r[-1].w for r in col)
        entries = _entries(col, labels)
        if len(entries) < 5:
            return {}
        gs = [g for g in tgt if left-2 <= g.x <= right+5 and 0 < g.y < height*.94]
        parts = _split_labels(entries, gs)
        if not parts or not any('\u3400' <= g.ch <= '\u9fff' for g in gs):
            return {}
        numbers = [num[0] for _, _, _, num in parts if num]
        if not any(abs(a.y-b.y)<.5 for a,b in zip(numbers,numbers[1:])):
            return {}
        for rows, words, ref, num in parts:
            edits = _place(rows, words, ref, num, right)
            if not edits or moves.keys() & edits.keys():
                return {}
            moves.update(edits)
    return moves
