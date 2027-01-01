"""Repair detached TeX marks using only matching source glyphs and strokes."""
from collections import defaultdict
import re
import drawing_bounds

# Only the simple, isolated stroke emitted by the translation writer.
_STROKE = re.compile(
    rb"q n\[\]0 d (?P<matrix>1 0 0 1 (?P<x>[\d.]+) (?P<y>[\d.]+)) cm"
    rb" 0 G [\d.]+ w 0 0 m (?P<w>[\d.]+) 0 l S 0 g 0 G n Q")


def rings(src, page, data, trace):
    """Use the source overprint to distinguish an angstrom from a degree sign."""
    if not any(c[0] == 0x2da for sp in trace for c in sp['chars']):
        return data, 0
    from reflow import _glyphs, _apply_glyph_moves
    def pairs(gl, original):
        for a, b in zip(gl, gl[1:]):
            if (a['char'], b['char']) == ('˚', 'A'):
                a, b = b, a
            if a['char'] != 'A' or b['char'] != '˚' or a['size'] < 4:
                continue
            em = a['size']
            if abs(b['size']-em) > .05 or abs((a['right']-a['x'])-(b['right']-b['x'])) > .05:
                continue
            if original and abs(a['x']-b['x']) > .05:
                continue
            rise = (a['y']-b['y']) / em
            if .08 < rise < .4:
                yield a, b, rise
    before = list(pairs(_glyphs(src), True))
    after = list(pairs(_glyphs(page), False))
    if len(before) != len(after):
        return data, 0
    moves = []
    for (_, _, rise), (a, b, delta) in zip(before, after):
        dx = b['x']-a['x']
        if abs(delta-rise) > .02 or not .4*a['size'] < abs(dx) < 1.2*a['size']:
            continue
        for glyph, shift in ((a, dx/2), (b, -dx/2)):
            moves.append((shift, 0, lambda x,y,s,g=glyph: abs(x-g['x'])+abs(y-g['y'])+abs(s-g['size']) < .04))
    updated, count = _apply_glyph_moves(data, page.rect.height, moves)
    return (updated, count) if count == len(moves) else (data, 0)


def acute_words(src, page, data, trace):
    """Close artificial gaps around overprinted TeX accents in Latin names."""
    if not any(c[0] == 180 for sp in trace for c in sp['chars']):
        return data, 0
    from reflow import _glyphs, _apply_glyph_moves
    source = _glyphs(src)
    target = _glyphs(page)
    text = ''.join(g['char'] for g in target)
    moves = []
    occupied = set()
    for i, accent in enumerate(source):
        if accent['char'] != '´' or not i or i+1 >= len(source):
            continue
        em = accent['size']
        if em < 4 or abs(source[i+1]['x'] - accent['x']) > .16*em:
            continue
        # Start one character before the accent, and keep the suffix together.
        j = i+1
        while j < len(source) and j-i < 20:
            g = source[j]
            if (not re.fullmatch('[A-Za-zı´]', g['char']) or abs(g['y']-accent['y']) > .05*em
                    or g['x'] - source[j-1]['right'] > .12*em):
                break
            j += 1
        start = i-1
        while start > 0 and i-start < 16:
            prev = source[start-1]
            if (not re.fullmatch('[A-Za-z]', prev['char'])
                    or abs(prev['y']-accent['y']) > .05*em
                    or abs(prev['right']-source[start]['x']) > .1*em):
                break
            start -= 1
        word = source[start:j]
        token = ''.join(g['char'] for g in word)
        if (not re.fullmatch('[A-Za-z]+´[A-Za-zı][A-Za-zı´]*', token) or text.count(token) != 1
                or abs(source[i-1]['right']-source[i+1]['x']) > .12*em):
            continue
        idx = text.index(token)
        got = target[idx:idx+len(word)]
        size = got[0]['size']
        if size < 4 or any(k in occupied or abs(g['y'] - got[0]['y']) > .05*size
                           or abs(g['size']-size) > .05*size for k,g in enumerate(got,idx)):
            continue
        delta = [got[0]['right']+(s['x']-word[0]['right'])*size/em-t['x']
                 for s,t in zip(word[1:], got[1:])]
        if (not any(d < -.3*size for d in delta) or min(delta) < -size
                or max(delta) > .08*size or any(d > p+.08*size for p,d in zip(delta,delta[1:]))):
            continue
        for g,dx in zip(got[1:],delta):
            if abs(dx) > .08*size:
                moves.append((dx, g))
        occupied.update(range(idx,idx+len(word)))
    # Accent and base often have the exact same origin. Apply their common
    # displacement once per draw, not once per matching glyph.
    unique = []
    for dx,g in moves:
        if any(pred(g['x'],g['y'],g['size']) for _,_,pred in unique):
            continue
        unique.append((dx, 0, lambda x,y,s,g=g: abs(x-g['x'])+abs(y-g['y'])+abs(s-g['size']) < .04))
    updated, count = _apply_glyph_moves(data, page.rect.height, unique)
    return (updated, count) if count == len(moves) else (data, 0)


def _math(trace):
    result = defaultdict(list)
    for span in trace:
        if span['type'] != 0 or not span['font'].startswith('CM') or span['dir'] != (1., 0.):
            continue
        for code, _, point, _ in span['chars']:
            result[span['font'], code].append((*point, span['size']))
    return result


