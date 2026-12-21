"""Reserve each physical line of a wrapped TeX expression in its own column."""
from dataclasses import replace
import re
import pymupdf as fitz

from formula_groups import Group
from formula_inline import _part, _prose


def _letter(r):
    return (r.math and len(r.raw) == len(r.text) == 1 and 0x1d400 <= ord(r.text) <= 0x1d7ff
            and abs(r.em-r.size)<.01 and .20*r.em < r.right-r.x < 1.4*r.em)


def _wrapped(left, right):
    return (left.text in ('+', '=', '−', '≤', '≥') and left.math and right.math
            and left.x-right.x > 12*left.em and .4*left.em < right.y-left.y < 1.65*left.em
            and abs(left.em-right.em)<.02)


def _advance(page, fonts, ops, r):
    """Replace an erased show with an adjustment of exactly the same advance."""
    doc = page.parent
    font = fonts[r.font]
    eff_size = r.size * r.numeral_scale if r.numeral_scale else r.size
    if font[2] not in ('Type1', 'TrueType') or (abs(r.size-r.em) > .01 and not r.numeral_scale):
        return None
    kind, first = doc.xref_get_key(font[0], 'FirstChar')
    mode, widths = doc.xref_get_key(font[0], 'Widths')
    if mode == 'xref':
        widths = doc.xref_object(int(widths.split()[0])).strip()
    if kind != 'int' or not widths.startswith('['):
        return None
    entries = widths[1:-1].split()
    codes = [c-int(first) for c in r.raw]
    if not all(0 <= c < len(entries) for c in codes):
        return None
    if not all(re.fullmatch(r'[+-]?(?:\d+\.?\d*|\.\d+)', entries[c]) for c in codes):
        return None
    total = sum(float(entries[c]) for c in codes)
    op = ops[r.pos]
    if op.name == 'TJ':
        total -= sum(x for kind,x in op.operands[0][1] if kind == 'num')
    return total*eff_size/1000


def _chain(members, baseline, em):
    first = members[0]
    seed = next((r for r in members if _letter(r) and abs(r.em-em)<.02), None)
    if not seed or not all(r.safe and r.color == (0.,0.,0.) for r in members):
        return None
    left = min(r.x for r in members)
    right = max(r.right for r in members)
    if abs(left-first.x) > .05 or not 1.3*em < right-left < 14*em:
        return None
    copies = max(2, round((right-left)/(seed.right-seed.x)))
    if copies > 48:
        return None
    anchor = replace(seed, pos=first.pos, x=left, y=baseline, right=left+seed.right-seed.x)
    return Group(tuple(members), anchor, copies=copies, positioned=True)


