"""Restore literal fixed-pitch spaces lost during engine serialization.

Some PDF writers place each character separately and remove repeated spaces.
The ink is identical, but plain-text extraction then loses indentation levels.
Repair only gaps on a source grid with an unchanged following glyph and
an observed space encoding in the same target font resource.
"""
from __future__ import annotations

import re
from collections import defaultdict

from layout_fix import MONO_NAME, measured_mono_fonts

_SPACE_OP = re.compile(
    rb"\b(?P<start>BT\s*/(?P<font>[^\s/]+)\s+(?P<size>\d*\.?\d+)\s+Tf\s+)"
    rb"(?P<x>-?\d*\.?\d+)\s+(?P<y>-?\d*\.?\d+)\s+TD\s*"
    rb"<(?P<code>[0-9A-Fa-f]{2}(?:[0-9A-Fa-f]{2})?)>\s*Tj\s*ET\b"
)


def _mono(page, measured=()):
    for span in page.get_texttrace():
        if (span["type"] != 0 or tuple(span["dir"]) != (1, 0)
                or not (span["flags"] & 8 or MONO_NAME.search(span["font"])
                        or span["font"] in measured)):
            continue
        yield span["font"], span["size"], span["chars"]


def _key(x, y):
    return round(x * 4), round(y * 4)


def _printed(page):
    # Other glyphs and duplicate paints occupy a cell but cannot be anchors.
    printed = {}
    for span in page.get_texttrace():
        plain = span['type'] == 0 and tuple(span['dir']) == (1, 0)
        for code, _, (x, y), box in span['chars']:
            key = _key(x, y)
            if not plain or key in printed:
                printed[key] = None
            else:
                printed[key] = (code, span['font'], round(span['size'], 1), box[2] - box[0])
    return printed


def _gaps(run, x, y, code, face, printed):
    """Key each missing interval by the first surviving cell after it."""
    start = run[0]
    pitch = (x - start) / len(run)
    anchor = printed.get(_key(x, y))
    if not anchor or anchor[:3] != (code, *face) or abs(anchor[3] - pitch) > .15:
        return
    gaps = []
    first = None
    for i, sx in enumerate(run):
        key = _key(sx, y)
        if abs(sx - start - i * pitch) > .15:
            return
        if key not in printed:
            if first is None:
                first = i
            continue
        cell = printed[key]
        if not cell or cell[:3] != (32, *face) or abs(cell[3] - pitch) > .15:
            return
        if first is not None:
            gaps.append((key, (run[first], i - first)))
            first = None
    if first is not None:
        gaps.append((_key(x, y), (run[first], len(run) - first)))
    yield from gaps


def _missing_runs(source, page, measured=(), *, printed=None):
    if printed is None:
        printed = _printed(page)
    fixes = {}
    run = []
    prev_face = prev_y = None
    for font, size, chars in _mono(source, measured):
        face = (font, round(size, 1))
        for code, _, (x, y), _ in chars:
            # A space-only span and its indented statement may be separate.
            if run and (face != prev_face or abs(y - prev_y) > .1
                        or not .25 * size < x - run[-1] < .95 * size):
                run = []
            if code == 32:
                run.append(x)
                prev_face, prev_y = face, y
                continue
            if 2 <= len(run) <= 256:
                fixes.update(_gaps(run, x, y, code, face, printed))
            run = []
    return fixes


def restore(source, page):
    if source.rotation or page.rotation or page.rect != source.rect or page.rect != page.mediabox:
        return 0
    measured = measured_mono_fonts(source)
    if not any(MONO_NAME.search(f[3]) or "Courier" in f[3]
               or any(name in f[3] for name in measured) for f in source.get_fonts()):
        return 0
    printed = _printed(page)
    pending = _missing_runs(source, page, measured, printed=printed)
    if not pending:
        return 0
    original = page.read_contents()
    height = page.rect.height

    # Never assume a PDF space is encoded as 0x20. Look it up in the exact
    # same target resource, face, size and pitch, including subset fonts.
    spaces = defaultdict(set)
    targets = {}
    for m in _SPACE_OP.finditer(original):
        key = _key(float(m['x']), height - float(m['y']))
        cell = printed.get(key)
        if not cell or abs(float(m['size']) - cell[2]) > .06:
            continue
        resource = (m['font'], cell[1], cell[2], round(cell[3], 2))
        if cell[0] == 32:
            spaces[resource].add(m['code'].lower())
        if key in pending:
            targets[key] = (m, resource) if key not in targets else None

    inserts = {}
    for key, target in targets.items():
        if not target:
            continue
        m, resource = target
        if len(spaces[resource]) != 1:
            continue
        space = next(iter(spaces[resource]))
        start, count = pending[key]
        # Keep the original TD and glyph bytes even for a fully lost run.
        inserts[m.start()] = (m['start'] + f'{start:.5f} '.encode() + m['y']
                              + b' TD <' + space * count + b'>Tj ET ')
    if not inserts:
        return 0
    pieces = []
    offset = 0
    for pos, text in sorted(inserts.items()):
        pieces.extend((original[offset:pos], text))
        offset = pos
    pieces.append(original[offset:])
    # Keep the page's original indirect objects intact, including shared streams.
    doc = page.parent
    ref = doc.get_new_xref()
    doc.update_object(ref, "<<>>")
    doc.update_stream(ref, b''.join(pieces))
    page.set_contents(ref)
    return len(inserts)
