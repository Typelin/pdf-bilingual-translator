"""Replace native formula anchors transactionally before exposing any page."""
from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path

import pymupdf as fitz
import text_order as order
from formula_groups import PREFIX, _fonts, _splice, page_fonts, prepare, read_runs

logger = logging.getLogger(__name__)


def pack(doc, indices=None):
    plans = {}
    for p in (doc if indices is None else (doc[i] for i in indices)):
        try:
            if any(f[4].startswith((PREFIX, 'BtxOriginal')) for f in p.get_fonts()):
                continue
            groups = prepare(p)
            if groups:
                plans[p.number] = groups
        except (order.Unsupported, ValueError, IndexError, KeyError, TypeError) as exc:
            logger.debug('page %d: not packing math: %s', p.number+1, exc)
    return plans


def _graft(src, dst, groups, graft):
    doc = dst.parent
    holder, prefix = _fonts(dst, (group.key for group in groups))
    fonts = {name: f[0] for name, f in page_fonts(src).items()}
    for font in sorted({r.font for group in groups for r in group.runs}):
        if not re.fullmatch(r'[A-Za-z0-9_.+-]+', font):
            raise ValueError('unsafe font resource name')
        obj = fitz.mupdf.pdf_new_indirect(fitz._as_pdf_document(src.parent), fonts[font], 0)
        copied = fitz.mupdf.pdf_graft_mapped_object(graft, obj)
        doc.xref_set_key(holder, prefix+'BtxOriginal'+str(src.number)+'_'+font,
                         f'{fitz.mupdf.pdf_to_num(copied)} 0 R')


def _expand(group, marker, height, number):
    scale = marker.em/group.anchor.em
    if not .25 <= scale <= 2.0 or marker.raw != group.anchor.raw:
        raise ValueError('changed math anchor')
    out = []
    for r in group.runs:
        x = marker.x + scale*(r.x-group.anchor.x)
        y = marker.y + scale*(r.y-group.anchor.y)
        color = ' '.join(f'{v:.12f}'.rstrip('0').rstrip('.') for v in r.color)
        out.append(f'{color} rg /BtxOriginal{number}_{r.font} {r.em*scale:.6f} Tf')
        if not r.offsets or len(r.raw) % len(r.offsets):
            raise ValueError('unexpected math glyph encoding')
        step = len(r.raw) // len(r.offsets)
        for j, (dx, dy, _) in enumerate(r.offsets):
            code = r.raw[j*step:(j+1)*step].hex()
            sx = r.numeral_scale or 1
            out.append(f'{sx} 0 0 1 {x+dx*scale:.6f} {height-y-dy*scale:.6f} Tm <{code}> Tj')
    return b' ' + ' '.join(out).encode() + b' '


def _collapse(runs, ops, groups, height):
    """Consume each private reservation once. Never keep a partial or split run."""
    kept, edits = [], []
    i = 0
    while i < len(runs):
        first = runs[i]
        group = groups.get(first.font)
        kept.append(first)
        i += 1
        if not group:
            continue
        chain = runs[i-1:i-1+group.copies]
        if len(chain) != group.copies:
            raise ValueError('short math reservation')
        prev = first
        for r in chain:
            if (not r.safe or r.font != first.font or r.raw != group.anchor.raw
                    or abs(r.size-r.em) > .01 or abs(r.em-first.em) > .01
                    or abs(r.y-first.y) > .05 or (r is not first and not 0 < r.x-prev.x < 2*r.em)
                    or [op.name for op in ops[r.pos-3:r.pos+2]] != ['BT','Tf','TD','Tj','ET']):
                raise ValueError('unexpected math reservation')
            td = ops[r.pos-1].operands
            if abs(td[0][1]-r.x) > .01 or abs(td[1][1]+r.y-height) > .01:
                raise ValueError('transformed math reservation')
            if r is not first:
                edits.append((ops[r.pos-3].start, ops[r.pos+1].end, b' '))
            prev = r
        i += group.copies-1
    return kept, edits


def restore_page(src, dst, groups, graft):
    groups = tuple(groups)
    data = dst.read_contents()
    ops = order.parse_ops(data)
    runs = read_runs(dst, ops)
    form_count = 0
    if dst.get_xobjects():
        form_count = sum(ch[1] != -1 for s in dst.get_texttrace() for ch in s['chars']) - sum(len(r.text) for r in runs)
        if form_count < 0:
            raise ValueError('inconsistent Form glyph count')
    anchors = {g.key: g for g in groups}
    import formula_spacing
    obstacles = [box for kind, box in dst.get_bboxlog() if kind in ('stroke-path', 'fill-imgmask')]
    runs, removed = _collapse(runs, ops, anchors, dst.rect.height)
    runs, edits = formula_spacing.fit(runs, ops, anchors, dst.rect.width, obstacles)
    edits.extend(removed)
    count = len(anchors)
    for r in runs:
        if not r.font.startswith(PREFIX):
            continue
        group = anchors.pop(r.font, None)
        if (group is None or not r.safe or abs(r.size-r.em) > .01 or
                [op.name for op in ops[r.pos-3:r.pos+2]] != ['BT','Tf','TD','Tj','ET']):
            raise ValueError('unexpected math anchor format')
        edits.append((ops[r.pos-2].start, ops[r.pos].end,
                      _expand(group, r, dst.rect.height, src.number)))
        if group.rules:
            import formula_rules
            end = ops[r.pos+1].end
            edits.append((end, end, formula_rules.render(group, r, dst.rect.height)))
    if anchors:
        raise ValueError(f'{len(anchors)} missing math groups')
    _graft(src, dst, groups, graft)
    output = _splice(data, edits)
    doc = dst.parent
    ref = doc.get_new_xref()
    doc.update_object(ref, '<<>>')
    doc.update_stream(ref, output)
    dst.set_contents(ref)
    expected = sum(len(r.text) for r in runs) - count + sum(len(r.text) for g in groups for r in g.runs)
    actual = sum(ch[1] != -1 for s in dst.get_texttrace() for ch in s['chars'])
    if expected + form_count != actual:
        raise ValueError('math glyph count changed during restoration')


def restore_file(path, source, plans, pages):
    if not plans:
        return path
    tmp = None
    try:
        with fitz.open(source) as src, fitz.open(path) as dst:
            graft = fitz.mupdf.pdf_new_graft_map(fitz._as_pdf_document(dst))
            for i, groups in plans.items():
                if i+1 in pages:
                    restore_page(src[i], dst[i], groups, graft)
                else:
                    # Native exports may simply copy unselected input pages.
                    # Never publish that intermediate representation.
                    dst.delete_page(i)
                    dst.insert_pdf(src, from_page=i, to_page=i, start_at=i)
            fd, tmp = tempfile.mkstemp(prefix='math-', suffix='.pdf', dir=Path(path).parent)
            os.close(fd)
            dst.save(tmp, garbage=0, deflate=True)
        return Path(tmp)
    except BaseException:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        raise
