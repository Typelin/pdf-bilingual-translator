"""Separate index captions before translation, using original linked page labels."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re

import pymupdf

from legal_layout import _glyphs, _inside, _runs, _text

log = logging.getLogger(__name__)


def _box(rect, name='plain text'):
    return tuple((64, float(c)) for c in rect), .99, name


def _job_links(page):
    """BabelDOC removes annotations in memory before the layout callback.

    Reopen only the same input file named by the current callback, inside the
    current job's staging directory. Never search libraries or adjacent jobs.
    """
    job = os.environ.get('PDF_TRANSLATOR_FAIL_FILE')
    if not job or not page.parent.name or page.rotation:
        return []
    path = Path(page.parent.name)
    if (not path.is_absolute() or path.suffix.lower() != '.pdf' or path.is_symlink()
            or path.parent != Path(job).parent / 'input' or path.parent.is_symlink()
            or path.resolve().parent != Path(job).parent.resolve() / 'input'):
        return []
    with pymupdf.open(path) as doc:
        if len(doc) != len(page.parent):
            return []
        original = doc[page.number]
        links = original.get_links()
        if len(links) < 12 or page.rect != original.rect or original.rotation:
            return []
        before, now = _glyphs(original), _glyphs(page)
        if (len(before) != len(now) or not now or any(
                a.ch != b.ch or abs(a.x-b.x) > .05 or abs(a.y-b.y) > .05 or
                abs(a.size-b.size) > .05 or abs(a.w-b.w) > .05 for a,b in zip(before,now))):
            return []
        return links


def _index_columns(page):
    """Require a ruled title, alphabetic groups and verified numeric links.

    An untitled continuation already handled by post-processing is not a new
    index. Do not infer missing numbers from their color or from the prose.
    """
    links = page.get_links()
    if not links and len(page.get_drawings()) >= 12:
        links = _job_links(page)
    if (len(links) < 12 or page.rotation or any(
            link['kind'] not in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED) or
            not isinstance(link.get('page'), int) or link['page'] < 0 for link in links)):
        return None
    w, h = page.rect.width, page.rect.height
    glyphs = [g for g in _glyphs(page) if 0 <= g.x < w and 0 < g.y < h]
    rows = [r for r in _runs(glyphs) if _text(r).strip()]
    rules = [d['rect'] for d in page.get_drawings() if d['type'] == 's'
             and d['rect'].width > .65*w and d['rect'].height < 1
             and 0 < d['rect'].y0 < h*.20]
    if len(rules) != 1:
        return None
    y0 = rules[0].y0
    titles = [r for r in rows if 0 < y0-r[0].y < 1.5*r[0].size]
    if len(titles) != 1 or 'bold' not in titles[0][0].font.lower():
        return None
    refs = {}
    for link in links:
        label = [g for g in glyphs if _inside(g, link['from'])]
        if not label or _text(label) != str(link['page']+1) or label[-1].i in refs:
            return None
        refs[label[-1].i] = label
    last = max(r[-1].y for r in refs.values())
    body = [r for r in rows if y0 < r[0].y <= last+.5]
    if (len(body) > 2.5*len(refs) or sum(r[-1].i in refs for r in body) != len(refs)
            or sum(bool(re.fullmatch('[A-Z]', _text(r))) for r in body) < 3):
        return None
    cols = []
    for row in body:
        if not cols or row[0].y < cols[-1][-1][0].y - 3:
            cols.append([])
        if cols[-1] and row[0].y-cols[-1][-1][0].y < .9*row[0].size:
            return None
        cols[-1].append(row)
    if not 2 <= len(cols) <= 5:
        return None
    prev_right = -1
    for col in cols:
        if (sum(r[-1].i in refs for r in col) < 4 or min(r[0].x for r in col) <= prev_right
                or col[-1][-1].i not in refs):
            return None
        prev_right = max(r[-1].x+r[-1].w for r in col)
    return cols, refs, y0, last


def _boxes(cols, refs):
    new = []
    for col in cols:
        pending = []
        for row in col:
            ref = refs.get(row[-1].i)
            words = row[:-len(ref)] if ref else row
            if not words or (ref and row[-len(ref):] != ref):
                return []
            if re.fullmatch('[A-Z]', _text(row)) and 'bold' in row[0].font.lower():
                if pending:
                    return []
                g = row[0]
                new.append(_box((g.x-.3, g.y-.9*g.size, g.x+g.w+.3, g.y+.1*g.size), 'isolate_formula'))
                continue
            pending.append(words)
            if len(pending) > 6:
                return []
            if not ref and not _text(row).rstrip().endswith((':', '：')):
                continue
            first, end = pending[0][0], pending[-1][0]
            x0 = min(r[0].x for r in pending)-.3
            x1 = max(r[-1].x+r[-1].w for r in pending)+.3
            # Multi-line bodies may extend over the last row's reference in
            # x. As for table values, use a narrow, separate isolate box for
            # that reference; its glyph center cannot belong to the next row.
            if ref:
                if words[-1].x + words[-1].w > ref[0].x - 1:
                    return []
                if len(pending) == 1:
                    x1 = ref[0].x-1
            new.append(_box((x0, first.y-.91*first.size, x1, end.y+.12*end.size)))
            if ref:
                a, b = ref[0], ref[-1]
                new.append(_box((a.x-.35, a.y-.85*a.size, b.x+b.w+.35, b.y+.08*b.size),
                                'isolate_formula'))
            pending = []
        if pending:
            return []
    return new


def protect(src, boxes):
    """Replace only the verified body; leave the title, footer and margins alone."""
    if not boxes:
        return boxes
    try:
        result = _index_columns(src)
        if not result:
            return boxes
        cols, refs, top, last = result
        new = _boxes(cols, refs)
        if not new:
            return boxes
        upper = min(item[0][1][1] for item in new)
        lower = max(item[0][3][1] for item in new)
        if upper <= top or lower < last:
            return boxes
        keep = []
        for box in boxes:
            x0, y0, x1, y1 = (v for _, v in box[0])
            if y1 <= upper or y0 >= lower:
                keep.append(box)
            elif y0 < top-1 or y1 > lower+10 or box[2] in ('figure', 'image'):
                # Never discard coverage of a neighboring title or footer.
                return boxes
        return keep + new
    except (OSError, TypeError, RuntimeError, ValueError, KeyError, IndexError, pymupdf.FileDataError):
        log.warning('Unrecognized linked list layout; keeping original boxes', exc_info=True)
        return boxes