def wrapped_sums(page, ops, runs):
    """Keep a parenthesized sum ending in '= <digit>)' across a line break.

    Only top-level text shows are eligible. The right-hand side must have its
    own show and be followed immediately by a closing delimiter and prose.
    Carry the digit with the sum while preserving its original text advance.
    """
    for i, first in enumerate(runs):
        if not i or first.text != '∑' or not first.math or not _part(first):
            continue
        prev = runs[i-1]
        em, base = first.em, prev.y
        if not (_prose(prev) and prev.text.endswith('(') and .45*em < base-first.y < .9*em
                and -.1*em < first.x-prev.right < .7*em):
            continue
        edge = first.right
        for j in range(i+1, min(i+36, len(runs)-2)):
            r = runs[j]
            if (not _part(r) or not .45*em < r.em < 1.1*em or abs(r.y-base) > .78*em
                    or r.x < first.x-.1*em or not -2.4*em < r.x-edge < .7*em):
                break
            edge = max(edge,r.right)
            if r.text != '=' or abs(r.y-base) > .12*em or abs(r.em-em) > .02:
                continue
            digit, tail = runs[j+1:j+3]
            if not (digit.numeral_scale and digit.color == first.color and len(digit.raw) == 1
                    and digit.text.isdecimal() and .18*em < digit.right-digit.x < 1.1*em
                    and abs(digit.size-em) < .02 and r.x-digit.x > 8*em
                    and .9*em < digit.y-base < 1.65*em
                    and _prose(tail) and tail.text.startswith(')') and abs(digit.y-tail.y) < .05
                    and abs(digit.right-tail.x) < .18*em
                    and any(v.em < .85*em and v.y < base for v in runs[i+1:j])
                    and any(v.em < .85*em and v.y > base for v in runs[i+1:j])):
                break
            if any(o.name not in ('Tf','Tm','Td','TD','TJ','Tj') for o in ops[first.pos+1:tail.pos]):
                break
            # Reject unrelated ink on either line, even on pages with XObjects.
            areas = (fitz.Rect(first.x, base-em, edge, base+.45*em),
                     fitz.Rect(digit.x, digit.y-em, digit.right, digit.y+.25*em))
            if any(kind != 'fill-text' and any(area.intersects(box) for area in areas)
                   for kind,box in page.get_bboxlog()):
                break
            # Keep the source's spacing around the relation when unfolding.
            gap = r.x - runs[j-1].right
            x = edge + (gap if .10*em <= gap <= .5*em else .22*em)
            moved = replace(digit, x=x, right=x+digit.right-digit.x, y=base, em=digit.size, safe=True)
            group = _chain([*runs[i:j+1], moved],base,em)
            if group:
                yield group
            break


def _num_or_math(r):
    if r.color != (0., 0., 0.) or r.x >= r.right:
        return False
    if r.safe and (r.math or re.fullmatch(r'[0-9.,+−*/:]+', r.text)):
        return True
    return bool(r.numeral_scale and r.text.isdecimal())