def _project(x, y, width, pairs):
    # Every nearby glyph must imply the same translation and scale. This
    # rejects reordered variables, partial matches, and unrelated table rules.
    votes = []
    above = below = False
    for (u, v, size), (a, b, new_size) in pairs:
        if x - .1 <= u < x + width - .25 and abs(v - y) < 7 and size > 0:
            above |= v < y
            below |= v > y
            scale = new_size / size
            votes.append((a + (x-u)*scale, b + (y-v)*scale, scale))
    if len(votes) < 2 or not below or (above and len(votes) < 3):
        return None
    left, top, scale = votes[0]
    if not .6 < scale <= 1.1 or abs(left-x) + abs(top-y) < .5:
        return None
    if any(abs(a-left) > .12 or abs(b-top) > .12 or abs(s-scale) > .005 for a,b,s in votes):
        return None
    return left, top, scale


def _clear_rule(page, data, anchors):
    """Lower a translated formula row touching the bottom of a ruled block."""
    import formula_groups as fg
    import text_order
    lines = [d['rect'] for d in drawing_bounds.paths(page)
             if d['rect'].height < .1 and d['rect'].width > 100]
    if not lines:
        return [], {}
    try:
        ops = fg.order.parse_ops(data)
        runs = fg.read_runs(page, ops)
    except (ValueError, RuntimeError, text_order.Unsupported):
        return [], {}
    for line in lines:
        y = line.y0
        if not any(line.x0 <= x < line.x1 and 3 < top-y < 8 for x, top in anchors):
            continue
        cjk = [r for r in runs if y < r.y < y+10 and re.search('[一-鿿]', r.text)]
        if not cjk:
            continue
        baseline = cjk[0].y
        em = cjk[0].size
        if not 7 < em < 14 or baseline-y > em:
            continue
        # Require a full-width row under the rule, with room before the next line.
        row = [r for r in runs if y < r.y < baseline + .65*em or
               (y-.5*em < r.y <= y and r.name.startswith('CMEX'))]
        if (not row or abs(min(r.x for r in row) - line.x0) > em
                or not any(r.x0 <= max(t.right for t in row) <= r.x1 + em
                           and abs(r.y0-y) < .2 for r in lines)
                or not any(r.name.startswith('CMEX') for r in row)
                or any(baseline + .65*em <= r.y < baseline + 1.75*em for r in runs)):
            continue
        shift = 1.42*em - (baseline-y)
        edits = []
        for r in row:
            op = ops[r.pos-1]
            if not r.safe or op.name not in ('TD', 'Tm'):
                break
            vals = [v for _, v in op.operands]
            if (abs(vals[-2]-r.x) > .02 or abs(page.rect.height-vals[-1]-r.y) > .02
                    or (op.name == 'Tm' and vals[:4] != [1,0,0,1])):
                break
            vals[-1] -= shift
            draw = " ".join(f"{v:.7f}" for v in vals) + " " + op.name
            edits.append((op.start, op.end, (" "+draw+" ").encode()))
        else:
            return edits, {pt:shift for pt in anchors if y < pt[1] < baseline+.65*em}
    return [], {}


def fractions(src, page, data, source_trace):
    """Relocate stranded fraction and radical strokes, never original displays."""
    if page.rotation or len(page.get_contents()) != 1 or b' 0 l S 0 g 0 G n Q' not in data:
        return data, 0
    before = _math(source_trace)
    if not before:
        return data, 0
    after = _math(page.get_texttrace())
    pairs = [pair for key, items in before.items() if len(items) == len(after[key])
             for pair in zip(items, after[key])]
    rules = [d['rect'] for d in drawing_bounds.paths(src) if d['type']=='s' and d['rect'].height < .01]
    height = page.rect.height
    moves = []
    roots = [u for (font, code), items in before.items() if code == ord('√') for u in items]
    for m in _STROKE.finditer(data):
        x, y, w = float(m['x']), height-float(m['y']), float(m['w'])
        if not 3 < w < 55 or not any(abs(r.x0-x)+abs(r.y0-y)+abs(r.width-w)<.04 for r in rules):
            continue
        # For a radical bar the radicand alone lies below the rule. Require
        # the matching radical sign just left of it, otherwise a numerator.
        if not (any(x-.1 <= u < x+w-.25 and 0 < y-v < 7 for (u,v,_), _ in pairs)
                or any(0 < x-u < 1.2*size and abs(v-y) < .2*size for u,v,size in roots)):
            continue
        pos = _project(x, y, w, pairs)
        if pos and 0 <= pos[0] < page.rect.width-w*pos[2] and 0 < pos[1] < height:
            moves.append((m, pos))
    if not moves:
        return data, 0
    edits, shifts = _clear_rule(page, data, [p[:2] for _,p in moves])
    for m,(x,y,s) in moves:
        y += shifts.get((x,y),0)
        matrix = f"{s:.7f} 0 0 {s:.7f} {x:.6f} {height-y:.6f} ".encode()
        edits.append((*m.span('matrix'),matrix))
    for start,end,value in sorted(edits, reverse=True):
        data = data[:start]+value+data[end:]
    return data, len(edits)

