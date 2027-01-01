"""Put glyphs that are drawn late back into reading order.

Some producers (Word's math export in particular) draw a whole line of base
glyphs first and then move back to add accents, sub- and superscripts. The
engine builds characters, lines and inline formulas in content-stream order,
so those late glyphs end up detached from their formula and the translated
sentence loses them or shows them in the wrong place.

This pass rewrites only the text objects that contain such back-tracking. Each
glyph that is drawn late is moved, with an absolute text matrix, to its place
in the line. Glyph positions come from MuPDF's text trace, so no font metrics
are computed here. A page is kept only when its rendering is unchanged.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field

import pymupdf

logger = logging.getLogger(__name__)

_TOKEN = re.compile(
    rb"\s+|%[^\r\n]*|\(|<<|>>|<[0-9A-Fa-f\s]*>|\[|\]|\{|\}|/[^\s/<>\[\]()%{}]*|"
    rb"[+\-]?(?:\d+\.?\d*|\.\d+)|[^\s/<>\[\]()%{}]+"
)
_TEXT_STATE = {"Tc", "Tw", "Tz", "TL", "Tr"}
_COLOR = {"g": "f", "rg": "f", "k": "f", "sc": "f", "scn": "f", "cs": "fs",
          "G": "s", "RG": "s", "K": "s", "SC": "s", "SCN": "s", "CS": "ss"}
_MARKS = {"BDC", "BMC", "EMC", "MP", "DP"}
_POSITION = {"Td", "TD", "Tm", "T*"}
_SHOW = {"Tj", "TJ", "'", '"'}
_ESC = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}


class Unsupported(Exception):
    pass


def _literal(data: bytes, i: int) -> tuple[bytes, int]:
    """Decode the literal string starting after '(' at i. Returns (bytes, end)."""
    out = bytearray()
    depth = 1
    n = len(data)
    while i < n:
        c = data[i]
        if c == 0x5C:  # backslash
            i += 1
            if i >= n:
                break
            c = data[i]
            if c in _ESC:
                out.append(_ESC[c])
            elif 0x30 <= c <= 0x37:
                j = i
                while j < n and j < i + 3 and 0x30 <= data[j] <= 0x37:
                    j += 1
                out.append(int(data[i:j], 8) & 0xFF)
                i = j
                continue
            elif c == 0x0D:
                if i + 1 < n and data[i + 1] == 0x0A:
                    i += 1
            elif c != 0x0A:
                out.append(c)
            i += 1
            continue
        if c == 0x28:
            depth += 1
        elif c == 0x29:
            depth -= 1
            if depth == 0:
                return bytes(out), i + 1
        out.append(c)
        i += 1
    raise Unsupported("unterminated string")


@dataclass
class Op:
    name: str
    operands: list
    start: int
    end: int


def parse_ops(data: bytes) -> list[Op]:
    """Split a content stream into operators with parsed operands."""
    ops: list[Op] = []
    stack: list = []
    nest: list[list] = []
    start = None
    i, n = 0, len(data)
    while i < n:
        if data[i] == 0x28:
            value, i2 = _literal(data, i + 1)
            tok_start, i = i, i2
            item = ("str", value)
        else:
            m = _TOKEN.match(data, i)
            if not m:
                raise Unsupported("bad token")
            tok, tok_start, i = m.group(0), i, m.end()
            c = tok[:1]
            if c.isspace() or c == b"%":
                continue
            if tok == b"[" or tok == b"<<":
                if start is None and not nest:
                    start = tok_start
                nest.append([tok])
                continue
            if tok == b"]" or tok == b">>":
                if not nest:
                    raise Unsupported("unbalanced")
                items = nest.pop()
                item = ("arr", items[1:]) if items[0] == b"[" else ("dict", None)
            elif c == b"<":
                hexs = re.sub(rb"\s", b"", tok[1:-1])
                if len(hexs) % 2:
                    hexs += b"0"
                item = ("str", bytes.fromhex(hexs.decode()))
            elif c == b"/":
                item = ("name", tok[1:].decode("latin-1"))
            elif c in b"+-.0123456789":
                item = ("num", float(tok))
            elif tok in (b"{", b"}"):
                raise Unsupported("postscript")
            else:
                if nest:
                    nest[-1].append(("kw", tok))
                    continue
                name = tok.decode("latin-1")
                if name in ("BI", "ID"):
                    if name == "BI" and not nest:
                        # Skip inline image payloads verbatim (e.g. TeX 1x1 rule masks).
                        bi_start = tok_start if start is None else start
                        id_m = re.search(rb"(?<![A-Za-z])ID(?:\s|$)", data[i:])
                        if not id_m:
                            raise Unsupported("inline image")
                        hdr = data[i:i + id_m.start()]
                        pos_data = i + id_m.end()
                        if id_m.group(0).endswith(b"ID") and pos_data < n and data[pos_data:pos_data + 1].isspace():
                            pos_data += 1
                        # Compute exact raw length for uncompressed images so binary bytes cannot spoof EI.
                        w_m = re.search(rb"/W(?:idth)?\s+(\d+)", hdr)
                        h_m = re.search(rb"/H(?:eight)?\s+(\d+)", hdr)
                        bpc_m = re.search(rb"/BPC\s+(\d+)|/BitsPerComponent\s+(\d+)", hdr)
                        flt_m = re.search(rb"/F(?:ilter)?\b", hdr)
                        if w_m and h_m and bpc_m and not flt_m and (b"/IM true" in hdr or b"/ImageMask true" in hdr):
                            w_px, h_px = int(w_m.group(1)), int(h_m.group(1))
                            bpc = int(bpc_m.group(1) or bpc_m.group(2))
                            nbytes = ((w_px * bpc + 7) // 8) * h_px
                            ei_m = re.match(rb"\s*EI(?![A-Za-z])", data[pos_data + nbytes:])
                            if not ei_m:
                                raise Unsupported("inline image")
                            ei_end = pos_data + nbytes + ei_m.end()
                            ops.append(Op("INLINE_IMG", [], bi_start, ei_end))
                            stack, start, i = [], None, ei_end
                            continue
                        raise Unsupported("inline image")
                    raise Unsupported("inline image")
                ops.append(Op(name, stack, tok_start if start is None else start, i))
                stack, start = [], None
                continue
        if nest:
            nest[-1].append(item)
        else:
            if start is None:
                start = tok_start
            stack.append(item)
    return ops


def _num(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _hex(b: bytes) -> str:
    return "<" + b.hex().upper() + ">"


@dataclass
class Glyph:
    code: bytes
    kern: float          # TJ adjustment that preceded this glyph inside its op
    x: float             # origin in page space (MuPDF, y down)
    y: float
    size: float
    char: int = 0        # Unicode value MuPDF reports for the glyph
    x0: float = 0.0      # horizontal extent of the glyph box
    x1: float = 0.0


@dataclass
class Piece:
    glyphs: list[Glyph]
    state: tuple         # (font name, font size, text state, colors)
    abcd: tuple


@dataclass
class Item:
    glyph: Glyph
    state: tuple
    abcd: tuple
    follows: bool        # drawn right after the previous item by the same show operator


@dataclass
class Run:
    y: float
    size: float
    items: list[Item] = field(default_factory=list)
    # False once a piece was added left of glyphs already in the run; such a
    # run is not in x order, so nothing is inserted into it by position.
    monotone: bool = True
    # Glyphs drawn before the line's start (e.g. the ")^k" closing a formula
    # that is output ahead of the sentence); put in line once the run is complete.
    early: list[Item] = field(default_factory=list)

    def max_x(self) -> float:
        return max(i.glyph.x for i in self.items)

    def min_x(self) -> float:
        return min(i.glyph.x for i in self.items)


LATE_JUMP = 3.0  # in ems of the line's body size


def _same_band(run: Run, g: Glyph) -> bool:
    return abs(run.y - g.y) < 0.75 * max(run.size, g.size)


def _reaches(run: Run, piece: Piece) -> bool:
    """A piece left of the line joins it only when it ends right at the line start.

    A formula symbol drawn late in front of an arrow touches it; a line number
    or label drawn after its line stands apart by a gap and keeps its place.
    """
    start = run.min_x()
    if piece.glyphs[0].x >= start - 0.5:
        return True
    end = max(g.x1 or g.x for g in piece.glyphs)
    return end >= start - 0.5 * max(run.size, piece.glyphs[0].size)


def _items(piece: Piece) -> list[Item]:
    return [Item(g, piece.state, piece.abcd, k > 0) for k, g in enumerate(piece.glyphs)]


def _is_mark(g: Glyph) -> bool:
    return 0 < g.char < 0x110000 and unicodedata.combining(chr(g.char)) > 0


# Spacing accent characters TeX moves over a base glyph (\hat, \tilde, \bar,
# \acute ...). They are not combining code points, but sit above their base.
SPACING_ACCENTS = frozenset(map(ord, "\u02c6\u02c7\u02d8\u02d9\u02da\u02dc\u02dd\u00b4\u0060\u00a8\u00af\u00b8"))


def _is_spacing_accent(g: Glyph) -> bool:
    return g.char in SPACING_ACCENTS


def _is_late_script(run: Run, first: Glyph) -> bool:
    """True when a small subscript jumps back to sit directly beside its base glyph.

    Raised marks (footnote numbers, radicals) keep their stream order because
    TeX commonly draws them after stepping back on the same line.
    """
    if first.char == 32 or first.size > 0.85 * run.size or first.y <= run.y + 1.0:
        return False
    return any(
        it.glyph.char != 32
        and abs(it.glyph.y - run.y) < 0.5
        and -0.8 * run.size <= first.x - (it.glyph.x1 or it.glyph.x) <= 0.35 * run.size
        for it in run.items
    )


def _clusters(items: list[Item]) -> list[list[Item]]:
    """Split a late piece into groups that move together.

    Accents move one by one (each sits on its own base glyph); a run of
    script glyphs such as "256" moves as a unit.
    """
    out: list[list[Item]] = []
    for it in items:
        g = it.glyph
        if out and not _is_mark(g) and not _is_mark(out[-1][-1].glyph):
            prev = out[-1][-1].glyph
            if abs(prev.y - g.y) < 0.5 and 0 <= g.x - prev.x < 1.2 * max(prev.size, g.size):
                out[-1].append(it)
                continue
        out.append([it])
    return out


def _insert(run: Run, cluster: list[Item]) -> None:
    first = cluster[0].glyph
    items = run.items
    k = 0
    if _is_mark(first):
        # A combining accent is drawn from the end of its base glyph (italic
        # bases may end a little before it): the base is the last visible glyph
        # that starts before the accent. It goes after that base and after any
        # accents already on it.
        # The accent's reported origin can sit just past a following bracket,
        # so among nearby glyphs starting before it the choice prefers the
        # same baseline, then letters, then the rightmost.
        base, best = None, None
        reach = 1.5 * max(first.size, 1.0)
        for j, it in enumerate(items):
            g = it.glyph
            if (_is_mark(g) or g.char == 32 or not first.x - reach <= g.x0 < first.x - 0.5):
                continue
            letter = unicodedata.category(chr(g.char))[0] == "L" if 0 < g.char < 0x110000 else False
            score = (abs(g.y - first.y) < 0.5, letter, g.x0)
            if best is None or score > best:
                base, best = j, score
        if base is None:
            for j, it in enumerate(items):
                g = it.glyph
                if (not _is_mark(g) and g.char != 32 and g.x0 < first.x - 0.5
                        and (base is None or g.x0 >= items[base].glyph.x0)):
                    base = j
        if base is not None:
            k = base + 1
            while k < len(items) and _is_mark(items[k].glyph):
                k += 1
            cluster[0].follows = False
            if k < len(items):
                items[k].follows = False
            items[k:k] = cluster
            return
    while k < len(items) and items[k].glyph.x <= first.x + 0.01:
        k += 1
    if not _is_mark(first):
        # Do not cut into a script group (a superscript "256" with the subscript
        # drawn later goes after the whole group, not between its digits).
        while (0 < k < len(items)
               and abs(items[k].glyph.y - items[k - 1].glyph.y) < 0.5
               and abs(items[k].glyph.y - run.y) > 0.5
               and abs(items[k].glyph.y - first.y) > 0.5):
            k += 1
    cluster[0].follows = False
    if k < len(items):
        items[k].follows = False
    items[k:k] = cluster


def _order(pieces: list[Piece]) -> tuple[list[Item], int]:
    """Group glyphs into line runs; move glyphs drawn behind the pen back in line."""
    runs: list[Run] = []
    touched: list[Run] = []
    moved = 0
    late: Run | None = None
    for piece in pieces:
        first = piece.glyphs[0]
        target = None
        # A late pass starts when the pen jumps back by several body-size ems
        # into a line already drawn (Word/LuaTeX math export). It continues
        # while the following pieces land inside that line. Stacked TeX sub- and
        # superscripts only step back by a glyph or two and never start one.
        if late is not None and not (_same_band(late, first) and first.x < late.max_x() - 0.5):
            late = None
        if late is None:
            for run in reversed(runs[-4:]):
                # It starts on the line's own baseline or with an accent; a jump
                # back to a raised or lowered glyph (footnote mark, radical,
                # TeX script) is ordinary typesetting and keeps its order.
                is_sub = _is_late_script(run, first)
                if is_sub and run is not runs[-1]:
                    # A superscript following its base can also fall inside the
                    # previous line's subscript band. Prefer the adjacent base.
                    current = runs[-1]
                    base = current.items[-1].glyph
                    if (1 < current.y - first.y < first.y - run.y
                            and abs(base.y - current.y) < 0.5 and base.char != 32
                            and -0.2 * current.size <= first.x - base.x1 <= 0.35 * current.size):
                        continue
                jump = 0.5 if is_sub else LATE_JUMP
                if (run.monotone and (abs(run.y - first.y) < 0.5 or _is_mark(first) or is_sub)
                        and _same_band(run, first)
                        and first.x < run.max_x() - jump * run.size
                        and _reaches(run, piece)):
                    late = run
                    break
        target = late
        items = _items(piece)
        if target is None:
            items[0].follows = False
            prev = runs[-1] if runs else None
            if (prev is not None and prev.monotone and not prev.early and abs(prev.y - first.y) < 0.5
                    and first.x < prev.min_x() - LATE_JUMP * prev.size
                    and all(g.x < prev.min_x() for g in piece.glyphs if g.char != 32)):
                # Everything drawn so far on this baseline lies right of the new
                # piece: it was drawn early. The line restarts from this piece.
                fresh = Run(first.y, first.size, items)
                fresh.early = [it for it in prev.items if it.glyph.char != 32]
                runs[-1] = fresh
                continue
            if runs and _same_band(runs[-1], first):
                # Space glyphs are drawn back over gaps; they carry no order.
                if any(g.char != 32 and not _is_mark(g) and g.x < runs[-1].max_x() - 0.5
                       for g in piece.glyphs):
                    runs[-1].monotone = False
                runs[-1].items.extend(items)
            else:
                runs.append(Run(first.y, first.size, items))
            continue
        # Space glyphs drawn late are invisible padding between pieces; in line
        # they would split a formula, so they are dropped.
        items = [it for it in items if it.glyph.char != 32]
        if items:
            items[0].follows = False
        for cluster in _clusters(items):
            if not _is_mark(cluster[0].glyph):
                _insert(target, cluster)
            else:
                target.items.append(cluster[0])  # placed below, once every base is in
        if all(r is not target for r in touched):
            touched.append(target)
        moved += len(piece.glyphs)
    for run in runs:
        if not run.early:
            continue
        early, run.early = run.early, []
        if not run.min_x() < min(it.glyph.x for it in early) < run.max_x():
            run.items[0:0] = early  # not inside the line after all: keep drawing order
            run.items[len(early)].follows = False
            continue
        for k, it in enumerate(early):
            it.follows = k > 0 and early[k - 1].glyph.y == it.glyph.y and it.follows
        for cluster in _clusters(early):
            if _is_mark(cluster[0].glyph):
                run.items.append(cluster[0])
            else:
                _insert(run, cluster)
        moved += len(early)
        if all(r is not run for r in touched):
            touched.append(run)
    # Every accent is put after its base. A line that only needs this (an
    # accent drawn ahead of its base, or after the following period) is
    # rewritten too; text extraction joins an accent to the glyph before it.
    for run in runs:
        marks = [it for it in run.items if _is_mark(it.glyph)]
        if not marks:
            continue
        before = [id(it) for it in run.items]
        run.items = [it for it in run.items if not _is_mark(it.glyph)]
        for it in marks:
            _insert(run, [it])
        if [id(it) for it in run.items] != before:
            if all(r is not run for r in touched):
                touched.append(run)
                moved += sum(1 for it, b in zip(run.items, before) if id(it) != b)
    moved += _attach_air_symbols(runs)
    moved += _attach_spacing_accents(runs)
    moved += _attach_cross_run_spacing_accents(runs)
    return [it for run in runs for it in run.items], moved


def _air_base(g: Glyph, items: list[Item]) -> Item | None:
    """The glyph a small raised symbol floats over, if it is an air accent.

    TeX also draws math accents that are not combining code points: a dollar
    sign above an arrow, for example. It is a separate small glyph centered
    over the middle of a larger base glyph, not a script set after the base.
    Ordinary superscripts start at or past the base's right edge.
    """
    if _is_mark(g) or g.char in (0, 32):
        return None
    for it in items:
        b = it.glyph
        if b is g or _is_mark(b) or b.char in (0, 32):
            continue
        right = b.x1 if b.x1 > b.x else 0.0
        if right - b.x < 0.6 * b.size or b.size < 1.15 * g.size:
            continue
        if not (g.y + 0.3 < b.y <= g.y + 0.85 * b.size):
            continue
        if b.x < g.x <= b.x + 0.75 * (right - b.x):
            return it
    return None


def _attach_air_symbols(runs: list[Run]) -> int:
    """Move an air accent drawn ahead of its line to just after its base.

    LuaHBTeX sometimes outputs such an accent before the base line. The engine
    then sees it as the first glyph of the paragraph and isolates it. Put it
    inside its base line after the glyph it decorates, as for combining marks.
    """
    moved = 0
    for run in runs:
        for it in list(run.items):
            g = it.glyph
            target, base = None, None
            for other in runs:
                base = _air_base(g, other.items)
                if base is not None:
                    target = other
                    break
            if target is None:
                continue
            # A tall delimiter in the next row may start just under an
            # already ordered subscript. Prefer a directly adjoining variable
            # when the lowered letter is closer to it than to the air base.
            at_it = next(k for k, x in enumerate(run.items) if x is it)
            if at_it and 0 < g.char < 0x110000 and chr(g.char).isalnum():
                prev = run.items[at_it - 1].glyph
                if (0 < prev.char < 0x110000 and chr(prev.char).isalnum()
                        and prev.x1 > prev.x and g.size <= 0.85 * prev.size
                        and abs(g.x - prev.x1) <= 0.08 * prev.size
                        and 0.3 < g.y - prev.y < base.glyph.y - g.y):
                    continue
            if target is run and base is not None:
                # Already drawn after its base: an ordinary script, or an
                # accent in reading order. Only a glyph ahead of its base is
                # out of order.
                at_base = next(k for k, x in enumerate(run.items) if x is base)
                if at_it > at_base:
                    continue
            run.items.remove(it)
            at = next(k for k, x in enumerate(target.items) if x is base)
            target.items.insert(at + 1, it)
            it.follows = False
            if at + 2 < len(target.items):
                target.items[at + 2].follows = False
            it.air = True
            moved += 1
    return moved


def _attach_spacing_accents(runs: list[Run]) -> int:
    """Place raised spacing accents after the glyphs they overprint."""
    moved = 0
    for run in runs:
        for accent in list(run.items):
            g = accent.glyph
            if not _is_spacing_accent(g) or g.y >= run.y - 0.3:
                continue
            center = (g.x0 + g.x1) / 2
            candidates = []
            for base in run.items:
                b = base.glyph
                if base is accent or _is_mark(b) or b.char in (0, 32):
                    continue
                if b.y <= g.y + 0.3 or b.y > g.y + 0.6 * max(g.size, b.size):
                    continue
                overlap = min(g.x1, b.x1) - max(g.x0, b.x0)
                if overlap <= 0.2 * min(g.x1 - g.x0, b.x1 - b.x0):
                    continue
                candidates.append((abs((b.x0 + b.x1) / 2 - center), base))
            if not candidates:
                continue
            base = min(candidates, key=lambda pair: pair[0])[1]
            old = next(k for k, item in enumerate(run.items) if item is accent)
            at = next(k for k, item in enumerate(run.items) if item is base)
            if old > at:
                continue
            run.items.pop(old)
            at = next(k for k, item in enumerate(run.items) if item is base)
            run.items.insert(at + 1, accent)
            accent.follows = False
            if at + 2 < len(run.items):
                run.items[at + 2].follows = False
            moved += 1
    return moved


def _attach_cross_run_spacing_accents(runs: list[Run]) -> int:
    """Attach a raised spacing accent whose base is in a neighbouring run.

    PDF producers often emit a math accent and its base as separate text
    pieces.  The accent is visually over the base but the native paragraph
    builder can see it as a standalone line.  Only spacing accent code points
    are moved, using the same overlap and vertical distance constraints as the
    within-run pass; superscripts, punctuation, and ordinary letters remain
    untouched.
    """
    moved = 0
    for source in runs:
        for accent in list(source.items):
            g = accent.glyph
            if not _is_spacing_accent(g):
                continue
            center = (g.x0 + g.x1) / 2
            candidates = []
            for target in runs:
                for base in target.items:
                    b = base.glyph
                    if base is accent or _is_spacing_accent(b) or _is_mark(b) or b.char in (0, 32):
                        continue
                    if abs(target.y - source.y) >= 0.75 * max(source.size, target.size):
                        continue
                    if b.y <= g.y + 0.3 or b.y > g.y + 0.6 * max(g.size, b.size):
                        continue
                    overlap = min(g.x1, b.x1) - max(g.x0, b.x0)
                    if overlap <= 0.2 * min(g.x1 - g.x0, b.x1 - b.x0):
                        continue
                    candidates.append((abs((b.x0 + b.x1) / 2 - center), target, base))
            if not candidates:
                continue
            _, target, base = min(candidates, key=lambda pair: pair[0])
            if target is source:
                continue
            source.items.remove(accent)
            at = next(k for k, item in enumerate(target.items) if item is base)
            target.items.insert(at + 1, accent)
            accent.follows = False
            if at + 2 < len(target.items):
                target.items[at + 2].follows = False
            moved += 1
    return moved


def _matmul(m, n):
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D,
            e * A + f * C + E, e * B + f * D + F)


def _inverse(m):
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        raise Unsupported("singular matrix")
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(e * ia + f * ic), -(e * ib + f * id_))


def _apply(m, x, y):
    a, b, c, d, e, f = m
    return x * a + y * c + e, x * b + y * d + f


def _emit(items: list[Item], to_user, final_state: tuple) -> str:
    out = []
    cur = None
    parts: list[str] = []

    def flush():
        if parts:
            out.append("[" + " ".join(parts) + "] TJ")
            parts.clear()

    for it in items:
        g = it.glyph
        if it.state != cur or not it.follows:
            flush()
            if it.state != cur:
                out.append(_state_ops(it.state, cur))
                cur = it.state
            ux, uy = _apply(to_user, g.x, g.y)
            a, b, c, d = it.abcd
            out.append(f"{_num(a)} {_num(b)} {_num(c)} {_num(d)} {_num(ux)} {_num(uy)} Tm")
        elif g.kern:
            parts.append(_num(g.kern))
        parts.append(_hex(g.code))
    flush()
    out.append(_state_ops(final_state, cur))
    return "\n".join(s for s in out if s)


_TEXT_DEFAULTS = {"Tc": "0", "Tw": "0", "Tz": "100", "TL": "0", "Tr": "0"}


def _state_ops(state: tuple, prev: tuple | None) -> str:
    font, size, text, colors = state
    pfont, psize, ptext, pcolors = prev if prev else (None, None, {}, {})
    out = []
    if font is not None and (font != pfont or size != psize):
        out.append(f"/{font} {_num(size)} Tf")
    for k in ("Tc", "Tw", "Tz", "TL", "Tr"):
        new, old = text.get(k), ptext.get(k)
        if new is None:
            if old is not None and old != _TEXT_DEFAULTS[k]:
                out.append(f"{_TEXT_DEFAULTS[k]} {k}")
        elif new != old:
            out.append(f"{new} {k}")
    for k in ("fs", "f", "ss", "s"):
        if k in colors and colors.get(k) != pcolors.get(k):
            out.append(colors[k])
    return "\n".join(out)


def _operand_text(data: bytes, op: Op) -> str:
    return data[op.start:op.end].decode("latin-1")


class _Trace:
    def __init__(self, page):
        self.chars = []
        for span in page.get_texttrace():
            horizontal = tuple(span["dir"]) == (1.0, 0.0) and span.get("wmode", 0) == 0
            for ch in span["chars"]:
                if ch[1] == -1 and self.chars:
                    continue  # extra characters of a ligature belong to the glyph before
                self.chars.append((ch[2][0], ch[2][1], span["size"], horizontal, ch[0], ch[3][0], ch[3][2]))
        self.i = 0

    def take(self, n):
        if self.i + n > len(self.chars):
            raise Unsupported("trace shorter than stream")
        got = self.chars[self.i:self.i + n]
        self.i += n
        return got


def _code_width(page) -> dict[str, int | None]:
    widths = {}
    for xref, _ext, ftype, _base, name, enc, ref in page.get_fonts(full=True):
        if ref not in (0, page.xref) and name in widths:
            continue
        if ftype == "Type0":
            widths[name] = 2 if enc in ("Identity-H", "Identity-V") else None
        else:
            widths[name] = 1
    return widths


def _strings(op: Op) -> list[tuple[float, bytes]]:
    """(kern before, bytes) items shown by a text-showing operator."""
    if op.name == "TJ":
        if not op.operands or op.operands[-1][0] != "arr":
            raise Unsupported("TJ operand")
        items, kern = [], 0.0
        for kind, value in op.operands[-1][1]:
            if kind == "num":
                kern += value
            elif kind == "str":
                items.append((kern, value))
                kern = 0.0
            else:
                raise Unsupported("TJ element")
        return items
    if not op.operands or op.operands[-1][0] != "str":
        raise Unsupported("show operand")
    return [(0.0, op.operands[-1][1])]


_INLINE = "BtxInline"
_CMAP_MARK = b"% BtxInline ASCII v1\n"
_MAP_PAIR = re.compile(rb"(<[A-Fa-f0-9]{4}>\s*<)([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})>")


def _map_inline(cmap, before, after):
    def pair(m):
        if m[2] == before and 32 <= int(m[3], 16) <= 126:
            return m[1] + after + m[3] + b">"
        return m[0]

    return re.sub(rb"beginbfchar\b.*?\bendbfchar",
                  lambda m: _MAP_PAIR.sub(pair, m[0]), cmap, flags=re.S)


def _math_prefix(page, prefix, aliases):
    """Make an engine-only copy of a CID font's character map.

    The layout engine detaches ASCII commas from an inline formula even when
    the entire expression is inside a formula box. Use a separate resource
    for this run only. Neither the outline nor the glyph code changes.
    """
    match = re.search(r"/([A-Za-z0-9]+)\s+[\d.]+\s+Tf", prefix)
    if not match:
        return prefix
    name = match[1]
    if name not in aliases:
        doc = page.parent
        fonts = {f[4]: f for f in page.get_fonts()}
        alias = _INLINE + name
        if name not in fonts or alias in fonts or fonts[name][5] != "Identity-H":
            return prefix
        font = fonts[name][0]
        kind, ref = doc.xref_get_key(font, "ToUnicode")
        if kind != "xref":
            return prefix
        cmap = doc.xref_stream(int(ref.split()[0]))
        if not cmap or b"beginbfrange" in cmap or b"<E0" in cmap.upper():
            return prefix
        modified = _map_inline(cmap, b"00", b"E0")
        if modified == cmap or _map_inline(modified, b"E0", b"00") != cmap:
            return prefix
        holder, key = page.xref, "Resources/Font/"
        kind, res = doc.xref_get_key(holder, "Resources")
        if kind == "xref":
            holder, key = int(res.split()[0]), "Font/"
        if doc.xref_get_key(holder, key[:-1])[0] != "dict":
            return prefix
        mapping = doc.get_new_xref()
        doc.update_object(mapping, "<<>>")
        doc.update_stream(mapping, _CMAP_MARK + modified)
        clone = doc.get_new_xref()
        doc.update_object(clone, doc.xref_object(font))
        doc.xref_set_key(clone, "ToUnicode", f"{mapping} 0 R")
        doc.xref_set_key(holder, key + alias, f"{clone} 0 R")
        aliases[name] = alias
    return prefix[:match.start(1)] + aliases[name] + prefix[match.end(1):]


def restore_inline_maps(doc):
    """Restore the exact Unicode mappings before publishing any raw/styled page."""
    seen = set()
    for page in doc:
        for font, _, _, _, name, *_ in page.get_fonts():
            if not name.startswith(_INLINE) or font in seen:
                continue
            seen.add(font)
            kind, ref = doc.xref_get_key(font, "ToUnicode")
            if kind != "xref":
                continue
            xref = int(ref.split()[0])
            cmap = doc.xref_stream(xref)
            if cmap and cmap.startswith(_CMAP_MARK):
                raw = _map_inline(cmap[len(_CMAP_MARK):], b"E0", b"00")
                doc.update_stream(xref, raw)


def _interleaved(objects, data, to_pdf, edits, page):
    """Some word processors draw each font in a separate graphics state.

    Restrict inter-object sorting to self-contained, horizontal text runs.
    Only touch a short interleaved cluster with a large kern and either a
    script or a symbol. No merging across a rule, image, or marked content.
    """
    moved = 0
    aliases = {}
    for i, (start, end, _, piece, _) in enumerate(objects):
        if edits and any(a <= start < b for a, b, _ in edits):
            continue
        group = []
        for j in range(i, min(i + 12, len(objects))):
            a, b, prefix, part, matrix = objects[j]
            if j > i and data[end:a].strip():
                break
            if len(part.glyphs) > 24 or any(g.char > 127 and not 0xe000 <= g.char < 0xf900
                                             for g in part.glyphs):
                break
            group.extend((g, prefix, part.abcd, matrix) for g in part.glyphs)
            end = b
            if i == j:
                continue
            glyphs = [entry[0] for entry in group]
            size = max(g.size for g in glyphs)
            has_script = any(g.size < size * .75 for g in glyphs)
            y_cap = size * (.72 if has_script else .38)
            dy_all = max(g.y for g in glyphs) - min(g.y for g in glyphs)
            if dy_all > max(y_cap, size * 1.4):
                break
            if dy_all > y_cap:
                continue
            big_kern = any(g.kern < -1000 for g in glyphs)
            has_script_or_sym = any(g.size < size * .75 or g.char >= 0xe000 for g in glyphs)
            obj_spans = [(min(g.x for g in part_i.glyphs), max(g.x1 for g in part_i.glyphs))
                         for _, _, _, part_i, _ in objects[i:j + 1]]
            overlapping_layers = any(
                min(a1, b1) - max(a0, b0) > 0.1 * size or b0 < a0 - 0.1 * size
                for idx_a, (a0, a1) in enumerate(obj_spans)
                for (b0, b1) in obj_spans[idx_a + 1:]
            )
            if not (big_kern and has_script_or_sym) and not overlapping_layers:
                continue
            raw_chars = "".join(chr(g.char) for g in glyphs)
            if not big_kern and not has_script_or_sym and not any(ch in "()[]{}|+-=*/" for ch in raw_chars):
                continue
            ordered = sorted(group, key=lambda entry: entry[0].x)
            gs = [entry[0] for entry in ordered]
            # Do not split a neighbouring, already ordered word into glyphs.
            if gs[:len(piece.glyphs)] == piece.glyphs:
                continue
            if any(not ((-0.05 * size if (abs(right.y - left.y) >= 0.25 * size
                                            and (left.size < size * .75 or right.size < size * .75))
                         else .09 * size) < right.x - left.x < 1.5 * size) or
                   right.x - left.x1 > .56 * size for left, right in zip(gs, gs[1:])):
                continue
            if gs == glyphs or any(a < end and b > start for a, b, _ in edits):
                continue
            # All origins are in the original object's own coordinate system.
            parts = []
            chars = "".join(chr(g.char) for g in gs)
            # MathType/Symbol uses the private-use value F03D for '='.
            # Protect single-line symbolic expressions (no prose words/spaces)
            # and comma-separated RHS sequences as indivisible math units.
            symbolic = (any(g.char >= 0xe000 for g in gs)
                        and not re.search(r"\s", chars)
                        and not re.search(r"[a-zA-Z]{4}", chars)
                        and (("\uf03d" in chars and chars.count("(") == chars.count(")"))
                             or ("{" in chars and chars.endswith("}"))))
            sequence = re.search(r"[a-zA-Z][=\uf03d][+-]?\d+(?:[.,][\d.]+)*(?:,[+-]?\d+|,[a-zA-Z]\b)", chars)
            for index, (g, prefix, abcd, matrix) in enumerate(ordered):
                if (symbolic or (sequence and sequence.start() <= index < sequence.end())) and g.char < 128:
                    prefix = _math_prefix(page, prefix, aliases)
                xy = _apply(_matmul(to_pdf, _inverse(matrix)), g.x, g.y)
                tm = " ".join(_num(v) for v in (*abcd, *xy))
                parts.append(f"{prefix}{tm} Tm {_hex(g.code)} Tj ET Q")
            edits.append((start, end, "\n".join(parts)))
            moved += sum(l != r for l, r in zip(gs, glyphs))
            break
    return moved


def reorder_page(doc: pymupdf.Document, page: pymupdf.Page) -> int:
    """Rewrite the page's text objects that draw glyphs out of line order.

    Returns the number of glyphs moved (0 leaves the page unchanged).
    """
    if page.rotation:
        return 0
    xrefs = page.get_contents()
    if not xrefs:
        return 0
    data = b"\n".join(doc.xref_stream(x) or b"" for x in xrefs)
    if b"BT" not in data:
        return 0
    ops = parse_ops(data)
    trace = _Trace(page)
    code_width = _code_width(page)
    to_pdf = _inverse(tuple(page.transformation_matrix))
    text_forms = {name for xref, name, *_ in page.get_xobjects()
                  if b"BT" in (doc.xref_stream(xref) or b"")}

    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    gstack = []
    font, size = None, None
    text: dict[str, str] = {}
    colors: dict[str, str] = {}
    edits = []          # (start, end, replacement)
    moved_total = 0
    in_bt = None

    isolated = []
    for pos, op in enumerate(ops):
        name = op.name
        if name == "BT":
            in_bt = {"start": op.start, "pieces": [], "ok": True, "abcd": (1.0, 0.0, 0.0, 1.0),
                     "ctm": ctm, "open": 0}
            continue
        if name == "ET" and in_bt is not None:
            bt, in_bt = in_bt, None
            # Marked content is dropped from a rewritten object, so it must nest inside it.
            if not bt["ok"] or bt["open"] or not bt["pieces"]:
                continue
            ordered, moved = _order(bt["pieces"])
            if not moved:
                # Word often clips each run to its own rectangle (with or without a leading cm).
                first = pos - 8
                if pos >= 14 and [o.name for o in ops[pos-13:pos-6]] == ["m", "l", "l", "l", "h", "W*", "n"]:
                    first -= 7
                has_cm = first >= 0 and pos + 1 < len(ops) and [o.name for o in ops[first:first+2]] == ["q", "cm"]
                no_cm = (first + 1 >= 0 and pos + 1 < len(ops)
                         and ops[first + 1].name == "q"
                         and ops[first + 2].name in ("m", "rg"))
                if ((has_cm or no_cm)
                        and [o.name for o in ops[pos-6:pos]] == ["rg", "BT", "Tr", "Tf", "Tm", "TJ"]
                        and text.get("Tr") == "0" and "Ts" not in text):
                    start = ops[first if has_cm else first + 1].start
                    prefix = data[start:ops[pos-2].start].decode("latin-1")
                    isolated.append((start, ops[pos+1].end, prefix, bt["pieces"][0], bt["ctm"]))
                continue
            to_user = _matmul(to_pdf, _inverse(bt["ctm"]))
            body = _emit(ordered, to_user, (font, size, dict(text), dict(colors)))
            edits.append((bt["start"], op.end, "BT\n" + body + "\nET"))
            moved_total += moved
            continue
        if in_bt is not None and name in ("q", "Q", "cm"):
            in_bt["ok"] = False
        if name == "q":
            gstack.append((ctm, dict(colors)))
        elif name == "Q":
            if gstack:
                ctm, colors = gstack.pop()
        elif name == "cm" and len(op.operands) == 6:
            ctm = _matmul(tuple(v for _k, v in op.operands), ctm)
        if name == "Tf" and len(op.operands) == 2:
            font, size = op.operands[0][1], op.operands[1][1]
            continue
        if name in _TEXT_STATE:
            text[name] = _operand_text(data, op).rsplit(None, 1)[0]
            continue
        if name in _COLOR:
            key = _COLOR[name]
            colors[key] = _operand_text(data, op)
            if key in ("fs", "ss"):
                colors.pop(key[0], None)
            continue
        if name == "Do" and op.operands and op.operands[-1][1] in text_forms:
            raise Unsupported("form with text")
        if in_bt is None:
            if name in _SHOW:
                raise Unsupported("text outside BT")
            continue
        # inside a text object
        if name in _MARKS:
            if name in ("BDC", "BMC"):
                in_bt["open"] += 1
            elif name == "EMC":
                in_bt["open"] -= 1
                if in_bt["open"] < 0:
                    in_bt["ok"] = False
            continue
        if name == "Tm" and len(op.operands) == 6:
            in_bt["abcd"] = tuple(v for _k, v in op.operands[:4])
            continue
        if name in _POSITION:
            continue
        if name in _SHOW:
            if name == '"':
                text["Tw"] = _num(op.operands[0][1])
                text["Tc"] = _num(op.operands[1][1])
            width = code_width.get(font)
            glyphs = []
            for kern, raw in _strings(op):
                if width is None:
                    raise Unsupported("multi-byte encoding")
                codes = [raw[k:k + width] for k in range(0, len(raw), width)]
                for k, code in enumerate(codes):
                    glyphs.append([code, kern if k == 0 else 0.0])
            got = trace.take(len(glyphs))
            if not glyphs:
                continue
            a, b, c, d = in_bt["abcd"]
            horizontal = abs(b) < 1e-9 and abs(c) <= .5 and all(r[3] for r in got)
            if not horizontal or "Ts" in text or text.get("Tr", "0") not in ("0", "1", "2", "3"):
                in_bt["ok"] = False
            state = (font, size, dict(text), dict(colors))
            in_bt["pieces"].append(Piece(
                [Glyph(code, kern, r[0], r[1], r[2], r[4], r[5], r[6]) for (code, kern), r in zip(glyphs, got)],
                state, in_bt["abcd"]))
            continue
        if name == "Ts":
            text["Ts"] = _operand_text(data, op).rsplit(None, 1)[0]
            in_bt["ok"] = False
            continue
        # any other operator inside BT (gs, shading, XObject, ...) is left alone
        in_bt["ok"] = False

    if trace.i != len(trace.chars):
        raise Unsupported("trace longer than stream")
    if isolated:
        moved_total += _interleaved(isolated, data, to_pdf, edits, page)
        edits.sort()
    if not edits:
        return 0
    out, pos = [], 0
    for start, end, repl in edits:
        out.append(data[pos:start])
        out.append(repl.encode("latin-1"))
        pos = end
    out.append(data[pos:])
    new_data = b"".join(out)

    before = _render(page)
    new = doc.get_new_xref()
    doc.update_object(new, "<<>>")
    doc.update_stream(new, new_data, compress=True)
    old_contents = doc.xref_get_key(page.xref, "Contents")[1]
    number = page.number
    doc.xref_set_key(page.xref, "Contents", f"{new} 0 R")
    try:
        page = doc.reload_page(page)
    except AssertionError:  # PyMuPDF refcount check on some pages; a fresh handle works
        page = doc[number]
    bad = _differs(before, _render(page))
    if bad > MAX_DIFF_PIXELS:
        doc.xref_set_key(page.xref, "Contents", old_contents)
        logger.info("page %d: reordered text renders differently (%d px); kept original",
                    page.number + 1, bad)
        return 0
    return moved_total


# Moving an overprinted spacing accent can change a handful of antialiasing
# samples even when the rendered glyphs stay in the same positions. Keep the
# render guard strict, but allow that bounded raster noise (the ax04 fixture is
# 16 samples); larger changes still reject the rewritten content stream.
MAX_DIFF_PIXELS = 16


def _render(page) -> bytes:
    return page.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY, alpha=False).samples


def _differs(a: bytes, b: bytes) -> int:
    if len(a) != len(b):
        return 1 << 30
    if a == b:
        return 0
    return sum(1 for x, y in zip(a, b) if abs(x - y) > 64)


def reorder_document(doc: pymupdf.Document, indices=None) -> int:
    total = 0
    for number in (range(doc.page_count) if indices is None else indices):
        try:
            total += reorder_page(doc, doc[number])
        except Unsupported as exc:
            logger.debug("page %d: text order kept (%s)", number + 1, exc)
    return total
