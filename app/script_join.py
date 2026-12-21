"""Keep a text-base and its attached super/subscripts on one line.

Inline formulas are typeset as separate units. When the base of a script is a
plain-text token such as an algorithm name set in a link or a sans-serif word
("NTT" followed by a math superscript "-1"), the base is ordinary text and only
the small math run is a formula. The line layout may then fill the rest of a
line with the base and break before the script, leaving the exponent alone at
the start of the next line. The engine has no glue between a text unit and the
next formula unit.

At the layout stage the characters of such a base token and every adjacent
script run are reported as one formula box. The engine then treats the whole
`NTT^-1` as one inline formula: it is passed through with its original font,
colour and raised position, appears once in the translation text as a unit, and
cannot be split by line breaking. Ordinary word superscripts (footnote marks,
ordinals) do not use math fonts and are left alone, as are bases that already
belong to a math font.
"""

from __future__ import annotations

import re
import unicodedata

MATH_FONT = re.compile(
    r"(Math|^(CM|LM|MS|XY|MT|EU|LA|RS|STIX|EUF|EUS|TXMI|TXSY|PXMI|PXSY|RSFS|WASY|ESINT)[A-Z0-9]+|"
    r"MSTX|MSAM|MSBM|Euler|LibertinusMath|NewCM|LMRoman|Greek|Symbol)",
    re.I,
)
# Font names that are text fonts even though short names could look like math ones.
TEXT_FONT = re.compile(r"^(LMSans|LMTT|CMTT|CMSS|Calibri|Cambria(?!Math)|Arial|Times|Helvetica|Nimbus|Liberation|DejaVu|Verdana|Georgia|Tahoma|Consolas|Courier)", re.I)
SCRIPT_SIZE = 0.80     # script run at most this fraction of its base size
SCRIPT_RAISE = 0.08    # at least this many em off the base baseline
ADJ_GAP = 0.18         # horizontal touch tolerance in base-size ems
TOKEN_EXTRA = "._-\u2010\u2011"


def _is_math_font(name: str) -> bool:
    if not name:
        return False
    if TEXT_FONT.match(name):
        return False
    if "Math" in name or "math" in name:
        return True
    return MATH_FONT.match(name) is not None


def _is_word(text: str) -> bool:
    if not text or len(text) != 1:
        return False
    category = unicodedata.category(text)
    return category[0] in ("L", "N") or text in TOKEN_EXTRA


def _chars(page):
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3 or span.get("wmode", 0) != 0 or tuple(span["dir"]) != (1.0, 0.0):
            continue
        size = float(span["size"])
        if size <= 0:
            continue
        font = span.get("font") or ""
        for ch in span["chars"]:
            if ch[0] < 0 or ch[0] > 0x10FFFF:
                continue
            text = chr(ch[0])
            if text.isspace():
                out.append(None)
                continue
            box = ch[3]
            out.append({"text": text, "x": ch[2][0], "y": ch[2][1], "left": box[0], "top": box[1],
                        "right": box[2], "bottom": box[3], "size": size, "math": _is_math_font(font),
                        "cid_italic": font.startswith("CIDFont+") and bool(span.get("flags", 0) & 2)})
    return out


def _touch(left, right, limit):
    """right follows left with a small gap (negative means slight overlap)."""
    gap = right["x"] - left["right"]
    return -1.0 <= gap <= limit


