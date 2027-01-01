"""Preserve original PDF forms for plots and LaTeXiT diagrams."""
import re
import pymupdf as fitz



# A Type 3 glyph must declare its width (and optional bounds) first.
# Some engines wrap the whole glyph in q ... Q. Move only the leading q.
_NUM = rb'[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s+'
_WIDTH = re.compile(rb'^\s*q\s+((?:' + _NUM + rb'){2}d0|(?:' + _NUM + rb'){6}d1)(?=\s)')


def restore_type3(doc, pages):
    fonts = {font[0] for n in pages for font in doc[n-1].get_fonts()
             if font[2] == 'Type3' and font[0]}
    glyphs = set()
    for font in fonts:
        kind, value = doc.xref_get_key(font, 'CharProcs')
        if kind == 'xref':
            value = doc.xref_object(int(value.split()[0]))
        elif kind != 'dict':
            continue
        glyphs.update(int(ref) for ref in re.findall(r'/\S+\s+(\d+)\s+\d+\s+R\b', value))
    count = 0
    for ref in glyphs:
        if not 0 < ref < doc.xref_length() or not doc.xref_is_stream(ref):
            continue
        data = doc.xref_stream(ref)
        if data and data.rstrip().endswith(b' Q'):
            fixed = _WIDTH.sub(rb'\1 q', data, count=1)
            if fixed != data:
                doc.update_stream(ref, fixed)
                count += 1
    return count


def _axis(data):
    # Inspect only transforms immediately preceding text in a vector plot.
    if not data or b'BT' not in data or data.count(b' l') < 20:
        return False
    for m in re.finditer(rb'\bcm\s+BT\b', data):
        parts = data[max(0, m.start()-160):m.start()].split()[-6:]
        if len(parts) != 6:
            continue
        try:
            a, b, c, d, _, _ = map(float, parts)
        except ValueError:
            continue
        if b*c < 0 and abs(a)+abs(d) < .001*min(abs(b),abs(c)):
            return True
    return False


def restore(src, raw, pages, *, plots=False):
    """Keep a LaTeXiT diagram's native labels at their original coordinates."""
    from font_unshare import _LATEXIT, clean_latexit
    graft = None
    restored = 0
    for n in pages:
        original = src[n-1]
        forms = original.get_xobjects()
        for ref, name, parent, bbox in forms:
            if parent or not ref:
                continue
            data = src.xref_stream(ref)
            if not data:
                continue
            if plots:
                # Some PDFs wrap the plot in a single placement-only form.
                if not _axis(data) and not (len(data) < 150 and data.count(b' Do') == 1
                        and any(_axis(src.xref_stream(child)) for child, _, owner, _ in forms
                                if owner == ref and child)):
                    continue
            elif b'<latexit' not in data or not _LATEXIT.search(data):
                continue
            candidates = [r for r, key, owner, box in raw[n-1].get_xobjects()
                          if not owner and key == name and box == bbox and r]
            if len(candidates) != 1:
                continue
            target, = candidates
            if src.xref_get_key(ref, 'Matrix') != raw.xref_get_key(target, 'Matrix'):
                continue
            # Copy the form's own font/image resources with their dependencies.
            # Preserve the target page's placement and its translated caption.
            if graft is None:
                graft = fitz.mupdf.pdf_new_graft_map(fitz._as_pdf_document(raw))
            obj = fitz.mupdf.pdf_new_indirect(fitz._as_pdf_document(src), ref, 0)
            copied = fitz.mupdf.pdf_to_num(fitz.mupdf.pdf_graft_mapped_object(graft, obj))
            kind, resources = raw.xref_get_key(copied, 'Resources')
            if kind in ('xref', 'dict'):
                raw.xref_set_key(target, 'Resources', resources)
                raw.update_stream(target, clean_latexit(data))
                restored += 1
    return restored
