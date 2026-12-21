"""Pack a self-contained CID fraction, never a nearby or shared drawing."""
from dataclasses import replace
import re

import pymupdf as fitz

from formula_groups import Group, PREFIX, order
from formula_rules import Rule, _numbers


def aligned(left, row, right, x, y, length):
    """Require a parenthesized inline stack with two independently aligned rows."""
    em = left.em
    if not (2 <= len(row) <= 12 and left.text.endswith('(') and right.text.startswith(')')
            and left.font == right.font != row[0].font and not left.math
            and abs(left.y-right.y) < .02 and abs(em-right.em) < .02
            and .12*em < left.y-y < .4*em and .4*em < length < 4*em
            and 0 <= x-left.right < .3*em and 0 <= right.x-x-length < .3*em):
        return False
    if not all(r.math and r.font == row[0].font and len(r.text) == 1 and r.text.isalnum()
               and len(r.raw) == 2 and len(r.offsets) == 1 and r.offsets[0][2] > 0
               and r.color == (0., 0., 0.) and .39*em < r.em < .85*em
               and abs(r.size-r.em) < .01 and x-.01 <= r.x < r.right <= x+length+.01
               and .06*em < abs(r.y-y) < .85*em for r in row):
        return False
    top = [r for r in row if r.y < y]
    bottom = [r for r in row if r.y > y]
    if not top or not bottom or top+bottom != list(row):
        return False
    if abs(top[0].em-bottom[0].em) > .02 or bottom[0].y-y < .4*em:
        return False
    for part in (top, bottom):
        if (abs(part[0].x + part[-1].right - 2*x - length) > .12*em
                or any(not -.02 < b.x-a.right < .18*em for a, b in zip(part, part[1:]))
                or any(not (abs(r.y-part[0].y) < .02 and abs(r.em-part[0].em) < .02
                            or r.em < .85*part[0].em and r.y < part[0].y) for r in part)):
            return False
    return abs(x-row[0].x) < .01 and length-.08*em < top[-1].right-x


def _child(doc, ref):
    if ref[2] != 'Type0' or ref[5] != 'Identity-H' or not re.fullmatch(r'[A-Za-z0-9_.+-]+', ref[4]):
        return None
    xref = ref[0]
    m = fitz.mupdf
    root = m.pdf_new_indirect(fitz._as_pdf_document(doc), xref, 0)
    children = m.pdf_dict_gets(root, 'DescendantFonts')
    if m.pdf_array_len(children) != 1 or not m.pdf_is_stream(m.pdf_dict_gets(root, 'ToUnicode')):
        return None
    child = m.pdf_array_get(children, 0)
    font = m.pdf_dict_gets(m.pdf_dict_gets(child, 'FontDescriptor'), 'FontFile3')
    if (m.pdf_dict_get_name(child, m.pdf_new_name('Subtype')) == 'CIDFontType0'
            and m.pdf_is_stream(font) and m.pdf_dict_get_name(font, m.pdf_new_name('Subtype')) == 'CIDFontType0C'):
        return child
    return None


