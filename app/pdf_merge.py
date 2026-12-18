"""Merge one finished chunk of translated pages into the document's PDFs.

Translation runs a few pages at a time so the reader can show each chunk as
soon as it is done. For every chunk this module, run as a subprocess (PyMuPDF
must not share documents across server threads):

1. replaces the chunk's pages in the raw engine output (raw.pdf),
2. styles only those pages (pdf_style.render),
3. replaces the same pages in the styled copy the reader shows (translated.pdf),
4. rebuilds the side-by-side bilingual.pdf, and on the last chunk also
   raw_bilingual.pdf, the fallback used when no style variant exists.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pymupdf as fitz

# Run as a script with python -I, which leaves this folder off sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdf_style import render, restore_navigation, side_by_side  # noqa: E402


def replace_pages(base, new, pages) -> None:
    for n in sorted(pages):
        i = n - 1
        base.delete_page(i)
        base.insert_pdf(new, from_page=i, to_page=i, start_at=i)


def assemble(original, chunk, base_raw, base_styled, choice, pages, out, last) -> dict:
    out = Path(out)
    # On the first chunk, untouched pages still have their original text.
    # Later chunks also need the positions of earlier translations.
    selected = None if base_raw else {n - 1 for n in pages}
    raw_file = out / "raw.pdf"
    with fitz.open(original) as src, fitz.open(chunk) as new:
        if len(new) != len(src):
            raise ValueError("譯文頁數與原稿不同")
        raw = fitz.open(base_raw) if base_raw else fitz.open(chunk)
        try:
            if base_raw:
                replace_pages(raw, new, pages)
            raw_boxes = restore_navigation(src, raw, selected=selected)
            raw.save(raw_file, garbage=3, deflate=True)
        finally:
            raw.close()
    styled_dir = out / "styled"
    styled_dir.mkdir(exist_ok=True)
    try:
        stats = render(original, raw_file, styled_dir, choice, pages, dual=False)
        styled_chunk = styled_dir / "translated.pdf"
        if not styled_chunk.is_file():
            styled_chunk = None
    except (ValueError, OSError, RuntimeError) as exc:
        stats = {"error": str(exc)[:200]}
        styled_chunk = None
    with fitz.open(original) as src:
        final = fitz.open(base_styled) if base_styled else fitz.open(raw_file)
        try:
            source = styled_chunk or (raw_file if base_styled else None)
            if source:
                with fitz.open(source) as part:
                    replace_pages(final, part, pages)
            boxes = restore_navigation(src, final, selected=selected)
            final.save(out / "translated.pdf", garbage=3, deflate=True)
            side_by_side(src, final, out / "bilingual.pdf", boxes)
        finally:
            final.close()
        if last:
            with fitz.open(raw_file) as raw:
                side_by_side(src, raw, out / "raw_bilingual.pdf", raw_boxes)
    stats["styled"] = bool(styled_chunk)
    return stats


async def assemble_files(original, chunk, base_raw, base_styled, choice, pages, out: Path, last: bool) -> dict:
    spec = out / "merge.json"
    spec.write_text(json.dumps([str(original), str(chunk), str(base_raw) if base_raw else None,
                                str(base_styled) if base_styled else None, choice, sorted(pages),
                                str(out), last]), "utf-8")
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), str(spec),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await child.communicate()
    except asyncio.CancelledError:
        if child.returncode is None:
            child.kill()
        await child.wait()
        raise
    if child.returncode:
        detail = stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise RuntimeError(f"無法把譯好的頁面合併進 PDF：{detail[0][:200]}")
    return json.loads(stdout)


if __name__ == "__main__":
    args = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    print(json.dumps(assemble(*args)))