def wrapped_relations(page, ops, runs):
    """Unfold an inline numeric/math relation wrapped after an arrow/operator.

    Prevents native StylesAndFormulas from fusing the wrapped RHS on line 2
    with unrelated digits/variables on line 1 into a full-column formula box.
    """
    _WRAP_OPS = ('→', '↦', '⇒', '↔', '≤', '≥', '≈', '≠', '×')
    for op_i, op_r in enumerate(runs):
        if op_i == 0 or op_i + 1 >= len(runs):
            continue
        if op_r.text not in _WRAP_OPS or not op_r.math or not op_r.safe:
            continue
        em = op_r.em
        base = op_r.y
        l = op_i - 1
        left_edge = op_r.x
        while l >= 0 and op_i - l <= 12:
            r = runs[l]
            if (not _num_or_math(r) or abs(r.y - base) > .25 * em
                    or not .65 * em < r.size < 1.15 * em
                    or not -1.0 * em < left_edge - r.right < .65 * em):
                break
            left_edge = r.x
            l -= 1
        lhs = runs[l + 1:op_i + 1]
        if len(lhs) < 2 or not any(re.search(r'[0-9A-Za-z]', r.text) for r in lhs[:-1]):
            continue
        prev = runs[l] if l >= 0 else None
        if prev is not None and not (abs(prev.y - base) < .25 * em and prev.right <= lhs[0].x + .3 * em):
            continue
        first_rhs = runs[op_i + 1]
        if not (_num_or_math(first_rhs) and op_r.x - first_rhs.x > 6 * em
                and .75 * em < first_rhs.y - base < 1.75 * em
                and abs(first_rhs.size - em) < .25 * em):
            continue
        r_idx = op_i + 2
        rhs_edge = first_rhs.right
        while r_idx < min(len(runs), op_i + 10):
            r = runs[r_idx]
            if (not _num_or_math(r) or abs(r.y - first_rhs.y) > .25 * em
                    or not .65 * em < r.size < 1.15 * em
                    or not -.2 * em < r.x - rhs_edge < .55 * em):
                break
            rhs_edge = max(rhs_edge, r.right)
            r_idx += 1
        rhs = runs[op_i + 1:r_idx]
        if not rhs or not any(re.search(r'[0-9A-Za-z]', r.text) for r in rhs):
            continue
        tail = runs[r_idx] if r_idx < len(runs) else None
        if tail is None or abs(tail.y - first_rhs.y) > .25 * em:
            continue
        if not (tail.text.startswith((')', ']', ',', '.', ';', ':')) or _prose(tail)):
            continue
        if any(o.name not in ('Tf', 'Tm', 'Td', 'TD', 'TJ', 'Tj') for o in ops[lhs[0].pos + 1:tail.pos]):
            continue
        areas = (
            fitz.Rect(lhs[0].x, base - em, op_r.right, base + .35 * em),
            fitz.Rect(rhs[0].x, first_rhs.y - em, rhs_edge, first_rhs.y + .35 * em),
        )
        if any(kind != 'fill-text' and any(area.intersects(box) for area in areas)
               for kind, box in page.get_bboxlog()):
            continue
        gap = op_r.x - lhs[-2].right
        pad = gap if .12 * em <= gap <= .45 * em else .22 * em
        cur_x = op_r.right + pad
        moved_rhs = []
        prev_ox = rhs[0].x
        for r in rhs:
            dx = r.x - prev_ox
            w = r.right - r.x
            if moved_rhs:
                cur_x = moved_rhs[-1].x + dx
            moved_rhs.append(replace(r, x=cur_x, right=cur_x + w, y=base, safe=True))
            prev_ox = r.x
        members = tuple(lhs) + tuple(moved_rhs)
        left = min(r.x for r in members)
        right = max(r.right for r in members)
        if not 1.3 * em < right - left < 14 * em:
            continue
        seed = next((r for r in members if r.math and len(r.raw) == 1 and r.safe
                     and r.text not in ('.', ',') and r.text.isalnum()
                     and abs(r.em - r.size) < .01 and .10 * em < r.right - r.x < 1.4 * em
                     and re.search(r'math|cmmi|cmsy|txmi', r.name, re.I)), None) or op_r
        if len(seed.raw) != 1 or seed.right <= seed.x:
            continue
        copies = max(2, round((right - left) / (seed.right - seed.x)))
        if copies > 48:
            continue
        norm_members = tuple(replace(r, safe=True) if r.numeral_scale else r for r in members)
        anchor = replace(seed, pos=lhs[0].pos, x=left, y=base, right=left + seed.right - seed.x)
        yield Group(norm_members, anchor, copies=copies, positioned=True)


