"""Give every page its own font objects before the PDF goes to the engine.

BabelDOC 0.7.1's parser reads a font's metrics only the first time it meets
the font object in a run. Every later page that refers to the same object gets
the font with descent 0. Character boxes are then computed from the wrong
baseline, inline formulas are split or merged with their neighbours, and in the
translated page the formula glyphs drift away from the sentence (hats, sub- and
superscripts end up in the wrong place). The app translates several pages per
engine run, so every page but the first of each run was affected.

Copying the small font dictionaries per page (the embedded font programs stay
shared) makes each page's fonts new to the parser. This copy is the engine's
input only. Its text objects are then put in reading order (text_order.py) and
short overbar strokes get a negligible slant so the engine keeps them with
their variables (overbars.py); the pages shown to the reader come from the
original file.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pymupdf

import fixes
import overbars
import text_order

logger = logging.getLogger(__name__)

_REF = re.compile(r"/([^\s/<>\[\]()]+)\s+(\d+)\s+0\s+R")
# A descendant font given by reference: the whole array is one "N 0 R".
# An inline descendant dictionary holds references of its own (Ordering,
# FontDescriptor, W) and is copied with the parent dictionary as it is.
_DESCENDANT_REF = re.compile(r"\[\s*(\d+)\s+0\s+R\s*\]")
MAX_FORM_DEPTH = 4


def _clone(doc: pymupdf.Document, xref: int) -> int:
    new = doc.get_new_xref()
    doc.update_object(new, doc.xref_object(xref, compressed=True))
    return new


def _clone_font(doc: pymupdf.Document, xref: int) -> int:
    new = _clone(doc, xref)
    kind, value = doc.xref_get_key(new, "DescendantFonts")
    if kind == "array":
        m = _DESCENDANT_REF.fullmatch(value.strip())
        if m:
            doc.xref_set_key(new, "DescendantFonts", f"[{_clone(doc, int(m.group(1)))} 0 R]")
    return new


def _resources(doc: pymupdf.Document, owner: int) -> tuple[int, str] | None:
    """Return (holder, prefix) addressing owner's own resource dictionary.

    An indirect /Resources object is copied first, so changes stay private to owner.
    """
    kind, value = doc.xref_get_key(owner, "Resources")
    if kind == "xref":
        new = _clone(doc, int(value.split()[0]))
        doc.xref_set_key(owner, "Resources", f"{new} 0 R")
        return new, ""
    if kind == "dict":
        return owner, "Resources/"
    return None


def _inherited_resources(doc: pymupdf.Document, page_xref: int) -> str | None:
    node = page_xref
    for _ in range(32):
        kind, value = doc.xref_get_key(node, "Parent")
        if kind != "xref":
            return None
        node = int(value.split()[0])
        kind, value = doc.xref_get_key(node, "Resources")
        if kind in ("xref", "dict"):
            return value
    return None


def _process_resources(doc, holder: int, prefix: str, seen: set[int], forms: set[int], depth: int) -> int:
    copies = 0
    font_holder, font_prefix = holder, prefix + "Font/"
    kind, value = doc.xref_get_key(holder, prefix + "Font")
    if kind == "xref":
        font_holder, font_prefix = _clone(doc, int(value.split()[0])), ""
        doc.xref_set_key(holder, prefix + "Font", f"{font_holder} 0 R")
        kind, value = "dict", doc.xref_object(font_holder, compressed=True)
    if kind == "dict":
        for name, ref in _REF.findall(value):
            xref = int(ref)
            if xref in seen:
                doc.xref_set_key(font_holder, font_prefix + name, f"{_clone_font(doc, xref)} 0 R")
                copies += 1
            else:
                seen.add(xref)
    if depth >= MAX_FORM_DEPTH:
        return copies
    kind, value = doc.xref_get_key(holder, prefix + "XObject")
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "dict":
        return copies
    for _name, ref in _REF.findall(value):
        form = int(ref)
        # A form drawn on several pages is one object; only private forms are handled.
        if form in forms or doc.xref_get_key(form, "Subtype")[1] != "/Form":
            continue
        forms.add(form)
        res = _resources(doc, form)
        if res:
            copies += _process_resources(doc, res[0], res[1], seen, forms, depth + 1)
    return copies


def _shared_forms(doc: pymupdf.Document) -> set[int]:
    count: dict[int, int] = {}
    for page in doc:
        kind, value = doc.xref_get_key(page.xref, "Resources/XObject")
        if kind == "xref":
            value = doc.xref_object(int(value.split()[0]), compressed=True)
        elif kind != "dict":
            continue
        for _name, ref in _REF.findall(value):
            count[int(ref)] = count.get(int(ref), 0) + 1
    return {x for x, n in count.items() if n > 1}


def _demote_numeric_math_punct(doc: pymupdf.Document, indices=None) -> int:
    """Switch math-italic decimal `.` / thousands `,` between digits to the page's plain text font.

    Some TeX math font setups (e.g. LibertineMathMI) encode numeric `.` and `,`
    in a math-classified font, causing upstream formula merging to fuse
    numbers across lines and prose (e.g. `25` + `0.021 -> 0.610`). Replacing
    only single-glyph `.`/`,` strictly sandwiched between ASCII digits with an
    existing plain text font of matching width keeps math letters/operators intact
    and preserves exact page geometry.
    """
    import formula_groups as fg
    changed = 0
    for page in (doc if indices is None else (doc[i] for i in indices)):
        if page.rotation or len(page.get_contents()) != 1:
            continue
        try:
            data = page.read_contents()
            ops = fg.order.parse_ops(data)
            runs = fg.read_runs(page, ops)
        except Exception:
            continue
        if not runs:
            continue
        # Discover plain fonts that encode literal single-byte '.' and ','.
        plain_fonts: dict[str, tuple[str, float]] = {}
        for r in runs:
            if r.math or not r.safe or r.em <= 0:
                continue
            if r.text in (".", ",") and len(r.raw) == 1 and r.text not in plain_fonts:
                if r.raw == r.text.encode("ascii"):
                    plain_fonts[r.text] = (r.font, (r.right - r.x) / r.em)
        if not plain_fonts:
            continue
        edits = []
        for idx in range(1, len(runs) - 1):
            r = runs[idx]
            if (
                not r.math
                or not r.safe
                or r.text not in plain_fonts
                or len(r.raw) != 1
                or r.em <= 0
                or ops[r.pos].name not in ("Tj", "TJ")
            ):
                continue
            p_font, p_w_em = plain_fonts[r.text]
            m_w_em = (r.right - r.x) / r.em
            if abs(p_w_em - m_w_em) > 0.15:
                continue
            pv, nx = runs[idx - 1], runs[idx + 1]
            if not (pv.text and pv.text[-1].isdigit() and nx.text and nx.text[0].isdigit()):
                continue
            # Only demote math-font ',' when it looks like a thousands separator
            # (followed by exactly 3 digits), never coordinate pairs like (0,0).
            if r.text == ",":
                nx_lead = re.match(r"(\d+)", nx.text)
                if not nx_lead or len(nx_lead.group(1)) != 3:
                    continue
                if len(nx.text) > 3 and nx.text[3].isdigit():
                    continue
            if not (abs(pv.y - r.y) < 0.2 * r.em and abs(nx.y - r.y) < 0.2 * r.em):
                continue
            if not (-0.25 * r.em <= r.x - pv.right <= 0.35 * r.em and -0.25 * r.em <= nx.x - r.right <= 0.35 * r.em):
                continue
            op = ops[r.pos]
            # Preserve exact TJ kerning displacement if present, keeping the glyph byte literal.
            if op.name == "TJ":
                items = op.operands[0][1]
                out_items = []
                replaced = False
                for kind, val in items:
                    if kind == "str" and not replaced and val == r.raw:
                        out_items.append(f"<{r.text.encode('ascii').hex()}>")
                        replaced = True
                    elif kind == "str":
                        out_items.append(f"<{val.hex()}>")
                    else:
                        out_items.append(f"{val:.6f}")
                if not replaced:
                    continue
                show_bytes = ("[" + " ".join(out_items) + "] TJ").encode()
            else:
                show_bytes = f"<{r.text.encode('ascii').hex()}> Tj".encode()
            rep = (
                f" /{p_font} {r.size:.6f} Tf ".encode()
                + show_bytes
                + f" /{r.font} {r.size:.6f} Tf ".encode()
            )
            edits.append((op.start, op.end, rep))
        if edits:
            ref, = page.get_contents()
            doc.update_stream(ref, fg._splice(data, edits))
            changed += len(edits)
    return changed


# LaTeXiT stores an editable equation as invisible, microscopic text inside
# a Form. The translation writer can turn that payload into searchable text.
# Match only this isolated text object, never ordinary OCR or visible content.
_LATEXIT = re.compile(
    rb'(?<!\S)3\s+Tr\s+q\s+(?:[-\d.]+\s+){6}cm\s+'
    rb'(?P<text>BT\s+0\.0001\s+Tc\s+0\.000001\s+0\s+0\s+0\.000001\s+0\s+0\s+Tm\s+'
    rb'/[\w.-]+\s+1\s+Tf\s+\(<latexit\s+sha1_base64="[A-Za-z0-9+/=]+">'
    rb'[A-Za-z0-9+/=\s]+</latexit>\)\s*Tj\s+ET)(?=\s+Q\b)')


def clean_latexit(data):
    return _LATEXIT.sub(lambda m: data[m.start():m.start('text')], data)


def _strip_latexit(doc, indices):
    seen = set()
    for i in indices:
        for ref, *_ in doc[i].get_xobjects():
            if not ref or ref in seen:
                continue
            seen.add(ref)
            data = doc.xref_stream(ref)
            if not data or b'<latexit' not in data:
                continue
            updated = clean_latexit(data)
            if updated != data:
                doc.update_stream(ref, updated)


def unshare_fonts(src: Path, dst: Path, reorder: bool = True, *, groups=None, indices=None, progress=None) -> tuple[int, int]:
    """Write src to dst with per-page font objects and glyphs in reading order.

    Returns (fonts copied, glyphs moved).
    """
    with pymupdf.open(src) as doc:
        pages = doc.page_count
        selected = range(pages) if indices is None else tuple(indices)

        def steps(stage):
            for i, number in enumerate(selected, 1):
                if progress:
                    progress(stage, i, len(selected))
                yield number

        seen: set[int] = set()
        forms = _shared_forms(doc)
        copies = 0
        for page in (doc if fixes.on("unshare") else ()):
            if doc.xref_get_key(page.xref, "Resources")[0] == "null":
                inherited = _inherited_resources(doc, page.xref)
                if inherited is None:
                    continue
                doc.xref_set_key(page.xref, "Resources", inherited)
            res = _resources(doc, page.xref)
            if res:
                copies += _process_resources(doc, res[0], res[1], seen, forms, 0)
        # Drop the loop's borrowed page handle: reloading pages while it is
        # alive trips PyMuPDF's reference-count assertion on the last page.
        page = None
        if fixes.on("formulagroups"):
            _strip_latexit(doc, steps("排除隱藏公式資料"))
            demoted = _demote_numeric_math_punct(doc, steps("辨識數字與標點"))
            if demoted:
                logger.info("engine input: %d math-font numeric punct glyphs switched to plain text font", demoted)
        if groups is not None and fixes.on('formulagroups'):
            import formula_restore
            groups.update(formula_restore.pack(doc, steps("整理公式")))
        bars = overbars.nudge_overbars(doc, steps("檢查公式上橫線")) if fixes.on("overbars") else 0
        moved = text_order.reorder_document(doc, steps("整理文字順序")) if reorder and fixes.on("textorder") else 0
        if bars or moved:
            logger.info("engine input: %d overbar strokes made movable, %d glyphs put in line order",
                        bars, moved)
        doc.save(dst, garbage=0, deflate=True)
    with pymupdf.open(dst) as check:
        if check.page_count != pages:
            raise ValueError("page count changed while preparing the PDF")
    return copies, moved


def engine_input(src: Path, work: Path, groups=None, *, indices=None, progress=None) -> Path:
    """Return the PDF to hand to the engine: a per-page-font copy, or src itself on failure."""
    dst = work / src.name
    try:
        work.mkdir(parents=True, exist_ok=True)
        copies, moved = unshare_fonts(src, dst, groups=groups, indices=indices, progress=progress)
        logger.info("engine input: %d font references made per page, %d glyphs put in line order",
                    copies, moved)
        return dst
    except Exception:  # the original still translates, only with the upstream font bug
        logger.exception("cannot prepare per-page fonts; using the original PDF")
        if groups is not None:
            groups.clear()
        dst.unlink(missing_ok=True)
        return src
