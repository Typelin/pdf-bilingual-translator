"""Recover short clipped word prefixes and sentence punctuation in prose boxes."""
import re
import pymupdf as fitz


_WORD = re.compile(r"[A-Za-z]{2,}(?:[-'][A-Za-z]+)*")
_END = frozenset('.,;:!?)”’]')


def _extensions(line, r):
    if line['dir'][0] < .999 or abs(line['dir'][1]) > .01:
        return
    pairs = [(c,s) for s in line['spans'] for c in s['chars'] if not c['c'].isspace()]
    if len(pairs) < 7:
        return
    # Require a continuous prose line (or a long run-in heading word like `Acknowledgements`),
    # not isolated math, code, or a list marker.
    text = ''.join(c['c'] for c,s in pairs)
    has_space = any(c['c'].isspace() for s in line['spans'] for c in s['chars'])
    is_runin_heading = bool(re.fullmatch(r"[A-Za-z]{6,}", text))
    if not re.search('[a-z]{4}',text) or (not has_space and not is_runin_heading):
        return
    for end in (False,True):
        c,s = pairs[-1 if end else 0]
        em = s['size']
        y = c['origin'][1]
        if (not 5 < em < 22 or not r.y0+.4*em < y < r.y1+.02*em
                or s['flags'] & (fitz.TEXT_FONT_MONOSPACED | fitz.TEXT_FONT_SUPERSCRIPT)
                or not s.get('alpha',255)):
            continue
        if end:
            prev = pairs[-2][0]
            if (c['c'] in _END and -.05*em < c['bbox'][0]-r.x1 < .42*em
                    and abs(prev['origin'][1]-y) < .12*em and prev['bbox'][0] < r.x1
                    and -.15*em < c['bbox'][0]-prev['bbox'][2] < .52*em
                    and c['bbox'][2]-r.x1 < .96*em):
                yield True,c['bbox'][2]+.08*em,em
            elif (c['bbox'][2] > r.x1 + .05
                  and '://' not in text
                  and pairs[0][0]['bbox'][0] >= r.x0 - .5*em):
                # Recover trailing ASCII word letters clipped by the detector's right edge
                # (e.g. `Cholesk|y`, `increase|d`, `fruitfu|l`) when the line's left edge
                # is already cleanly inside `r` and only the final word tail protrudes.
                cut = next((k for k, (ch, _sp) in enumerate(pairs) if ch['bbox'][2] > r.x1 + .05), None)
                if cut is not None and cut >= 2 and pairs[cut][0]['bbox'][0] < r.x1 + .22*em:
                    tail = pairs[cut:]
                    if 1 <= len(tail) <= 4 and tail[-1][0]['bbox'][2] - r.x1 <= 1.5 * em:
                        anchor_ch, anchor_sp = pairs[cut - 1]
                        core = [p for p in tail if p[0]['c'] not in _END]
                        trailing_punct = [p for p in tail[len(core):] if p[0]['c'] in _END]
                        if (core and len(core) + len(trailing_punct) == len(tail)
                                and anchor_ch['c'].isascii() and anchor_ch['c'].isalpha()
                                and all(ch['c'].isascii() and ch['c'].isalpha()
                                        and sp['font'] == anchor_sp['font']
                                        and abs(ch['origin'][1] - anchor_ch['origin'][1]) < .08*em
                                        for ch, sp in core)
                                and all(abs(ch['origin'][1] - anchor_ch['origin'][1]) < .12*em
                                        for ch, _ in trailing_punct)
                                and all(-.16*em <= pairs[k+1][0]['bbox'][0] - pairs[k][0]['bbox'][2] <= .22*em
                                        for k in range(cut - 1, cut - 1 + len(core)))
                                and all(-.16*em <= pairs[k+1][0]['bbox'][0] - pairs[k][0]['bbox'][2] <= .30*em
                                        for k in range(cut - 1 + len(core), len(pairs) - 1))):
                            yield True, tail[-1][0]['bbox'][2] + .08*em, em
        elif .25*em < r.x0-c['bbox'][0] < 2.35*em and pairs[-1][0]['bbox'][2] > r.x0+5*em:
            prefix = [(a,b) for a,b in pairs if a['bbox'][0] < r.x0]
            if not 1 <= len(prefix) <= 5 or not all(b['font']==s['font'] and abs(a['origin'][1]-y)<.08*em for a,b in prefix):
                continue
            # The clipped word must run inside the box or be immediately followed by prose.
            j = len(prefix)
            if not _WORD.fullmatch(text[:max(2,j)]) or not pairs[j][0]['c'].isalpha():
                continue
            if all(-.16*em < pairs[k+1][0]['bbox'][0]-pairs[k][0]['bbox'][2] < .55*em for k in range(j)):
                yield False,c['bbox'][0]-.08*em,em