def scientific_numbers(page, ops, runs):
    """Keep inline scientific notation (e.g. `1.19 × 10−2`) and microtype-scaled
    decimals/thousands (`107.9`, `79,399`) atomic so BabelDOC's `[0-9]` formula
    heuristic cannot fuse them across lines into adjacent numbers.
    """
    def _is_sci_digit_or_punct(r):
        if r.color != (0., 0., 0.) or r.x >= r.right:
            return False
        if r.text in ('.', ',') and r.safe and len(r.raw) == 1:
            return True
        if r.safe and re.fullmatch(r'[0-9]+', r.text):
            return True
        return bool(r.numeral_scale and r.text.isdecimal())

    def _is_sup_part(r, base_y, em):
        if r.color != (0., 0., 0.) or r.x >= r.right:
            return False
        if not (.52 * em <= r.em <= .86 * em and .15 * em <= base_y - r.y <= .75 * em):
            return False
        return bool(r.text in ('−', '-', '+') or (r.text.isdecimal() and (r.safe or r.numeral_scale)))

    ink = [box for kind, box in page.get_bboxlog() if kind in ('fill-imgmask', 'stroke-path')]
    i = 0
    while i < len(runs):
        r0 = runs[i]
        if not (_is_sci_digit_or_punct(r0) and r0.text.isdecimal()):
            i += 1
            continue
        em = r0.em
        base = r0.y
        # 1) Gather leading mantissa digits + optional '.'/',' + digits.
        j = i + 1
        edge = r0.right
        has_punct = False
        has_scaled = bool(r0.numeral_scale)
        while j < min(i + 8, len(runs)):
            rj = runs[j]
            if (not _is_sci_digit_or_punct(rj) or abs(rj.y - base) > .20 * em
                    or not .80 * em <= rj.size <= 1.20 * em
                    or not -.25 * em <= rj.x - edge <= .35 * em):
                break
            if rj.text in ('.', ','):
                if j + 1 >= len(runs) or not runs[j + 1].text[:1].isdigit():
                    break
                if rj.text == ',':
                    m_dig = re.match(r'(\d+)', runs[j + 1].text)
                    if not m_dig or len(m_dig.group(1)) != 3:
                        break
                has_punct = True
            if rj.numeral_scale:
                has_scaled = True
            edge = max(edge, rj.right)
            j += 1
        end = j
        is_sci = False
        # 2) Optional `× 10^{±d}` tail, or standalone multiplier (`1.7×`, `1.7 × –3.2×`).
        if end < len(runs) and runs[end].text == '×' and runs[end].safe and runs[end].math:
            op_r = runs[end]
            if abs(op_r.y - base) <= .20 * em and -.15 * em <= op_r.x - edge <= .55 * em:
                edge_op = op_r.right
                if (end + 1 < len(runs) and runs[end + 1].text == '10'
                        and _is_sci_digit_or_punct(runs[end + 1])
                        and abs(runs[end + 1].y - base) <= .20 * em
                        and -.15 * em <= runs[end + 1].x - edge_op <= .55 * em):
                    k = end + 2
                    e_sup = runs[end + 1].right
                    while k < min(end + 6, len(runs)):
                        rk = runs[k]
                        if _is_sup_part(rk, base, em) and -.15 * em <= rk.x - e_sup <= .35 * em:
                            e_sup = max(e_sup, rk.right)
                            k += 1
                        else:
                            break
                    if k > end + 2:
                        end = k
                        edge = e_sup
                        is_sci = True
                if not is_sci:
                    # Include standalone multiplier `1.7×` (and paired range `1.7 × –3.2×`).
                    end = end + 1
                    edge = edge_op
                    is_sci = True
                    if (end < len(runs) and runs[end].text in ('–', '-', '—', '~')
                            and runs[end].safe and abs(runs[end].y - base) <= .20 * em
                            and -.15 * em <= runs[end].x - edge <= .55 * em):
                        k = end + 1
                        e2 = runs[end].right
                        while k < min(end + 8, len(runs)):
                            rk = runs[k]
                            if (not _is_sci_digit_or_punct(rk) or abs(rk.y - base) > .20 * em
                                    or not .80 * em <= rk.size <= 1.20 * em
                                    or not -.25 * em <= rk.x - e2 <= .55 * em):
                                break
                            if rk.text in ('.', ',') and (k + 1 >= len(runs) or not runs[k + 1].text[:1].isdigit()):
                                break
                            e2 = max(e2, rk.right)
                            k += 1
                        if (k > end + 1 and k < len(runs) and runs[k].text == '×'
                                and runs[k].safe and runs[k].math
                                and abs(runs[k].y - base) <= .20 * em
                                and -.15 * em <= runs[k].x - e2 <= .55 * em):
                            end = k + 1
                            edge = runs[k].right
        members = runs[i:end]
        if not is_sci and not (has_punct and has_scaled and any(r.math for r in members)):
            i = j
            continue
        i = end
        if len(members) < 2:
            continue
        if any(o.name not in ('Tf', 'Tm', 'Td', 'TD', 'TJ', 'Tj') for o in ops[members[0].pos + 1:members[-1].pos]):
            continue
        left = min(r.x for r in members)
        right = max(r.right for r in members)
        if not .9 * em < right - left < 12 * em:
            continue
        if any(x0 < right and left < x1 and y0 < base + .35 * em and y1 > base - em
               for x0, y0, x1, y1 in ink):
            continue
        # Require a single-byte, safe seed whose font is math-classified so the
        # engine preserves the BtxGroup reservation slot.
        seed = next((r for r in members if r.math and r.text == '×' and len(r.raw) == 1 and r.safe and abs(r.em - r.size) < .01), None)
        if seed is None:
            seed = next((r for r in members if r.math and len(r.raw) == 1 and r.safe and abs(r.em - r.size) < .01), None)
        if seed is None:
            seed = next((r for r in members if len(r.raw) == 1 and r.text.isdecimal() and r.safe and abs(r.em - r.size) < .01), None)
        if seed is None or seed.right <= seed.x:
            continue
        copies = max(2, round((right - left) / (seed.right - seed.x)))
        if copies > 48:
            continue
        norm = tuple(replace(r, safe=True) if r.numeral_scale else r for r in members)
        anchor = replace(seed, pos=members[0].pos, x=left, y=base, right=left + seed.right - seed.x)
        yield Group(norm, anchor, copies=copies, positioned=True)


