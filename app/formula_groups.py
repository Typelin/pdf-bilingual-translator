"""Atomic math runs for the native typesetter. Coordinates are in PDF points.

The engine copy uses a private run of real math glyphs to reserve its width.
The resource name carries identity through reflow; no positional matching of
repeated variables is needed. Expand the anchor into the original glyph codes
before publication. A missing or duplicated anchor is never silently accepted.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
import pymupdf as fitz
import text_order as order

PREFIX = 'BtxGroup'
_MATH = re.compile(r'math|^(?:cmmi|cmsy|cmex|txsy|txmi|txex|msam|msbm)', re.I)


@dataclass(frozen=True)
class Run:
    pos: int
    font: str
    size: float
    raw: bytes
    text: str
    name: str
    x: float
    y: float
    right: float
    em: float
    color: tuple
    safe: bool
    offsets: tuple = ()
    prefix_show: bytes = b''
    suffix_show: bytes = b''
    # Only for isolated numerals in horizontally adjusted TeX text lines.
    # Zero means no independently verified horizontal scale.
    numeral_scale: float = 0.

    @property
    def math(self):
        return bool(_MATH.search(self.name))


@dataclass(frozen=True)
class Group:
    runs: tuple[Run, ...]
    anchor: Run
    rules: tuple = ()
    copies: int = 1
    positioned: bool = False

    @property
    def key(self):
        return PREFIX + str(self.anchor.pos)

    @property
    def left(self):
        return min(r.x for r in self.runs)

    @property
    def width(self):
        return max(r.right for r in self.runs) - self.left


def _main_trace(page, ops):
    """Trace only top-level shows. Never edit a Form or its private resources."""
    if not page.get_xobjects():
        return page.get_texttrace()
    data = page.read_contents()
    edits = [(op.start, op.end, b' ') for op in ops if op.name == 'Do']
    if not edits:
        return page.get_texttrace()
    with fitz.open() as scratch:
        scratch.insert_pdf(page.parent, from_page=page.number, to_page=page.number,
                           links=False, annots=False, widgets=False)
        copy = scratch[0]
        ref = scratch.get_new_xref()
        scratch.update_object(ref, '<<>>')
        scratch.update_stream(ref, _splice(data, edits))
        copy.set_contents(ref)
        return copy.get_texttrace()


def page_fonts(page):
    return {v[4]: v for v in page.get_fonts(full=True) if v[6] in (0, page.xref)}


def read_runs(page, ops):
    widths = order._code_width(page)
    trace = [(s, ch) for s in _main_trace(page, ops) for ch in s['chars'] if ch[1] != -1]
    i = 0
    font = size = None
    matrix = (1., 0., 0., 1.)
    default = True
    stack = []
    runs = []
    for pos, op in enumerate(ops):
        if op.name == 'q':
            stack.append((font, size, default))
        elif op.name == 'Q':
            font, size, default = stack.pop()
        elif op.name == 'BT':
            matrix = (1., 0., 0., 1.)
        elif op.name == 'Tm':
            matrix = tuple(n for _, n in op.operands[:4])
        elif op.name in ('Ts', 'Tr', 'Tc', 'Tw', 'Tz'):
            if op.operands[-1][1] != (100 if op.name == 'Tz' else 0):
                default = False
        elif op.name == 'Tf':
            font, size = (v for _, v in op.operands)
        elif op.name in order._SHOW:
            raw = b''.join(v for _, v in order._strings(op))
            width = widths.get(font)
            if not width or len(raw) % width:
                raise order.Unsupported('unknown character width')
            n = len(raw) // width
            if not n:
                continue
            glyphs = trace[i:i+n]
            i += n
            if len(glyphs) != n:
                raise order.Unsupported('short trace')
            s, first = glyphs[0]
            x, y = first[2]
            plain = (default and op.name in ('Tj', 'TJ') and s['type'] == 0 and s['opacity'] == 1
                    and tuple(s['dir']) == (1., 0.) and s['wmode'] == 0 and s['size'] > 0
                    and matrix[1:3] == (0., 0.) and matrix[0] > 0 and matrix[3] > 0
                    and s['colorspace'] == 3 and all(abs(g[2][1]-y)<.05 for _, g in glyphs))
            safe = plain and matrix[0] == matrix[3]
            scale = (matrix[0] if plain and matrix[3] == 1 and .95 <= matrix[0] <= 1.05
                     and abs(s['size']-size*matrix[0]) < .01
                     and n >= 1 and all(chr(g[0]).isdigit() for _, g in glyphs) else 0.)
            runs.append(Run(pos, font, size, raw, ''.join(chr(g[0]) for _, g in glyphs),
                            s['font'], x, y, max(g[3][2] for _, g in glyphs), s['size'],
                            tuple(s['color']), safe, tuple((g[2][0]-x, g[2][1]-y, g[1]) for _, g in glyphs),
                            numeral_scale=scale))
    if i != len(trace):
        raise order.Unsupported('extra trace glyphs')
    return runs


def _trailing_accent(r, op):
    """Isolate a final single-byte accent, leaving preceding prose in its original TJ."""
    if (op.name != 'TJ' or not r.safe or len(r.raw) != len(r.text) or len(r.text)<2
            or len(r.offsets)!=len(r.text) or r.text[-1] not in 'ˆ¯ˇ˘˜⃗'):
        return r
    items = list(op.operands[0][1])
    while items and items[-1][0]=='num':
        items.pop()
    if not items or items.pop()!=('str',r.raw[-1:]) or not items:
        return r
    if any(k not in ('num','str') for k,v in items):
        return r
    raw = b''.join(v for k,v in items if k=='str')
    dx,dy,gid = r.offsets[-1]
    if raw!=r.raw[:-1] or abs(dy)>.01 or not max(v[0] for v in r.offsets[:-1]) < dx < r.right-r.x:
        return r
    parts = [f'<{v.hex()}>' if k=='str' else f'{v:.10f}' for k,v in items]
    return replace(r,x=r.x+dx,y=r.y+dy,text=r.text[-1],raw=r.raw[-1:],offsets=((0.,0.,gid),),
                   prefix_show=('['+' '.join(parts)+'] TJ ').encode())


def clusters(runs):
    """Use source order and attachment geometry, never translated neighbours."""
    i = 0
    while i + 1 < len(runs):
        a, b = runs[i:i+2]
        em = b.em
        if not b.math or not em or len(b.text) != 1:
            i += 1
            continue
        if (a.text in ('ˆ', '¯', 'ˇ', '˘', '˜', '⃗') and b.text.isalpha()
                and -.08*em <= b.y-a.y <= .6*em and abs(a.x-b.x) <= .52*em
                and a.x < b.right and b.x < a.right):
            j = i+2
            while j < min(i+5, len(runs)):
                r = runs[j]
                if not (.42*em < r.em < .84*em and .06*em < abs(r.y-b.y) < .65*em
                        and b.right-.24*em <= r.x < max(v.right for v in runs[i:j])+.20*em
                        and len(r.text) <= 4 and (r.text.isalnum() or
                            (r.math and re.fullmatch(r'[^\W_]+,[^\W_]+',r.text)))):
                    break
                j += 1
        elif (b.text in ('∑', '∏', '⋃', '⋂', '�') and a.em < .83*em
              and (b.text != '�' or re.search(r'extension|cmex|txex', b.name, re.I))
              and 0 < b.y-a.y < .8*em and abs(a.x-b.x) < .7*em):
            j = i+2
            while j < min(i+7, len(runs)):
                r = runs[j]
                if not (.4*em < r.em < .85*em and .6*em < r.y-b.y < 2.1*em
                        and b.x-.65*em <= r.x <= b.right+.35*em
                        and len(r.text) <= 5):
                    break
                j += 1
            if j == i+2 or not any('=' in v.text for v in runs[i+2:j]):
                i += 1
                continue
        else:
            i += 1
            continue
        members = tuple(runs[i:j])
        if all(r.safe and r.x < r.right for r in members):
            yield Group(members, b)
        i = j


def _stacked_scripts(runs, ops):
    """A bare base with both scripts in prose must retain their shared origin."""
    for i in range(1,len(runs)-3):
        left,a,b,c,right = runs[i-1:i+4]
        em = a.em
        if not (a.math and a.safe and len(a.text)==len(a.raw)==1 and a.text.isalpha()
                and em>0 and .25*em < a.right-a.x < 1.2*em):
            continue
        if not all(s.math and s.safe and s.color==a.color and .48*em<s.em<.82*em
                   and .09*em<abs(s.y-a.y)<.60*em and abs(s.x-a.right)<.23*em
                   and 1<=len(s.text)<=5 and s.text.isalnum() for s in (b,c)):
            continue
        if not (min(b.y,c.y)<a.y<max(b.y,c.y) and abs(b.x-c.x)<.21*em):
            continue
        if not all(not v.math and abs(v.y-a.y)<.1*em and abs(v.em-em)<.1*em
                   and sum(ch.isalpha() for ch in v.text)>=2 for v in (left,right)):
            continue
        edge=max(b.right,c.right)
        if not (-.05*em<a.x-left.right<1.1*em and -.05*em<right.x-edge<1.1*em
                and all(op.name in ('Td','TD','Tm','Tf','Tj','TJ') for op in ops[a.pos+1:c.pos])):
            continue
        n=max(1,round((edge-a.x)/(a.right-a.x)))
        if n<=12:
            yield Group((a,b,c),a,copies=n)


def _independent(ops, r):
    # Erasing a show may change the text matrix, never the line matrix.
    for op in ops[r.pos+1:]:
        if op.name in ('Td', 'TD', 'Tm', 'ET', 'T*'):
            return True
        if op.name in order._SHOW:
            return False
    return False


def _fonts(page, remove=()):
    """Detach both dictionary levels, not the underlying embedded font objects."""
    m = fitz.mupdf
    root = m.pdf_new_indirect(fitz._as_pdf_document(page.parent), page.xref, 0)
    resources = m.pdf_resolve_indirect(m.pdf_dict_gets(root, 'Resources'))
    if not m.pdf_is_dict(resources):
        raise order.Unsupported('missing page resources')
    fonts = m.pdf_resolve_indirect(m.pdf_dict_gets(resources, 'Font'))
    if not m.pdf_is_dict(fonts):
        raise order.Unsupported('missing font resources')
    resources, fonts = m.pdf_copy_dict(resources), m.pdf_copy_dict(fonts)
    for name in remove:
        if not re.fullmatch(PREFIX + r'[0-9]+', name):
            raise ValueError('unexpected math resource name')
        m.pdf_dict_dels(fonts, name)
    m.pdf_dict_puts(resources, 'Font', fonts)
    m.pdf_dict_puts(root, 'Resources', resources)
    return page.xref, 'Resources/Font/'


def _splice(data, edits):
    out, start = [], 0
    for a, b, buf in sorted(edits):
        if a < start:
            raise ValueError('overlapping math operators')
        out.extend((data[start:a], buf))
        start = b
    return b''.join(out + [data[start:]])


def _wide_accents(page, fonts, runs, ops):
    """Preserve TeX wide accents only when the font names the actual glyph."""
    for a,b in zip(runs,runs[1:]):
        if (a.text not in ('�','ˆ','˜') or len(a.raw)!=1 or not a.safe or not b.safe
                or not b.math or not 2 <= len(b.raw)==len(b.text) <= 6 or not b.text.isalpha()
                or a.color!=b.color or abs(a.em-b.em)>.02 or not .05*b.em < b.y-a.y < .55*b.em
                or not b.x-.2*b.em <= a.x <= b.x+.32*b.em or abs(a.right-b.right)>.4*b.em
                or any(o.name not in ('Tf','Td','TD','Tm') for o in ops[a.pos+1:b.pos])):
            continue
        kind,diff = page.parent.xref_get_key(fonts[a.font][0], 'Encoding/Differences')
        if kind!='array':
            continue
        code = -1
        for token in re.findall(r'\d+|/[^\s/\[\]]+',diff):
            if token.isdecimal():
                code = int(token)
                continue
            if code==a.raw[0] and re.fullmatch(r'/(?:hatwide|tildewide|widehat|widetilde)\d*',token,re.I):
                anchor = replace(b,pos=a.pos,raw=b.raw[:1],text=b.text[:1],offsets=b.offsets[:1])
                yield Group((a,b),anchor,positioned=True)
                break
            code += 1


def _early_marks(runs, ops, fonts):
    """Keep a zero-advance math accent drawn before a line of prose with its base."""
    for i, mark in enumerate(runs[:-1]):
        if (mark.text not in ('\u0302', '\u0303', '\u0304') or not mark.safe or not mark.math
                or mark.right != mark.x or ops[mark.pos].name != 'Tj' or len(mark.raw) != 2 or not _independent(ops, mark)
                or fonts[mark.font][2] != 'Type0' or fonts[mark.font][5] != 'Identity-H'):
            continue
        first = runs[i+1]
        em = mark.em
        if (not first.text.isalpha() or first.math or first.x >= mark.x - 3 * em
                or not 0 < first.y - mark.y < .55 * em):
            continue
        bases = [r for r in runs[i+2:] if r.font == mark.font and r.safe and len(r.raw) == 2
                 and r.text.isalpha() and abs(r.em - em) < .01 and abs(r.y - first.y) < .1
                 and r.color == mark.color and r.x < mark.x and -.1*em < mark.x - r.right < .35*em]
        if len(bases) == 1 and bases[0].right > bases[0].x:
            yield Group((bases[0], mark), bases[0])


def prepare(page):
    doc = page.parent
    if page.rotation or len(page.get_contents()) != 1:
        return []
    forms = bool(page.get_xobjects())
    fonts = page_fonts(page)
    import formula_cid
    if formula_cid.matches(fonts):
        return [] if forms else formula_cid.prepare(page)
    if not any(_MATH.search(v[3].split('+')[-1]) for v in fonts.values()):
        return []
    data = page.read_contents()
    ops = order.parse_ops(data)
    import formula_rules
    if forms and not any(formula_rules._strokes(page, ops, data)) and '∑' not in page.get_text():
        return []
    runs = read_runs(page, ops)
    holder = None
    edits, kept = [], []
    occupied = set()
    if not forms:
        import formula_cid_fraction
        for group, child, edit in formula_cid_fraction.candidates(page, fonts, ops, runs):
            if holder is None:
                holder, prefix = _fonts(page)
            clone = formula_cid._clone(doc, fonts[group.anchor.font][0], child, group)
            doc.xref_set_key(holder, prefix + group.key, f'{clone} 0 R')
            edits.append(edit)
            occupied.update(r.pos for r in group.runs)
            kept.append(group)
    early = [] if forms else list(_early_marks(runs, ops, fonts))
    candidates = early + list(formula_rules.groups(page, ops, runs, data))
    if not forms:
        import identifier_masks
        candidates.extend(identifier_masks.groups(page,ops,runs,data))
        candidates.extend(_wide_accents(page,fonts,runs,ops))
        candidates.extend(clusters([_trailing_accent(r,ops[r.pos]) for r in runs]))
    import formula_inline, formula_fragments
    candidates.extend(formula_fragments.coefficients(page, ops, runs, data))
    candidates.extend(formula_fragments.fractions(page, ops, runs, data))
    candidates.extend(formula_fragments.scripted_calls(page, ops, runs))
    # Unlike the other no-stroke recognizers, wrapped_sums requires two
    # bounded text-only regions and checks for intervening drawing operators.
    wrapped = list(formula_fragments.wrapped_sums(page, ops, runs))
    candidates.extend(wrapped)
    candidates.extend(formula_fragments.wrapped_relations(page, ops, runs))
    candidates.extend(formula_fragments.scientific_numbers(page, ops, runs))
    candidates.extend(formula_fragments.groups(page, ops, runs))
    candidates.extend(formula_inline.groups(page, ops, runs))
    candidates.extend(_stacked_scripts(runs,ops))
    for group in candidates:
        if forms and not group.rules and group not in wrapped:
            continue
        if occupied.intersection(r.pos for r in group.runs):
            continue
        if group.runs[0].prefix_show and not _independent(ops,group.runs[0]):
            continue
        anchor = group.anchor
        ref = fonts[anchor.font]
        if group in early:
            # Keep the CID's actual advance. Only the base changes font alias,
            # so the original two glyph codes can be restored as one unit.
            if group.key in fonts or not re.fullmatch(r'[A-Za-z0-9_.+-]+', anchor.font):
                continue
            if holder is None:
                holder, prefix = _fonts(page)
            clone = doc.get_new_xref()
            doc.update_object(clone, doc.xref_object(ref[0]))
            doc.xref_set_key(holder, prefix + group.key, f'{clone} 0 R')
            op = ops[anchor.pos]
            mark = ops[group.runs[1].pos]
            edits.append((op.start, op.end, f' /{group.key} {anchor.size} Tf '.encode()
                          + data[op.start:op.end] + f' /{anchor.font} {anchor.size} Tf '.encode()))
            edits.append((mark.start, mark.end, b'[] TJ'))
            occupied.update(r.pos for r in group.runs)
            kept.append(group)
            continue
        if (group.key in fonts or ref[2] not in ('Type1', 'TrueType') or len(anchor.raw) != 1
                or (abs(anchor.em - anchor.size) > .01 and not anchor.numeral_scale) or group.width <= 0
                or not group.positioned and not all(_independent(ops, r) or (j+1 < len(group.runs) and
                           not any(o.name in order._SHOW for o in ops[r.pos+1:group.runs[j+1].pos]))
                           for j,r in enumerate(group.runs))):
            continue
        kind, value = doc.xref_get_key(ref[0], 'FirstChar')
        widths = doc.xref_get_key(ref[0], 'Widths')
        if widths[0] == 'xref':
            widths = ('array', doc.xref_object(int(widths[1].split()[0])).strip())
        if kind != 'int' or widths[0] != 'array' or not widths[1].startswith('['):
            continue
        advances = widths[1][1:-1].split()
        k = anchor.raw[0] - int(value)
        if not 0 <= k < len(advances):
            continue
        advances[k] = str(round(group.width * 1000 / (anchor.em * group.copies)))
        positioned = {}
        if group.positioned:
            positioned = formula_fragments.emit(page, fonts, ops, group, int(advances[k]))
            if not positioned:
                continue
        if holder is None:
            holder, prefix = _fonts(page)
        clone = doc.get_new_xref()
        doc.update_object(clone, doc.xref_object(ref[0]))
        doc.xref_set_key(clone, 'Widths', '[' + ' '.join(advances) + ']')
        doc.xref_set_key(holder, prefix + group.key, f'{clone} 0 R')
        for r in group.runs:
            op = ops[r.pos]
            buf = r.prefix_show or b'[] TJ'
            if positioned:
                buf = positioned[r.pos]
            elif r == anchor:
                # A TJ may begin with a kerning displacement after prose. Keep
                # the exact show, not just the raw code or the base moves.
                if r.prefix_show:
                    buf = (r.prefix_show + f' /{group.key} {r.size} Tf <{r.raw.hex()}> Tj '.encode()
                           + (f' <{(r.raw*(group.copies-1)).hex()}> Tj '.encode() if group.copies > 1 else b'')
                           + f' /{r.font} {r.size} Tf '.encode())
                else:
                    buf = (f' /{group.key} {r.size} Tf '.encode() + data[op.start:op.end]
                           + (f' <{(r.raw*(group.copies-1)).hex()}> Tj '.encode() if group.copies > 1 else b'')
                           + f' /{r.font} {r.size} Tf '.encode())
            edits.append((op.start, op.end, buf))
        for rule in group.rules:
            edits.append((rule.start, rule.end, b' '))
        occupied.update(r.pos for r in group.runs)
        kept.append(group)
    if edits:
        ref = doc.get_new_xref()
        doc.update_object(ref, '<<>>')
        doc.update_stream(ref, _splice(data, edits))
        page.set_contents(ref)
    return kept
