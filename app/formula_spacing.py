"""Reserve the actual expanded advance when native layout uses only the base ink."""
from dataclasses import replace


def _bounds(r, groups):
    g = groups.get(r.font)
    if not g:
        return r.x, r.right
    scale = r.em / g.anchor.em
    x0 = r.x + (g.left - g.anchor.x) * scale
    return x0, x0 + g.width * scale


def _backtrack(marker, space, text, groups):
    # Some native layouts use the declared advance for NBSP but only the base
    # ink for the next CJK run. The NBSP can then sit *after* that run.
    return (marker.font in groups and space.text.isspace() and len(text.text)==1
            and '\u3400' <= text.text <= '\u9fff' and marker.x < text.x < space.x
            and text.x < _bounds(marker,groups)[1] and abs(space.y-text.y)<.05*marker.em
            and abs(marker.y-text.y)<.1*marker.em and abs(text.em-marker.em)<.2*marker.em
            and space.x < _bounds(marker,groups)[1]+.7*marker.em)


def _line(runs, i, groups):
    base = runs[i]
    em = base.em
    def belongs(a, b):
        return (abs(b.y-base.y) < .59*em and .4*em < b.em < 1.3*em and
                -.8*em < b.x-a.x and b.x < _bounds(a, groups)[1] + 1.4*em)
    start = end = i
    while start and belongs(runs[start-1], runs[start]) and abs(runs[start-1].y-base.y) < .59*em:
        start -= 1
    while end+1 < len(runs):
        if not belongs(runs[end], runs[end+1]) and not (end>0 and _backtrack(*runs[end-1:end+2],groups)):
            break
        end += 1
    return start, end


def fit(runs, ops, groups, width, obstacles=()):
    """Keep unmodified rows byte-identical. Never stretch across a column gap."""
    result = list(runs)
    edits = []
    last = -1
    for i, marker in enumerate(runs):
        if i <= last or marker.font not in groups:
            continue
        start, end = _line(runs, i, groups)
        if start <= last:
            start = last+1
        row = runs[start:end+1]
        shifts = [0.0]
        em = marker.em
        for j,(a, b) in enumerate(zip(row, row[1:])):
            dx = 0.
            if a.font in groups or b.font in groups:
                x1, x2 = _bounds(a, groups)[1], _bounds(b, groups)[0]
                if (x1-x2 > .045*em and b.x > a.x+.25*em and
                        not (b.em < .82*a.em and abs(b.y-a.y) > .20*a.em) and
                        abs(a.y-b.y) < .45*em):
                    dx = x1-x2+.045*em
                # A rejoined wrapped relation needs room before a fraction bar.
                # Its stroke can touch the relation even without glyph overlap.
                if (a.font in groups and b.font in groups and groups[b.font].rules
                        and groups[a.font].runs[-1].text in ('=', '≤', '≥')
                        and abs(groups[b.font].rules[0].x-groups[b.font].left)<.02
                        and b.x > a.x and abs(a.y-b.y)<.1*em):
                    dx = max(dx, x1-x2+.18*em)
            if j and _backtrack(row[j-1], a, b, groups):
                dx = a.right-b.x
            shifts.append(shifts[-1]+dx)
        extra = shifts[-1]
        if not extra:
            continue
        last = end
        x0 = min(r.x for r in row)
        edge = max(_bounds(r, groups)[1] for r in row)
        # A short row can use trailing room up to the nearest occupied run.
        right = min(width, edge + extra)
        if edge-x0 >= .40*width:
            right = edge
        for r in runs[:start]+runs[end+1:]:
            if r.x >= edge-.1 and abs(r.y-marker.y) < .78*em:
                right = min(right, max(edge, r.x-.1*em))
        if any(x0 < x2 and right > x1 and marker.y-em < y2 and marker.y+.3*em > y1
               for x1,y1,x2,y2 in obstacles):
            continue
        scale = min(1., (right-x0) / (edge-x0+extra))
        if scale < .90 or not all(r.safe and abs(r.size-r.em)<.01 and
                [o.name for o in ops[r.pos-3:r.pos+2]] == ['BT','Tf','TD','Tj','ET'] for r in row):
            continue
        for k, (r, shift) in enumerate(zip(row, shifts), start):
            x = x0 + (r.x-x0+shift)*scale
            y = marker.y + (r.y-marker.y)*scale
            result[k] = replace(r, x=x, y=y, em=r.em*scale, size=r.size*scale,
                                right=x+(r.right-r.x)*scale)
            if r.font in groups or (scale == 1 and not shift):
                continue
            tf, td = ops[r.pos-2:r.pos]
            old_y = td.operands[1][1]
            if abs(td.operands[0][1]-r.x) > .01:
                raise ValueError('unexpected native line transform')
            edits.append((tf.start, td.end, f' /{r.font} {r.size*scale:.6f} Tf {x:.6f} {old_y+r.y-y:.6f} TD '.encode()))
    return result, edits