def groups(page, ops, runs):
    ink = [box for kind, box in page.get_bboxlog() if kind in ('fill-imgmask', 'stroke-path')]
    for i, first in enumerate(runs):
        if i == 0 or not _part(first) or not first.math or not first.safe:
            continue
        prev = runs[i-1]
        start = _wrapped(prev,first)
        if not start and not _prose(prev):
            continue
        sign = first.text == '∑'
        if not (sign or first.text == '(' or _letter(first)):
            continue
        em = first.em
        base = first.y
        if sign:
            body = next((r for r in runs[i+1:i+8] if _letter(r) and abs(r.em-em)<.02), None)
            if not body or not .45*em < body.y-first.y < .9*em:
                continue
            base = body.y
        if not start and (abs(prev.y-base) > .18*em or not -.1*em < first.x-prev.right < 1.5*em):
            continue
        right, j = first.right, i+1
        while j < min(i+40,len(runs)):
            b = runs[j]
            if (not _part(b) or not .45*em < b.em < 1.1*em or abs(b.y-base) > .78*em
                    or b.x < first.x-.1*em or not -2.4*em < b.x-right < .7*em
                    or any(o.name not in ('Tf','Tm','Td','TD') for o in ops[runs[j-1].pos+1:b.pos])):
                break
            right = max(right,b.right)
            j += 1
        if j >= len(runs) or j-i < 3:
            continue
        members = runs[i:j]
        end = _wrapped(members[-1],runs[j])
        if not end and not (_prose(runs[j]) and abs(runs[j].y-base)<.2*em):
            continue
        if not (start or end or sign or first.text == '('):
            continue
        text = ''.join(r.text for r in members)
        if ('�' in text or '√' in text or not (start or end) and
                (text.count('(')!=text.count(')') or not re.search('[=≤≥]',text))):
            continue
        if any(first.x < x1 and right > x0 and base-em < y1 and base+.45*em > y0 for x0,y0,x1,y1 in ink):
            continue
        g = _chain(members,base,em)
        if g:
            yield g


