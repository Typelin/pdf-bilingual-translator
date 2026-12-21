"""Transport isolated Word CID equation atoms through native typesetting.

Only horizontal Identity-H, embedded TrueType with identity CIDs and independent
absolute shows qualify.  Never infer a code from Unicode: the original glyph,
including the marker glyph, is carried as a two-byte PDF string.
"""
from __future__ import annotations

from dataclasses import replace
import re

import pymupdf as fitz

import fixes
import formula_groups as fg
import text_order as order


def matches(fonts):
    """Do not take over named Type0 math, CJK or mixed-font PDF pages."""
    return bool(fonts) and all(
        f[2] == 'Type0' and f[5] == 'Identity-H' and f[3].startswith('CIDFont+')
        and re.fullmatch(r'[A-Za-z0-9_.+-]+', f[4]) for f in fonts.values())


def _descendant(doc, xref):
    m = fitz.mupdf
    root = m.pdf_new_indirect(fitz._as_pdf_document(doc), xref, 0)
    children = m.pdf_dict_gets(root, 'DescendantFonts')
    if m.pdf_array_len(children) != 1:
        return None
    child = m.pdf_array_get(children, 0)
    if (m.pdf_dict_get_name(child, m.pdf_new_name('Subtype')) != 'CIDFontType2'
            or m.pdf_dict_get_name(child, m.pdf_new_name('CIDToGIDMap')) != 'Identity'
            or not m.pdf_is_stream(m.pdf_dict_gets(m.pdf_dict_gets(child, 'FontDescriptor'), 'FontFile2'))
            or not m.pdf_is_stream(m.pdf_dict_gets(root, 'ToUnicode'))):
        return None
    return child


def _clone(doc, xref, child, group):
    # DescendantFonts may contain an inline dictionary or a reference. Copy
    # both levels; widths are private to this one-code font. Never edit /W in
    # place: it can be shared even between unrelated pages and descendants.
    m = fitz.mupdf
    duplicate = m.pdf_add_object(fitz._as_pdf_document(doc), m.pdf_copy_dict(child))
    desc = m.pdf_to_num(duplicate)
    cid = int.from_bytes(group.anchor.raw, 'big')
    width = round(1000 * group.width / group.anchor.em)
    doc.xref_set_key(desc, 'W', f'[{cid} [{width}]]')
    clone = doc.get_new_xref()
    doc.update_object(clone, doc.xref_object(xref))
    doc.xref_set_key(clone, 'DescendantFonts', f'[{desc} 0 R]')
    return clone


def _transforms(page, ops):
    """Effective text matrices, with the two Y inversions composed, not dropped."""
    ctm = (1., 0., 0., 1., 0., 0.)
    stack = []
    for i, op in enumerate(ops):
        if op.name == 'q':
            stack.append(ctm)
        elif op.name == 'Q':
            ctm = stack.pop()
        elif op.name == 'cm':
            ctm = order._matmul(tuple(v for _, v in op.operands), ctm)
        elif op.name in ('Ts', 'Tz', 'Tc', 'Tw', 'gs', '"', "'", 'BDC', 'BMC'):
            raise order.Unsupported('non-default CID text state')
        elif op.name in ('Tj', 'TJ'):
            if ([o.name for o in ops[i-4:i]] != ['BT', 'Tr', 'Tf', 'Tm']
                    or ops[i-3].operands != [('num', 0.)] or ops[i+1].name != 'ET'):
                continue
            tm = tuple(v for _, v in ops[i-1].operands)
            if len(tm) != 6:
                continue
            matrix = order._matmul(order._matmul(tm, ctm), tuple(page.transformation_matrix))
            a, b, c, d, x, y = matrix
            # Word rounds cm coefficients to six decimals; allow only that
            # rounding noise, not a real slant, reflection or stretch.
            if a > 0 and b == c == 0 and abs(d+a) <= .0001*a:
                yield i, (a, x, y)


def _eligible(page, ops, runs, fonts):
    transforms = dict(_transforms(page, ops))
    trace = [(s, ch) for s in page.get_texttrace() for ch in s['chars'] if ch[1] != -1]
    italic = set()
    safe = set()
    k = 0
    for r in runs:
        chars = trace[k:k+len(r.text)]
        k += len(r.text)
        if r.pos not in transforms or r.size <= 0 or r.em <= 0 or r.right <= r.x:
            continue
        a, x, y = transforms[r.pos]
        chunks = order._strings(ops[r.pos])
        if (not chunks or any(len(code) % 2 for _, code in chunks)
                or not chunks[0][1] or abs(a*r.size-r.em) > .002
                or abs(x-r.em*chunks[0][0]/1000-r.x) > .015 or abs(y-r.y) > .015):
            continue
        if not all(s['type'] == 0 and s['opacity'] == 1 and s['wmode'] == 0
                   and tuple(s['dir']) == (1., 0.) and s['colorspace'] == 3
                   and s['font'] == fonts[r.font][3] and abs(s['size']-r.em) < .002
                   and abs(ch[2][1]-r.y) < .015 and ch[1] > 0
                   and ch[1] == int.from_bytes(r.raw[j*2:j*2+2], 'big')
                   for j, (s, ch) in enumerate(chars)):
            continue
        safe.add(r.pos)
        if all(s['flags'] & 2 for s, _ in chars):
            italic.add(r.pos)
    return [replace(r, safe=r.pos in safe) for r in runs], italic


