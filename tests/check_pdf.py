"""Offline checks on exported translation fonts. Run with one or more PDF paths."""
import argparse
import io
import re

import pymupdf as fitz
from fontTools.ttLib import TTFont


def check_pdf(path):
    with fitz.open(path) as doc:
        if doc.is_repaired or not doc.is_pdf or not len(doc):
            raise ValueError(f"Unable to read PDF cleanly: {path}")
        seen = set()
        for page in doc:
            for ref, _, kind, name, key, encoding, *_ in page.get_fonts():
                if key not in ("ZhBody", "ZhHeavy") or ref in seen:
                    continue
                seen.add(ref)
                if kind != "Type0" or encoding != "Identity-H" or not re.match(r"[A-Z]{6}\+", name):
                    raise ValueError(f"Unexpected composite font: {name}")
                cid = int(re.search(r"\d+", doc.xref_get_key(ref, "DescendantFonts")[1])[0])
                desc = int(doc.xref_get_key(cid, "FontDescriptor")[1].split()[0])
                cmap = int(doc.xref_get_key(ref, "ToUnicode")[1].split()[0])
                if (doc.xref_get_key(cid, "CIDToGIDMap")[1] != "/Identity"
                        or doc.xref_get_key(desc, "FontName")[1] != "/" + name
                        or doc.xref_get_key(cid, "BaseFont")[1] != "/" + name):
                    raise ValueError(f"Inconsistent PDF font references: {name}")
                mapping = doc.xref_stream(cmap)
                pairs = re.findall(rb"<([0-9a-fA-F]{4})>\s+<([0-9a-fA-F]+)>", mapping)
                with TTFont(io.BytesIO(doc.extract_font(ref)[3])) as font:
                    widths = doc.xref_get_key(cid, "W")[1]
                    widths = [float(v) for v in re.findall(r"[\d.]+", widths)][1:]
                    if len(widths) != len(font.getGlyphOrder()) or len(pairs) <= 1:
                        raise ValueError(f"Missing width or Unicode mapping: {name}")
                    for gid_hex, text_hex in pairs[1:]:
                        gid = int(gid_hex, 16)
                        text = bytes.fromhex(text_hex.decode()).decode("utf-16-be")
                        expected = font["hmtx"][font.getGlyphName(gid)][0] * 1000 / font["head"].unitsPerEm
                        if not text or abs(widths[gid] - expected) > .001:
                            raise ValueError(f"Invalid embedded advance: {name}, glyph {gid}")
        return len(doc), len(seen)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+")
    for filename in parser.parse_args().files:
        pages, fonts = check_pdf(filename)
        print(f"{filename}: {pages} pages, {fonts} custom translation fonts checked")
