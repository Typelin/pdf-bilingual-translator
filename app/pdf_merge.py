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
import code_spaces  # noqa: E402
import engine_aliases  # noqa: E402
import text_order  # noqa: E402
from pdf_style import render, restore_navigation, side_by_side  # noqa: E402


def replace_pages(base, new, pages) -> None:
    for n in sorted(pages):
        i = n - 1
        base.delete_page(i)
        # Navigation is rebuilt from the source below. Copying a relative URI
        # here would turn it into a second annotation with a Launch action.
        base.insert_pdf(new, from_page=i, to_page=i, start_at=i, links=False)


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
            engine_aliases.restore(src, raw, pages)
            text_order.restore_inline_maps(raw)
            import native_figures
            native_figures.restore(src, raw, pages)
            native_figures.restore_type3(raw, pages)
            for n in pages:
                code_spaces.restore(src[n - 1], raw[n - 1])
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
                    # pdf_style may rebuild monospaced lines as separate text
                    # objects and collapse one of the leading spaces. Restore
                    # source indentation on the styled pages too; raw.pdf was
                    # already repaired above, but the reader normally gets
                    # this styled copy.
                    if styled_chunk:
                        for n in pages:
                            code_spaces.restore(src[n - 1], part[n - 1])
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


def parse_merge_result(stdout: bytes) -> dict:
    """Read the final JSON result even if native MuPDF diagnostics reached stdout."""
    text = stdout.decode("utf-8", "replace")
    candidates = [text.strip()]
    candidates += [line.strip() for line in reversed(text.splitlines()) if line.strip().startswith("{")]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    tail = text.strip().splitlines()[-1:] or [""]
    raise RuntimeError(f"無法把譯好的頁面合併進 PDF：子程序未回傳有效結果（{tail[0][:160]}）")


async def assemble_files(original, chunk, base_raw, base_styled, choice, pages, out: Path, last: bool) -> dict:
    spec = out / "merge.json"
    spec.write_text(json.dumps([str(original), str(chunk), str(base_raw) if base_raw else None,
                                str(base_styled) if base_styled else None, choice, sorted(pages),
                                str(out), last]), "utf-8")
    return await _worker(spec, "merge")


async def polish_files(mono: Path, source: Path, pages: list[int]) -> dict:
    """Postprocess this chunk in isolation before restoring formula glyphs."""
    spec = mono.parent / "polish.json"
    spec.write_text(json.dumps([str(mono), str(source), [page - 1 for page in pages]]), "utf-8")
    return await _worker(spec, "polish")


def polish(mono, source, indices):
    import fixes, reflow, text_color, text_layer
    return {name: module.fix_file(mono, source, indices=indices)
            for name, module in (("textcolor", text_color), ("reflow", reflow), ("textlayer", text_layer))
            if fixes.on(name)}


async def _worker(spec, operation):
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), str(spec), operation,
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
        message = "無法修整譯文版面" if operation == "polish" else "無法把譯好的頁面合併進 PDF"
        raise RuntimeError(f"{message}：{detail[0][:200]}")
    return parse_merge_result(stdout)


if __name__ == "__main__":
    # A damaged source font can make MuPDF print tens of thousands of diagnostics.
    # Keep stdout reserved for the single JSON result read by the parent process.
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    args = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    action = polish if sys.argv[2:] == ["polish"] else assemble
    print(json.dumps(action(*args)), flush=True)