def candidates(page, fonts, ops, runs):
    """Only unscaled, double-Y-inverted pages; never relax the general Run.safe test."""
    if (not ops or ops[0].name != 'cm' or _numbers(ops[0]) != (1, 0, 0, -1, 0, page.rect.height)
            or tuple(page.transformation_matrix) != (1, 0, 0, -1, 0, page.rect.height)
            or any(name.startswith(PREFIX) for name in fonts)
            or any(op.name in ('gs','Ts','Tz','Tc','Tw','Tr','W','W*','BDC','BMC','BI','"',"'")
                   or (op.name == 'cm' and _numbers(op)[:4] != (1, 0, 0, 1)
                       and [q.name for q in ops[n-1:n+3]] != ['q','cm','Do','Q'])
                   for n, op in enumerate(ops[1:], 1))):
        return
    by_pos = {r.pos: j for j, r in enumerate(runs)}
    paths = None
    for i, op in enumerate(ops):
        if op.name != 'S' or i < 20 or i+4 >= len(ops):
            continue
        if [o.name for o in ops[i-10:i+5]] != 'ET CS SCN w J j d M m l S Q BT Tm TJ'.split():
            continue
        if (_numbers(ops[i-8]) != (0,) or _numbers(ops[i-6]) != (0,) or _numbers(ops[i-5]) != (0,)
                or ops[i-4].operands != [('arr', []), ('num', 0)]):
            continue
        j = by_pos.get(i+4)
        if not j or not runs[j].text.startswith(')'):
            continue
        start = next((k for k in range(i-11, max(1, i-75), -1) if ops[k].name in ('q', 'Q')), None)
        if start is None or [o.name for o in ops[start-1:start+3]] != ['ET','q','cm','Tf']:
            continue
        if not re.fullmatch(r'(?:Tf )?BT Tm TJ ET (?:(?:Tf )?BT Tm TJ ET )+',
                            ''.join(o.name+' ' for o in ops[start+2:i-9])):
            continue
        prev = by_pos.get(start-2)
        if prev is None:
            continue
        row = runs[prev+1:j]
        if len(row) != sum(o.name == 'TJ' for o in ops[start:i]) or not row:
            continue
        if any(_numbers(ops[r.pos-1])[:4] != (1,0,0,-1)
               or ops[r.pos].operands != [('arr', [('str', r.raw)])] for r in row):
            continue
        first = row[0]
        u, v = _numbers(ops[first.pos-1])[4:]
        dx, dy = first.x-u, first.y-v
        if any(abs(r.x-dx-_numbers(ops[r.pos-1])[4]) > .01 or
               abs(r.y-dy-_numbers(ops[r.pos-1])[5]) > .01 for r in row):
            continue
        a, b = _numbers(ops[i-2])
        c, d = _numbers(ops[i-1])
        x, y, length = dx+a, dy+b, c-a
        width, = _numbers(ops[i-7])
        left = runs[prev]
        if b != d or not .05 < width < .1*left.em or not aligned(left, row, runs[j], x, y, length):
            continue
        if paths is None:
            paths = page.get_drawings()
        matches = [p for p in paths if p['type'] == 's' and len(p['items']) == 1
                   and p['items'][0][0] == 'l' and p['color'] == (0.,0.,0.) and p['stroke_opacity'] == 1
                   and abs(p['width']-width) < .01 and abs(p['rect'].x0-x) < .01
                   and abs(p['rect'].y0-y) < .01 and abs(p['rect'].width-length) < .01 and not p['rect'].height]
        if len(matches) != 1:
            continue
        # Refuse unrelated paint, even outside the group's q...Q block.
        area = fitz.Rect(x, y-.7*left.em, x+length, y+.65*left.em)
        if any(k != 'fill-text' and seq != matches[0]['seqno'] and area.intersects(box)
               for seq, (k, box) in enumerate(page.get_bboxlog())):
            continue
        if any(r.x < area.x1 and r.right > area.x0 and area.y0 < r.y < area.y1
               for r in runs[:prev] + runs[j+1:]):
            continue
        child = _child(page.parent, fonts[first.font])
        if child is None:
            continue
        # The source is a single black, butt-ended, solid stroke. Recompose its
        # endpoints in default PDF space, outside the nested source transforms.
        yy = page.rect.height-y
        source = f'0 J [] 0 d {width:.6f} w {x:.6f} {yy:.6f} m {x+length:.6f} {yy:.6f} l S'.encode()
        rule = Rule(ops[i-9].start, op.end, x, y, length, width, source)
        seed = next((r for r in row if r.text.isalpha()), first)
        anchor = replace(seed, pos=first.pos, x=x, right=x+length, y=left.y, em=left.em, size=left.em)
        group = Group(tuple(row), anchor, rules=(rule,))
        marker = (f' BT /{group.key} {left.em:.6f} Tf 1 0 0 -1 {a:.6f} {left.y-dy:.6f} Tm '
                  f'<{seed.raw.hex()}> Tj ET ').encode()
        yield group, child, (ops[start+2].start, op.end, marker)