def _clipped_row(r, nearby, lines, rects, page_width):
    """A single baseline whose detector clipped both ends, including a word."""
    owned = [l for l in nearby if r.y0 < (l['bbox'][1]+l['bbox'][3])/2 < r.y1]
    if len(owned) != 1:
        return
    line = owned[0]
    if line['dir'][0] < .999 or abs(line['dir'][1]) > .01:
        return
    spans = line['spans']
    text = ''.join(c['c'] for s in spans for c in s['chars']).strip()
    if (len(_WORD.findall(text)) < 5 or not text[:1].isalpha()
            or not re.fullmatch(r"[a-zA-Z ,.'’—–-]+", text) or text.count(' ') < 3):
        return
    chars = [c for s in spans for c in s['chars'] if not c['c'].isspace()]
    em = spans[0]['size']
    if not 5 < em < 22 or not .75*em < r.height < 1.65*em:
        return
    if any(s['flags'] & (fitz.TEXT_FONT_MONOSPACED | fitz.TEXT_FONT_SUPERSCRIPT)
           or abs(s['size']-em) > .04*em or not s.get('alpha', 255) for s in spans):
        return
    y = chars[0]['origin'][1]
    if not r.y0+.5*em < y < r.y1 or any(abs(c['origin'][1]-y) > .06*em for c in chars):
        return
    left, right = chars[0]['bbox'][0], chars[-1]['bbox'][2]
    if not (0 < left-.5 < right+.5 < page_width and 1*em < r.x0-left < 4*em
            and .6*em < right-r.x1 < 3*em and r.width > .75*(right-left)):
        return
    cut = False
    for a, b in zip(chars, chars[1:]):
        gap = b['bbox'][0] - a['bbox'][2]
        if not -.2*em < gap < .6*em:
            return
        if (a['c'].isalpha() and b['c'].isalpha() and gap < .13*em
                and any(a['bbox'][0] < x < b['bbox'][0] for x in (r.x0, r.x1))):
            cut = True
    if not cut:
        return
    # Overlapping padding from adjacent paragraphs is harmless. Reject actual
    # ink, competing boxes in the ink band and glyphs in either new strip.
    band = fitz.Rect(left-.5, line['bbox'][1], right+.5, line['bbox'][3])
    if any(other is not r and other.intersects(band) for other in rects):
        return
    for other in lines:
        if other is line or not fitz.Rect(other['bbox']).intersects(fitz.Rect(band.x0, r.y0, band.x1, r.y1)):
            continue
        if any(not c['c'].isspace() and r.y0 <= c['origin'][1] <= r.y1
               and band.x0 < c['bbox'][2] and c['bbox'][0] < band.x1
               for s in other['spans'] for c in s['chars']):
            return
    return fitz.Rect(band.x0, r.y0, band.x1, r.y1)


def clean_boxes(page, boxes):
    if page.rotation or not any(b[2]=='plain text' for b in boxes):
        return boxes
    lines = [l for b in page.get_text('rawdict',flags=0)['blocks'] for l in b.get('lines',())]
    rects = [fitz.Rect([c[1] for c in coords]) for coords,_,_ in boxes]
    out = list(boxes)
    for i,(coords,score,tag) in enumerate(boxes):
        r = rects[i]
        if tag!='plain text' or r.width < 100 or r.height > 0.9 * page.rect.height:
            continue
        nearby = [l for l in lines if fitz.Rect(l['bbox']).intersects(r)]
        expanded = _clipped_row(r, nearby, lines, rects, page.rect.width)
        if expanded is not None:
            rects[i] = expanded
            out[i] = (tuple((k,v) for (k,_),v in zip(coords,expanded)),score,tag)
            continue
        for line in nearby:
            for end,x,em in _extensions(line,r):
                if not 0 < x < page.rect.width:
                    continue
                strip = fitz.Rect(r.x1 if end else x,r.y0,x if end else r.x0,r.y1)
                if strip.is_empty:
                    continue
                # Allow extending through an already-overlapping prose box (which may
                # also carry the clipped letter), but never cross into a separate column
                # or a non-prose box (table/figure/title/formula).
                if any(
                    j != i and boxes[j][2] != 'abandon' and a.intersects(strip)
                    and not (boxes[j][2] == 'plain text' and a.intersects(r))
                    for j, a in enumerate(rects)
                ):
                    continue
                # New ink must belong to an independently supported row in this same box.
                if any(l is not line and not any(edge==end for edge,_,_ in _extensions(l,r))
                       and any(not c['c'].isspace() and c['origin'] in strip for s in l['spans'] for c in s['chars'])
                       for l in lines if fitz.Rect(l['bbox']).intersects(strip)):
                    continue
                r[2 if end else 0] = x
                out[i] = (tuple((k,v) for (k,_),v in zip(coords,r)),score,tag)
    return out