def fractions(page, ops, runs, data):
    """A function definition wraps after '='; transfer the numerator's rule once."""
    from formula_rules import _strokes
    indices = {r.pos:i for i,r in enumerate(runs)}
    for pos,line in _strokes(page,ops,data):
        i = indices.get(pos,0)
        if i < 7 or i+6 >= len(runs):
            continue
        prefix = runs[i-6:i]
        fn, sub, opening, arg, closing, rel = prefix
        em = fn.em
        top = runs[i]
        if (not re.fullmatch('[a-z]{2,5}',fn.text) or not _prose(runs[i-7])
                or not (_letter(arg) and _letter(sub) and _letter(top))
                or (opening.text,closing.text,rel.text) != ('(',')','=')
                or not .5*em < sub.em < .85*em or not .5*em < top.em < .85*em
                or not all(abs(r.y-fn.y)<.4*em and fn.x<=r.x<fn.x+8*em for r in prefix)
                or rel.x-line.x < 12*em or not .6*em < line.y-rel.y < 1.5*em
                or not line.x < top.x < top.right < line.x+line.length
                or not 0 < line.y-top.y < .4*em or runs[i+1].pos!=pos+14):
            continue
        j = i+1
        while j<len(runs) and line.x<=runs[j].x<line.x+line.length:
            if not (line.y < runs[j].y < line.y+em and runs[j].right<=line.x+line.length+.1*em):
                break
            j += 1
        if j < i+2 or j+2>=len(runs) or not _letter(runs[j]) or abs(runs[j].em-em)>.02:
            continue
        body = runs[j]
        if (not 0 <= body.x-line.x-line.length < .4*em or not .12*em < body.y-line.y < .5*em
                or not re.fullmatch('[a-z]{2,6}',runs[j+1].text) or not runs[j+2].text.startswith('(')):
            continue
        k=j+2
        while k < min(j+20,len(runs)) and _part(runs[k]) and abs(runs[k].y-body.y)<.5*em:
            if runs[k].text==')':
                break
            k+=1
        if k>=len(runs) or runs[k].text!=')' or runs[k].right-line.x>12*em:
            continue
        tail = runs[i:k+1]
        if (not all(r.safe and r.color==(0.,0.,0.) for r in tail)
                or any(o.name not in ('Tf','Tm','Td','TD','Tj','TJ') for o in
                       ops[fn.pos:top.pos]+ops[runs[i+1].pos:runs[k].pos])):
            continue
        a = _chain(prefix,fn.y,em)
        if not a:
            continue
        width = runs[k].right-line.x
        copies = round(width/(body.right-body.x))
        if not 2<=copies<=48:
            continue
        marker = replace(body,pos=pos,x=line.x,y=body.y,right=line.x+body.right-body.x)
        yield a
        yield Group(tuple(tail),marker,(line,),copies,positioned=True)


def scripted_calls(page, ops, runs):
    """Bound calls with a compound exponent and a subscript at the same x."""
    ink = [box for kind, box in page.get_bboxlog() if kind in ('fill-imgmask', 'stroke-path')]
    for i, fn in enumerate(runs[:-6]):
        if not (i and fn.math and len(fn.text) == 1 and fn.text.isalpha() and _prose(runs[i-1])
                and runs[i+1].text == '(' and runs[i+1].math and abs(fn.y-runs[i-1].y)<.2*fn.em
                and -.1*fn.em < fn.x-runs[i-1].right < fn.em):
            continue
        em, x, y = fn.em, fn.x, fn.y
        right, depth = fn.right, 0
        upper, lower = [], []
        for j in range(i+1, min(len(runs)-1,i+40)):
            b = runs[j]
            if (not (_part(b) or b.text == ';' or (b.em < .85*em and re.fullmatch('[a-z]{1,3}',b.text)))
                    or not .45*em < b.em < 1.1*em or abs(b.y-y) > .78*em
                    or not x <= b.x < x+14*em or not -2.4*em < b.x-right < .7*em
                    or any(o.name not in ('Tf','Tm','Td','TD') for o in ops[runs[j-1].pos+1:b.pos])):
                break
            right = max(right, b.right)
            if b.em < .85*em:
                if b.y < y-.2*em:
                    upper.append(b.x)
                elif b.y > y+.08*em:
                    lower.append(b.x)
            depth += b.text.count('(')-b.text.count(')')
            if depth:
                continue
            after = runs[j+1]
            if (b.text == ')' and abs(b.y-y)<.1*em and not after.math
                    and (_prose(after) or after.text.startswith(('.',',',';')))
                    and len(upper)>=3 and any(abs(a-c)<.3*em for a in upper for c in lower)
                    and not any(x < x1 and right > x0 and y-em < y1 and y+.5*em > y0 for x0,y0,x1,y1 in ink)):
                g = _chain(runs[i:j+1],y,em)
                if g:
                    yield g
            break


