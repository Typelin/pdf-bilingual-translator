"""Recognize owned TeX strokes. Never transfer a drawing by clipping its neighbourhood."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    start: int
    end: int
    x: float
    y: float
    length: float
    thickness: float
    source: bytes
    mask: bool = False


def _numbers(op):
    return tuple(v for t, v in op.operands if t == 'num')


def _strokes(page, ops, data):
    paths = [d for d in page.get_drawings() if d['type']=='s' and d['color']==(0.,0.,0.)
             and d['stroke_opacity']==1. and len(d['items'])==1 and d['items'][0][0]=='l']
    for i, op in enumerate(ops):
        if op.name != 'S' or i < 8 or i+2 >= len(ops):
            continue
        part = ops[i-8:i+3]
        if [o.name for o in part] != ['ET','q','cm','d','J','w','m','l','S','Q','BT']:
            continue
        _, q, cm, dash, cap, w, start, end, _, close, _ = part
        coords = _numbers(cm)
        if (coords[:4] != (1,0,0,1) or _numbers(start)!=(0,0) or _numbers(end)[1]!=0
                or _numbers(cap)!=(0,) or dash.operands != [('arr',[]),('num',0)]):
            continue
        x, y = coords[4], page.rect.height-coords[5]
        size, length = _numbers(w)[0], _numbers(end)[0]
        if not (.05 < size < 2 and 1 < length < 80):
            continue
        matches = [p for p in paths if abs(p['rect'].x0-x)<.01 and abs(p['rect'].y0-y)<.01
                   and abs(p['rect'].x1-x-length)<.01 and abs(p['rect'].y1-y)<.01 and abs(p['width']-size)<.01]
        if len(matches)==1:
            yield i-9, Rule(q.start, close.end, x, y, length, size, data[q.start:close.end])


def groups(page, ops, runs, data):
    from formula_groups import Group
    by_pos = {r.pos: i for i,r in enumerate(runs)}
    for pos, line in _strokes(page, ops, data):
        i = by_pos.get(pos)
        if i is None or i+1 >= len(runs):
            continue
        a,b = runs[i:i+2]
        if b.pos != pos+14:
            continue
        if a.text=='√' and a.math and abs(a.right-line.x)<.1 and abs(a.y-line.y)<.15*a.em:
            end = line.x + line.length
            j = i+1
            while j < min(i+20,len(runs)):
                r = runs[j]
                if not (line.x-.1*a.em <= r.x < end-.02 and r.right <= end+.15*a.em
                        and .18*a.em < r.y-line.y < 1.25*a.em and len(r.text) <= 4):
                    break
                j += 1
            if j==i+1 or abs(runs[j-1].right-end)>.16*a.em:
                continue
            # Avoid extracting a radical nested inside a wider fraction.
            if any(o.name=='S' for o in ops[max(0,pos-12):pos]+ops[runs[j-1].pos+1:runs[j-1].pos+11]):
                continue
            members, anchor = runs[i:j], a
        elif (i>0 and a.text.isdecimal() and b.text.isdecimal() and len(a.text)==len(b.text)==1
              and abs(a.x-b.x)<.1 and abs(line.x-a.x)<.1 and abs(line.length-(a.right-a.x))<.1
              and a.y < line.y < b.y and .7*a.em < b.y-a.y < 1.3*a.em
              and runs[i-1].text in ('=', '≡', '≔', '≤', '≥', '≥−', '≤−', '+', '−')
              and 0 < a.x-runs[i-1].right < runs[i-1].em and a.y<runs[i-1].y<b.y):
            members, anchor = runs[i-1:i+2], runs[i-1]
        else:
            continue
        eq = i-1
        if eq >= 2 and runs[eq].text in ('=', '≡', '≔', '≤', '≥', '≥−', '≤−'):
            base, sub, sign = runs[eq-2:eq+1]
            if (base.math and base.text.isalpha() and len(base.text)==1 and len(sub.text)==1
                    and sub.text.isalnum() and .45*base.em < sub.em < .85*base.em
                    and .05*base.em < sub.y-base.y < .45*base.em
                    and abs(sub.x-base.right) < .3*base.em and abs(sign.y-base.y) < .08*base.em
                    and 0 < sign.x-sub.right < .65*base.em and 0 < a.x-sign.right < .7*base.em):
                left = eq-2
                if left and runs[left-1].text in ('˜','ˆ','¯') and abs(runs[left-1].x-base.x) < .5*base.em:
                    left -= 1
                members = runs[left:i+1] + members[1:] if a.text=='√' else runs[left:i+2]
                anchor = base
        if all(r.safe and r.x<r.right and r.color==(0.,0.,0.) for r in members):
            yield Group(tuple(members),anchor,(line,))


def render(group, marker, height):
    scale = marker.em / group.anchor.em
    result = []
    for line in group.rules:
        dx = marker.x - scale*group.anchor.x
        dy = height-marker.y - scale*(height-group.anchor.y)
        # Preserve the actual original path operators and stroke properties.
        result.append(f' q 0 G {scale:.7f} 0 0 {scale:.7f} {dx:.6f} {dy:.6f} cm '.encode()+line.source+b' Q ')
    return b''.join(result)