def groups(page):
    """Lists of character dicts that should form one inline formula unit."""
    try:
        chars = _chars(page)
    except Exception:
        return []
    out = []
    n = len(chars)
    i = 0
    while i < n:
        ch = chars[i]
        if not ch or ch["text"].isspace():
            i += 1
            continue
        # A script run starts at a small math-font character that touches a
        # larger preceding character and sits off that character's baseline.
        prev = chars[i - 1] if i > 0 else None
        # A Word equation may have an anonymous italic CID font for both
        # the base and the script. Bind just the adjoining variable.
        if (prev and prev["cid_italic"] and ch["cid_italic"]
                and ch["size"] <= prev["size"] * SCRIPT_SIZE
                and .08 < abs(ch["y"] - prev["y"]) / prev["size"] < .48
                and _touch(prev, ch, ADJ_GAP * prev["size"]) and _is_word(prev["text"])):
            out.append([prev, ch])
        # Legacy symbol-font equality in a compact inline expression.
        if (prev and prev["cid_italic"] and ch["text"] == "\uf03d"
                and _touch(prev, ch, .36 * prev["size"])):
            j = i + 1
            while j < n and chars[j] and abs(chars[j]["y"] - ch["y"]) < .6:
                if not -.19 < (chars[j]["x"] - chars[j-1]["right"]) / ch["size"] < .28:
                    break
                if chars[j]["text"] not in "0123456789.,+-" and not chars[j]["cid_italic"]:
                    break
                j += 1
            if j > i + 1:
                out.append(chars[i-1:j])
        if not (prev and ch["math"] and ch["size"] <= prev["size"] * SCRIPT_SIZE
                and not prev["math"] and abs(ch["y"] - prev["y"]) >= SCRIPT_RAISE * prev["size"]
                and _touch(prev, ch, ADJ_GAP * prev["size"])):
            i += 1
            continue
        # Collect the whole script run on one raised/lowered baseline.
        j = i + 1
        while j < n and chars[j] is not None:
            nxt = chars[j]
            cur = chars[j - 1]
            if abs(nxt["y"] - ch["y"]) > 0.6 or abs(nxt["size"] - ch["size"]) > 0.4:
                break
            if not _touch(cur, nxt, ADJ_GAP * prev["size"]):
                break
            if not _is_math_font_cont(nxt):
                break
            j += 1
        script = chars[i:j]
        # When a math script attaches to a closing delimiter (e.g. `(x_0, y_0)^T`),
        # walk left to the matching opening delimiter so the whole expression stays atomic.
        if prev["text"] in (")", "]", "}"):
            match_open = {")": "(", "]": "[", "}": "{"}[prev["text"]]
            depth = 1
            base = [prev]
            k = i - 2
            while k >= 0 and chars[k] is not None and depth > 0:
                c = chars[k]
                if abs(c["y"] - prev["y"]) > 0.6 * prev["size"] or c["right"] - prev["left"] > 20 * prev["size"]:
                    break
                if prev["right"] - c["left"] > 14 * prev["size"]:
                    break
                if c["text"] == prev["text"]:
                    depth += 1
                elif c["text"] == match_open:
                    depth -= 1
                base.insert(0, c)
                k -= 1
            if depth == 0 and any(c["math"] for c in base):
                out.append(base + script)
                i = j
                continue
        # Walk left from the base character over the plain-text token it ends.
        base = []
        k = i - 1
        while k >= 0 and chars[k] is not None:
            c = chars[k]
            if abs(c["y"] - prev["y"]) > 0.45 or abs(c["size"] - prev["size"]) > 0.4:
                break
            if not _is_word(c["text"]):
                break
            if base and not _touch(c, base[0], ADJ_GAP * prev["size"]):
                break
            base.insert(0, c)
            k -= 1
        if base and any(not c["math"] for c in base):
            # Collect all script runs anchored to this same token (sub then sup).
            members = base + script
            out.append(members)
            # Skip the script run; the next iteration may find another tied to
            # the last base char? It would need its own base, so do not reuse.
        i = j
    return out


def _is_math_font_cont(ch) -> bool:
    # Continuation characters of a script run are math-font glyphs. Digits and
    # signs may also come from a text font at script size; accept a non-space
    # glyph that is a number or math operator in any font.
    if ch["math"]:
        return True
    return ch["text"].isdigit() or unicodedata.category(ch["text"])[0] == "S"


def _title_footnote(page, boxes, members):
    """Only detach a raised terminal star backed by a matching footnote."""
    if not boxes or len(members) < 5 or members[-1]['text'] not in ('*', '∗'):
        return False
    base, star = members[:-1], members[-1]
    word = ''.join(c['text'] for c in base)
    if not re.fullmatch(r'[A-Za-z][a-z]{3,}', word) or any(c.get('math') for c in base):
        return False
    em, y = base[-1]['size'], base[-1]['y']
    if not (.2*em < y-star['y'] < .8*em and star['size'] <= SCRIPT_SIZE*em):
        return False
    for coords, _, tag in boxes:
        if tag != 'title':
            continue
        left, top, right, bottom = (c[1] for c in coords)
        if (left < base[0]['left'] and top < star['y'] < y <= bottom
                and abs(right-star['right']) < .5*em and bottom-y < em):
            break
    else:
        return False
    for block in page.get_text('dict', flags=0)['blocks']:
        for line in block.get('lines', ()):
            if line['bbox'][1] < .72*page.rect.height:
                continue
            spans = line['spans']
            text = ''.join(s['text'] for s in spans).strip()
            if (re.match(r'[*∗]\s*[A-Za-z]', text) and len(text.split()) >= 3
                    and max(s['size'] for s in spans) < .75*em):
                return True
    return False


def formula_boxes(page, boxes=None):
    """Layout boxes in the model's raw format (top-down points)."""
    try:
        out = []
        seen = set()
        for members in groups(page):
            key = tuple(id(c) for c in members)
            if key in seen:
                continue
            seen.add(key)
            if _title_footnote(page, boxes, members):
                members = members[-1:]
            left = min(c["left"] for c in members) - 0.4
            right = max(c["right"] for c in members) + 0.4
            top = min(c["top"] for c in members) - 0.4
            bottom = max(c["bottom"] for c in members) + 0.4
            out.append((tuple((64, float(v)) for v in (left, top, right, bottom)), 0.6, "formula"))
        return out
    except Exception:
        return []
