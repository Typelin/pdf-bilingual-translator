"""Repair narrowly scoped CID layout hints without changing any PDF text."""
from __future__ import annotations

import re
from statistics import median

import pymupdf as fitz


_REFERENCE = re.compile(r'(?<=[A-Za-z]) +\((?:\d{1,4}[a-z]?|[A-Za-z])\) +(?=[A-Za-z])')
_CONDITION = re.compile(r'[a-zA-Z][<>=≤≥≠][+−-]?\d+(?:\.\d+)?[,.;]?')


def _rect(item):
    return fitz.Rect([c[1] for c in item[0]])


def _references(spans, prose):
    # A parenthetical citation can occupy its own MuPDF line on justified
    # text. Require both adjacent words inside the same original font span.
    for span in spans:
        chars = span['chars']
        text = ''.join(chr(c[0]) for c in chars)
        for match in _REFERENCE.finditer(text):
            i = text.index('(', match.start(), match.end())
            j = text.index(')', i, match.end())
            row = chars[match.start()-1:match.end()+1]
            em = span['size']
            if any(abs(c[2][1] - row[0][2][1]) > .1*em for c in row):
                continue
            if any(not -.1*em <= b[2][0] - a[3][2] <= 1.25*em for a,b in zip(row, row[1:])):
                continue
            if not any(all((c[2][0], c[2][1] - .4*em) in r for c in row) for r in prose):
                continue
            yield fitz.Rect(chars[i][3]) | fitz.Rect(chars[j][3]), em


def _symbol(code):
    # Legacy Symbol fonts use Adobe's private-use encoding of ASCII operators.
    return chr(code - 0xf000 if 0xf020 <= code <= 0xf03f else code)


def _tail(r, tag, glyphs):
    # A display ending in a separated condition may stop at the first comma.
    # Only extend a tagged display into a narrow, otherwise unclaimed gap.
    row = sorted((g for g in glyphs if r.x1 < g[1] < tag.x0 and r.y0 < g[2] < r.y1))
    if not 3 <= len(row) <= 12:
        return None
    row.sort(key=lambda g: g[1])
    em = median(g[4] for g in row)
    if not (r.width > 6*em and r.height < 3*em and tag.x0-r.x1 < 7*em):
        return None
    if any(abs(g[2]-row[0][2]) > .15*em or abs(g[4]-em) > .2*em for g in row):
        return None
    if row[0][1]-r.x1 > 2*em or row[-1][3]+.3*em >= tag.x0:
        return None
    if not _CONDITION.fullmatch(''.join(g[0] for g in row)):
        return None
    if not any(g[0] in ',;' and abs(g[2]-row[0][2]) < .15*em
               and abs(g[3]-r.x1) < .5*em for g in glyphs):
        return None
    return row[-1][3]+.3*em


def clean_boxes(page, boxes):
    """Keep true subfigures, display tags, unrelated fonts and prose untouched."""
    if page.rotation or not any(b[2] == 'isolate_formula' for b in boxes):
        return boxes
    spans = [s for s in page.get_texttrace() if s['font'].startswith('CIDFont+')
             and s['type'] == 0 and s['size'] > 0 and s.get('opacity', 1) > 0
             and tuple(s['dir']) == (1., 0.) and not s.get('wmode')]
    if not spans:
        return boxes
    items = [(b, _rect(b)) for b in boxes]
    prose = [r for b,r in items if b[2] == 'plain text']
    tags = [r for b,r in items if b[2] == 'formula_caption']
    citations = list(_references(spans, prose))
    glyphs = [(_symbol(code), x, y, bb[2], s['size']) for s in spans
              for code, _, (x,y), bb in s['chars'] if code > 32 and code != 0xf020]
    out = []
    for b,r in items:
        if b[2] == 'isolate_formula' and not r.is_empty:
            if any(r.contains(ref) and r.width-ref.width < .4*em and r.height < 1.5*em
                   for ref,em in citations):
                continue
            tag = min((t for t in tags if t.x0 > r.x1 and r.y0 < (t.y0+t.y1)/2 < r.y1),
                      key=lambda t: t.x0, default=None)
            if tag is not None:
                x = _tail(r, tag, glyphs)
                if x is not None:
                    extra = fitz.Rect(r.x1, r.y0, x, r.y1)
                    if not any(extra.intersects(rr) for other,rr in items if other is not b):
                        b = (tuple(b[0][:2])+((b[0][2][0], x), b[0][3]), b[1], b[2])
        out.append(b)
    return out