def coefficients(page, ops, runs, data):
    """Keep a numeric fraction together with the math function it multiplies."""
    from formula_rules import _strokes
    by_pos = {r.pos: i for i, r in enumerate(runs)}
    for pos, line in _strokes(page, ops, data):
        i = by_pos.get(pos, 0)
        if not i or i+5 >= len(runs) or not _prose(runs[i-1]):
            continue
        top, bottom, fn = runs[i:i+3]
        em = fn.em
        if not (bottom.pos == pos+14 and top.font == bottom.font == fn.font
                and re.fullmatch('[a-z]{2,5}', fn.text) and abs(fn.em-fn.size)<.01
                and .1*em < fn.y-line.y < .4*em and 0 < fn.x-line.x-line.length < .6*em
                and top.y < line.y < bottom.y and .5*em < bottom.y-top.y < 1.2*em
                and abs(runs[i-1].y-fn.y) < .15*em and 0 <= top.x-runs[i-1].right < em
                and all(r.text.isdecimal() and .5*em < r.em < .85*em
                        and abs(r.x-line.x)<.1 and abs(r.right-line.x-line.length)<.1
                        for r in (top, bottom))):
            continue
        depth = 0
        for j in range(i+3, min(len(runs),i+27)):
            r = runs[j]
            if (not (_part(r) or (depth and r.font == fn.font and re.fullmatch('[a-z]{1,3}',r.text)))
                    or not .45*em < r.em < 1.1*em or abs(r.y-fn.y) > .6*em
                    or not fn.x < r.x < line.x+12*em or not -em < r.x-runs[j-1].right < .65*em
                    or any(o.name not in ('Td','TD','Tf','Tm') for o in ops[runs[j-1].pos+1:r.pos])):
                break
            depth += r.text.count('(')-r.text.count(')')
            if depth < 0:
                break
            if depth == 0 and r.text == ')':
                g = _chain(runs[i:j+1],fn.y,em)
                if g and all(o.name in ('Td','TD','Tf','Tm') for o in ops[bottom.pos+1:fn.pos]):
                    yield replace(g, rules=(line,))
                break


def emit(page, fonts, ops, group, stride):
    """Use only TJ adjustments: neither the text line matrix nor Td changes."""
    first, a = group.runs[0], group.anchor
    if abs(first.y-a.y) > .02 and first.text not in ('∑','�','ˆ','˜') and not group.rules:
        return None
    out = {}
    for r in group.runs:
        if r.suffix_show:
            # The identifier recognizer requires an independent next text position.
            out[r.pos] = r.suffix_show
            continue
        value = _advance(page,fonts,ops,r)
        if value is None:
            return None
        if r is first:
            op = ops[r.pos]
            lead = 0.
            if op.name == 'TJ':
                for kind,v in op.operands[0][1]:
                    if kind == 'str':
                        break
                    lead += v
            eff_first = r.size * r.numeral_scale if r.numeral_scale else r.size
            start = 0. if first.prefix_show else (lead*eff_first+1000*(first.x-a.x))/a.em
            stop = stride*group.copies-start-1000*value/a.em
            rise = first.y-a.y
            out[r.pos] = first.prefix_show + (f' /{group.key} {a.size} Tf {rise:.6f} Ts '
                          f'[{start:.6f} <{(a.raw*group.copies).hex()}> {stop:.6f}] TJ '
                          f'0 Ts /{r.font} {r.size} Tf ').encode()
        else:
            eff_r = r.size * r.numeral_scale if r.numeral_scale else r.size
            out[r.pos] = f' [{-1000*value/eff_r:.6f}] TJ '.encode()
    return out
