"""Keep spacing accent glyphs with the character they are printed over.

TeX and many equation editors print an accented symbol (a hat over beta, the
acute in "Bézier") as two glyphs: the base and a separate spacing accent
character (U+02C6 MODIFIER LETTER CIRCUMFLEX, U+00B4 ACUTE ACCENT, U+00AF
MACRON, ...) moved over it. The engine sees two unrelated characters:

* U+02C6 and U+02C7 are letters (category Lm), so the hat counts as ordinary
  text. It is sent to the translator as a stray "ˆ" and re-set in the Chinese
  font before or after its word, away from the variable it decorates.
* U+00B4, U+0060, U+00A8 ... are symbols (category Sk), so the accent alone
  becomes a one-character formula, and the base letter stays text. The result
  prints "B´ezier" with the accent beside its letter.

At the layout stage each accent that overprints a neighbouring glyph is
reported with its base as one formula box. For a base in a text font the box
covers the whole word, so a name such as "Bézier" keeps its original glyphs.
"""

from __future__ import annotations

import unicodedata

ACCENTS = set("\u02c6\u02c7\u02d8\u02d9\u02da\u02dc\u02dd\u00b4\u0060\u00a8\u00af\u00b8\u005e\u007e\u2192\u20d7")
FORMULA_SCORE = 0.6
MAX_WORD = 24


def _chars(page):
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3 or span.get("wmode", 0) != 0 or tuple(span["dir"]) != (1.0, 0.0):
            continue
        size = float(span["size"])
        if size <= 0:
            continue
        for ch in span["chars"]:
            if ch[0] < 0 or ch[0] > 0x10FFFF:
                continue
            text = chr(ch[0])
            if text.isspace():
                continue
            box = ch[3]
            out.append({"text": text, "x": ch[2][0], "y": ch[2][1], "left": box[0], "top": box[1],
                        "right": box[2], "bottom": box[3], "size": size, "font": span.get("font") or ""})
    return out


def _is_letter(ch):
    return unicodedata.category(ch["text"])[0] in ("L", "N") and ch["text"] not in ACCENTS


def _base_of(acc, chars):
    """The glyph the accent is printed over, or None.

    The accent's horizontal centre lies over the base glyph, its baseline is
    not below the base baseline and at most about one em above it.
    """
    cx = (acc["left"] + acc["right"]) / 2
    best = None
    for c in chars:
        if c is acc or c["text"] in ACCENTS:
            continue
        w = c["right"] - c["left"]
        if w <= 0.2:
            continue
        if not c["left"] - 0.15 * w <= cx <= c["right"] + 0.15 * w:
            continue
        rise = c["y"] - acc["y"]
        if not -0.25 * c["size"] <= rise <= 1.0 * c["size"]:
            continue
        # The accent should not be a character of its own on the same line:
        # it must overlap the base horizontally by most of its own width.
        overlap = min(acc["right"], c["right"]) - max(acc["left"], c["left"])
        if overlap < 0.45 * max(0.1, acc["right"] - acc["left"]) and overlap < 0.45 * w:
            continue
        d = abs(cx - (c["left"] + c["right"]) / 2)
        if best is None or d < best[0]:
            best = (d, c)
    return best[1] if best else None


def _word(base, chars):
    """Letters of the word containing `base` on its baseline (text fonts only)."""
    line = sorted((c for c in chars if abs(c["y"] - base["y"]) < 0.3 * base["size"] and c["font"] == base["font"]
                   and abs(c["size"] - base["size"]) < 0.5 and _is_letter(c)), key=lambda c: c["left"])
    if base not in line:
        return [base]
    k = line.index(base)
    lo = hi = k
    gap = 0.12 * base["size"]
    while lo > 0 and line[lo]["left"] - line[lo - 1]["right"] <= gap and hi - lo < MAX_WORD:
        lo -= 1
    while hi < len(line) - 1 and line[hi + 1]["left"] - line[hi]["right"] <= gap and hi - lo < MAX_WORD:
        hi += 1
    return line[lo:hi + 1]


def groups(page):
    chars = _chars(page)
    out = []
    for acc in chars:
        if acc["text"] not in ACCENTS:
            continue
        base = _base_of(acc, chars)
        if base is None:
            continue
        members = [acc, base]
        if base["text"].isascii() and base["text"].isalpha() and not _math_italic(base["font"]):
            members = [acc] + _word(base, chars)
        out.append(members)
    return out


def _math_italic(name):
    """Math italic fonts set each letter as its own variable: no words to keep."""
    low = name.lower()
    return "mathitalic" in low or low.startswith(("cmmi", "lmmathitalic")) or "math" in low and "ital" in low


def formula_boxes(page):
    """Layout boxes in the model's raw format (top-down points)."""
    try:
        out = []
        for members in groups(page):
            left = min(c["left"] for c in members) - 0.3
            right = max(c["right"] for c in members) + 0.3
            top = min(c["top"] for c in members) - 0.3
            bottom = max(c["bottom"] for c in members) + 0.3
            out.append((tuple((64, float(v)) for v in (left, top, right, bottom)), FORMULA_SCORE, "formula"))
        return out
    except Exception:  # never fail a page over a hint
        return []