def _attached(base, part, italic):
    if not (base.safe and part.safe and base.pos in italic
            and len(base.text) == 1 and base.text.isalpha() and len(part.text) == 1):
        return False
    size = part.em / base.em
    dy = (part.y-base.y) / base.em
    if part.text in ('ˆ', '¯', 'ˇ', '˘', '˜', '⃗'):
        return (.88 <= size <= 1.12 and -.55 <= dy <= .01 and
                abs(part.x-base.x) <= .5*base.em and part.x < base.right and base.x < part.right)
    return (.40 <= size <= .801 and .075 <= abs(dy) <= .50
            and -.19 <= (part.x-base.right)/base.em <= .18
            and (part.text.isdigit() or part.text in '*+−-' or
                 part.pos in italic and part.text.isalpha()))


def _scripts(base, parts, italic):
    """One script or a comma-separated pair, possibly with nested indices."""
    if not _attached(base, parts[0], italic):
        return False
    if len(parts) == 1:
        return True
    first, comma, last = (parts[0], parts[2], parts[3]) if len(parts) == 5 else parts
    if not (comma.text == ',' and first.pos in italic and last.pos in italic
            and first.text.isalpha() and last.text.isalpha()
            and all(abs(r.y-first.y) < .04*base.em and abs(r.em-first.em) < .04*base.em
                    for r in (comma, last))
            and all(b.x-a.right < .22*base.em for a, b in zip(parts, parts[1:]))):
        return False
    return len(parts) == 3 or (_attached(first, parts[1], italic) and
                               _attached(last, parts[4], italic))


def groups(runs, italic):
    """Paint order may be script-first; select the base by geometry only."""
    i = 0
    while i + 1 < len(runs):
        for count in (6, 4, 2):
            batch = runs[i:i+count]
            if len(batch) != count or any(len(r.text) != 1 or not r.safe for r in batch):
                continue
            ordered = sorted(batch, key=lambda r: r.x)
            if count == 2 and _attached(ordered[1], ordered[0], italic):
                ordered.reverse()
            if _scripts(ordered[0], ordered[1:], italic):
                if i+count < len(runs) and _attached(ordered[-1], runs[i+count], italic):
                    continue  # do not break apart a second-level index
                yield fg.Group(tuple(ordered), ordered[0])
                i += count
                break
        else:
            i += 1


def _before_suffix(data, ops, runs, italic):
    """A parenthesized suffix may be painted before both base and script.

    Only swap self-contained, contiguous graphics state blocks. Move the whole
    q...Q to keep its original clip and scaling. Never pack the suffix itself.
    """
    edits = []
    for suffix, part, base in zip(runs, runs[1:], runs[2:]):
        if not (suffix.safe and re.fullmatch(r'\([^()\s]+\)', suffix.text)
                and _attached(base, part, italic) and suffix.x > base.right
                and -.04 < (suffix.x-part.right)/base.em < .30
                and abs(suffix.y-base.y) < .04*base.em):
            continue
        j = suffix.pos-6
        if ops[j].name == 'n':
            j -= 7
        if ops[j].name == 'cm':
            j -= 1
        pattern = r'(?:q (?:cm )?(?:m l l l h W\* n )?rg BT Tr Tf Tm T[Jj] ET Q ){3}'
        if re.fullmatch(pattern, ''.join(o.name+' ' for o in ops[j:base.pos+3])):
            start, split, end = ops[j].start, ops[suffix.pos+2].end, ops[base.pos+2].end
            edits.append((start, end, b' '+data[split:end]+b' '+data[start:split]+b' '))
    return fg._splice(data, edits) if edits else data


def prepare(page):
    doc = page.parent
    fonts = {f[4]: f for f in page.get_fonts()}
    if (not matches(fonts) or page.rotation or len(page.get_contents()) != 1
            or page.get_xobjects() or any(k.startswith(fg.PREFIX) for k in fonts)):
        return []
    data = page.read_contents()
    ops = order.parse_ops(data)
    runs, italic = _eligible(page, ops, fg.read_runs(page, ops), fonts)
    ordered = _before_suffix(data, ops, runs, italic)
    if ordered != data:
        old = doc.xref_get_key(page.xref, 'Contents')[1]
        before = order._render(page)
        ref = doc.get_new_xref()
        doc.update_object(ref, '<<>>')
        doc.update_stream(ref, ordered)
        page.set_contents(ref)
        if order._render(page) != before:
            doc.xref_set_key(page.xref, 'Contents', old)
    # Split discontiguous shows using the same render-guarded text-order pass
    # as ordinary engine input. The alias fonts it may create are not originals.
    if fixes.on('textorder'):
        order.reorder_page(doc, doc[page.number])
    if ordered != data or fixes.on('textorder'):
        page = doc[page.number]
        fonts = {f[4]: f for f in page.get_fonts()}
        data = page.read_contents()
        ops = order.parse_ops(data)
        runs, italic = _eligible(page, ops, fg.read_runs(page, ops), fonts)
    holder, prefix = fg._fonts(page)
    children = {name: _descendant(doc, f[0]) for name, f in fonts.items()}
    kept, edits = [], []
    for g in groups(runs, italic):
        if any(children[r.font] is None or r.font.startswith(order._INLINE) for r in g.runs):
            continue
        a = g.anchor
        clone = _clone(doc, fonts[a.font][0], children[a.font], g)
        doc.xref_set_key(holder, prefix + g.key, f'{clone} 0 R')
        for r in g.runs:
            op = ops[r.pos]
            show = b'[] TJ'
            if r == a:
                show = (f' /{g.key} {r.size} Tf '.encode() + data[op.start:op.end]
                        + f' /{r.font} {r.size} Tf '.encode())
            edits.append((op.start, op.end, show))
        kept.append(g)
    if edits:
        ref = doc.get_new_xref()
        doc.update_object(ref, '<<>>')
        doc.update_stream(ref, fg._splice(data, edits))
        page.set_contents(ref)
    return kept
