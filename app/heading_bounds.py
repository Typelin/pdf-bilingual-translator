"""Recover clipped or undetected section headings before the engine assigns glyphs."""
import re

import pymupdf as fitz


_EXCLUDED = fitz.TEXT_FONT_SUPERSCRIPT | fitz.TEXT_FONT_MONOSPACED
# No years, bracketed references, equation labels, isolated initials or list bullets.
_NUMBER = re.compile(r'(?:[1-9][0-9]{0,2}(?:\.[0-9]{1,3}){0,4}|[A-Z](?:\.[0-9]{1,3}){1,4})\.?$')
_LEADER = re.compile(r'(?:\.\s*){4,}|…{2,}')


def _prefix(row):
    """Return (marker, first title glyph) for a tightly set horizontal row."""
    marker = []
    for i, (ch, span) in enumerate(row):
        if ch['c'].isspace():
            continue
        em = span['size']
        gap = ch['bbox'][0] - marker[-1][0]['bbox'][2] if marker else 0.
        if marker and gap >= .12 * em:
            if not _NUMBER.fullmatch(''.join(c['c'] for c, _ in marker)):
                return
            # A title may begin with a dimension or alphanumeric name, not a second numeric cell.
            if not ch['c'].isalpha() and not (ch['c'].isdigit() and i+1 < len(row)
                                              and row[i+1][0]['c'].isalpha()):
                return
            if gap > 1.25 * em:
                return
            # A superscript, code gutter or number in another font is not a section.
            if span['flags'] & _EXCLUDED or not span.get('alpha', 255):
                return
            for c, s in marker:
                if (s['font'] != span['font'] or s['color'] != span['color'] or
                        s['flags'] & _EXCLUDED or not s.get('alpha', 255) or
                        abs(s['size'] - em) > .05 * em or
                        abs(c['origin'][1] - ch['origin'][1]) > .08 * em):
                    return
            return marker, ch, em
        if len(marker) >= 20 or ch['c'] not in '0123456789.ABCDEFGHIJKLMNOPQRSTUVWXYZ':
            return
        if gap < -.15 * em:
            return
        marker.append((ch, span))


def _candidates(blocks):
    for block in blocks:
        lines = block.get('lines', ())
        for i, line in enumerate(lines):
            # MuPDF may split a one-em gap into two lines of the same block.
            pair = lines[i:i+2]
            if line['dir'][0] < .999 or abs(line['dir'][1]) > .01:
                continue
            if len(pair) == 2 and pair[1]['dir'] != line['dir']:
                pair = pair[:1]
            row = [(c, s) for ln in pair for s in ln['spans'] for c in s['chars']]
            match = _prefix(row)
            if match:
                marker, first, em = match
                baseline = first['origin'][1]
                title = [c for c, _ in row if c['bbox'][0] >= first['bbox'][0]
                         and abs(c['origin'][1] - baseline) <= .08 * em]
                letters = [c for c in title if c['c'].isalpha()]
                if len(letters) >= 3 and not _LEADER.search(''.join(c['c'] for c in title)):
                    yield marker, first, letters[2], em


def clean_boxes(page, boxes):
    """Only extend the left edge of a title; preserve other boxes, tags and scores."""
    if not any(b[2] == 'title' for b in boxes) or page.rotation:
        return boxes
    blocks = page.get_text('rawdict', flags=fitz.TEXTFLAGS_TEXT)['blocks']
    rects = [fitz.Rect([v for _, v in coords]) for coords, _, _ in boxes]
    out = list(boxes)
    for marker, first, third, em in _candidates(blocks):
        x = marker[0][0]['bbox'][0]
        y = first['origin'][1]
        end = marker[-1][0]['bbox'][2]
        for i, (coords, score, label) in enumerate(boxes):
            r = rects[i]
            # Ignore sub-glyph rounding and numbers in a neighbouring column.
            if (label != 'title' or not .12 * em < r.x0 - x <= 5 * em or
                    not r.x0 <= first['bbox'][0] < third['bbox'][2] <= r.x1 or
                    not r.y0 + .65 * em <= y <= min(r.y1, r.y0 + 1.55 * em)):
                continue
            # A wholly separate number needs the stronger dotted-section signal.
            if r.x0 >= end and '.' not in ''.join(c['c'] for c, _ in marker).rstrip('.'):
                continue
            left = max(0., x - .05 * em)
            strip = fitz.Rect(left, r.y0, max(r.x0, end), r.y1)
            if any(j != i and strip.intersects(other) for j, other in enumerate(rects)):
                continue
            # Do not capture a second row of a multi-line title, a table cell or
            # unrelated ink in the newly claimed strip, even without its own box.
            own = {id(c) for c, _ in marker}
            if any(id(c) not in own and not c['c'].isspace() and fitz.Rect(c['bbox']).intersects(strip)
                   for b in blocks for ln in b.get('lines', ()) for s in ln['spans'] for c in s['chars']):
                continue
            if any(end <= d['rect'].x0 <= first['bbox'][0] and d['rect'].y0 < y
                   and d['rect'].y1 > y - .6 * em and d['rect'].height >= .75 * em
                   for d in page.get_drawings()):
                continue
            out[i] = (((coords[0][0], left), *coords[1:]), score, label)
            rects[i] = fitz.Rect(left, r.y0, r.x1, r.y1)
    return out


def add_missing(page, boxes):
    """Give a subsection heading that the detector left out its own title box.

    Without one the engine joins the line to the paragraph right below it. Only
    a dotted number set in another font than that paragraph, alone on its line
    and flush with the paragraph's left edge, counts as a heading.
    """
    if page.rotation:
        return boxes
    blocks = page.get_text('rawdict', flags=fitz.TEXTFLAGS_TEXT)['blocks']
    rows = [(ln, [(c, s) for s in ln['spans'] for c in s['chars'] if not c['c'].isspace()])
            for b in blocks for ln in b.get('lines', ())]
    out = list(boxes)
    for marker, first, _, em in _candidates(blocks):
        number = ''.join(c['c'] for c, _ in marker).rstrip('.')
        if '.' not in number:
            continue
        y = first['origin'][1]
        x = marker[0][0]['bbox'][0]
        rects = [fitz.Rect([v for _, v in coords]) for coords, _, _ in out]
        body = [r for r, (_, _, label) in zip(rects, out) if label == 'plain text'
                and abs(r.x0 - x) < em and -.3 * em < r.y0 - y < 1.2 * em and r.width > 12 * em]
        if len(body) != 1:
            continue
        body = body[0]
        same = [(c, s) for _, row in rows for c, s in row
                if abs(c['origin'][1] - y) < .3 * em and body.x0 - em < c['bbox'][0] < body.x1]
        after = [(c, s) for _, row in rows for c, s in row
                 if .8 * em < c['origin'][1] - y < 1.6 * em and body.x0 - em < c['bbox'][0] < body.x1]
        if not after or not same:
            continue
        fonts = {s['font'] for _, s in same}
        right = max(c['bbox'][2] for c, _ in same)
        if len(fonts) != 1 or fonts & {s['font'] for _, s in after} or right > body.x1 - em:
            continue
        box = fitz.Rect(max(0., x - .05 * em), y - em - .5, right + .5, y + .1)
        # Glyphs already inside a detected box stay there.
        if any(r.y0 < y - .5 * em < r.y1 and r.x0 < box.x1 and r.x1 > box.x0 for r in rects):
            continue
        out.append((tuple((64, float(v)) for v in box), .99, 'title'))
    return out
