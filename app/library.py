"""Documents on disk and the translation job queue."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import threading
import tempfile
import time
import unicodedata
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pymupdf

import batching
import font_unshare
import terms
import zh_policy
from engine_patches import FAIL_FILE_ENV
from storage import publish
from pdf_merge import assemble_files, polish_files
from pdf_style import FONTS, LAYOUT_VERSION, choices, normalize, style_files

logger = logging.getLogger(__name__)

STAGE_LABELS = {
    "Parse PDF and Create Intermediate Representation": "解析 PDF 結構",
    "DetectScannedFile": "檢查是否為掃描檔",
    "Parse Page Layout": "辨識版面",
    "Parse Table": "辨識表格",
    "Parse Paragraphs": "切分段落",
    "Parse Formulas and Styles": "辨識公式與字型樣式",
    "Automatic Term Extraction": "擷取術語表",
    "Translate Paragraphs": "翻譯段落",
    "Typesetting": "重新排版",
    "Add Fonts": "加入字型",
    "Generate drawing instructions": "產生繪製指令",
    "Subset font": "精簡字型",
    "Save PDF": "輸出 PDF",
}

SOURCE_LANGS = {
    "auto": "自動偵測",
    "en": "英文",
    "ja": "日文",
    "ko": "韓文",
    "zh-CN": "簡體中文",
    "zh-TW": "繁體中文（免翻譯）",
    "de": "德文",
    "fr": "法文",
    "es": "西班牙文",
}
TARGET_LANG = "zh-TW"

PAGE_SPEC = re.compile(r"^\s*\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*\s*$")


def short_text_pages(path: Path, pages: list[int]) -> bool:
    """Avoid false scan detection only for sparse, visible, text-only pages."""
    with pymupdf.open(path) as doc:
        for number in pages:
            page = doc[number - 1]
            # A raster image, vector outlines or a hidden OCR layer is ambiguous.
            ops = page.get_bboxlog()
            if not ops or any(kind not in ("fill-text", "stroke-text") for kind, _ in ops):
                return False
            text = page.get_text().strip()
            if len(text) > 250 or not any(ch.isalpha() for ch in text):
                return False
    return bool(pages)


def parse_pages(spec: str | None, page_count: int) -> str | None:
    """Return a normalized page spec for pdf2zh, or None for the whole file."""
    if not spec or spec.strip() in ("", "all"):
        return None
    if not PAGE_SPEC.match(spec):
        raise ValueError("頁碼格式範例：1-5,8,10-12")
    parts = []
    for chunk in spec.replace(" ", "").split(","):
        if "-" in chunk:
            a, b = (int(x) for x in chunk.split("-"))
            if a > b:
                a, b = b, a
        else:
            a = b = int(chunk)
        if a < 1 or b > page_count:
            raise ValueError(f"頁碼超出範圍，這份文件共 {page_count} 頁")
        parts.append(f"{a}-{b}" if a != b else str(a))
    return ",".join(parts)


def spec_to_set(spec: str | None, page_count: int) -> set[int]:
    if spec is None:
        return set(range(1, page_count + 1))
    pages: set[int] = set()
    for chunk in spec.split(","):
        a, _, b = chunk.partition("-")
        pages.update(range(int(a), int(b or a) + 1))
    return pages


def set_to_spec(pages: set[int], page_count: int) -> str | None:
    if pages >= set(range(1, page_count + 1)):
        return None
    out, run = [], []
    for n in sorted(pages):
        if run and n == run[-1] + 1:
            run.append(n)
            continue
        if run:
            out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
        run = [n]
    if run:
        out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
    return ",".join(out)


def passthrough_pages(result: dict[str, Any], total: int) -> set[int]:
    # Absent means none; an explicit None is the full-document page spec.
    if "passthrough_pages" not in result:
        return set()
    return spec_to_set(result["passthrough_pages"], total)


def translation_todo(requested: set[int], kept: set[int], originals: set[int]) -> list[int]:
    # A readable original-only page is not a cached translation.
    return sorted(requested - (kept - originals)) or sorted(requested)


def _toc(doc: pymupdf.Document) -> list[dict[str, Any]]:
    out = []
    for level, title, page, *_ in doc.get_toc(simple=False):
        if page >= 1:
            out.append({"level": level, "title": title.strip(), "page": page})
    return out


_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_SECTION_NO = re.compile(r"^\s*(?:(?:\d+\.)*\d+\.?|[IVXLC]+\.|[A-Z]\.)\s+")


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", unicodedata.normalize("NFKC", text).casefold())


def _lines(page: pymupdf.Page) -> list[tuple[pymupdf.Rect, list[dict[str, Any]]]]:
    out = []
    # Text-only lookups must not decode embedded figures into memory.
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if spans:
                out.append((pymupdf.Rect(line["bbox"]), spans))
    return out


def _bold(span: dict[str, Any]) -> bool:
    return bool(span["flags"] & 16) or "bold" in span["font"].casefold() or "medi" in span["font"].casefold()


def _band_text(lines, area: pymupdf.Rect, bold: bool) -> str:
    """Text of the translated page that sits in the same band as ``area``."""
    band = [(rect, spans) for rect, spans in lines
            if area.y0 - 2 <= (rect.y0 + rect.y1) / 2 <= area.y1 + 2
            and rect.x1 >= area.x0 - 2 and rect.x0 <= area.x1 + 40]
    cut = bold and any(_bold(s) for _, spans in band for s in spans)
    if cut and not any(_CJK.search(s["text"]) for _, spans in band for s in spans if _bold(s)):
        # The number keeps the bold font of the original, while the Chinese title
        # is set in a regular face (stroked later): do not stop after the number.
        cut = False
    parts = []
    for rect, spans in band:
        for s in spans:
            if cut and not _bold(s):
                break
            parts.append((round(rect.y0), rect.x0, s["text"]))
    return " ".join("".join(t for _, _, t in sorted(parts, key=lambda p: (p[0], p[1]))).replace("\xa0", " ").split())


# Number at the start of a heading line; PDFs often drop the space after the dot.
_HEAD_NO = re.compile(r"^\s*(?:((?:\d+\.)*\d+)(?:\.\s*|\s+)|([IVXLC]+)\.\s*|([A-Z])\.\s+)(?=\S)")
_NUM_ONLY = re.compile(r"^\s*((?:\d+\.)*\d+|[IVXLC]+|[A-Z])\.?\s*$")


def toc_details(original: Path, mono: Path | None, pages: set[int] | None) -> dict[str, list]:
    """Section numbers and translated titles for each outline entry.

    Each outline entry is located on the original page (title text near the
    outline target). The section number is read from that heading line, since
    outline titles often omit it. The engine keeps every paragraph at its
    original position, so the translated title is read back from the same band
    of the translated page. Entries that cannot be matched stay None.
    """
    titles: list[str | None] = []
    numbers: list[str | None] = []
    ys: list[float] = []  # heading top as a fraction of the page height (0 = top)
    cache: dict[tuple[str, int], list] = {}
    dst = pymupdf.open(mono) if mono is not None and mono.is_file() else None
    try:
        with pymupdf.open(original) as src:
            for level, title, page, dest in src.get_toc(simple=False):
                if page < 1:
                    continue
                titles.append(None)
                numbers.append(None)
                ys.append(0.0)
                key = _norm(_SECTION_NO.sub("", title.strip())) or _norm(title)
                if not key or len(key) > 160 or page > src.page_count:
                    continue
                opage = src[page - 1]
                # PyMuPDF already flips explicit GOTO targets to top-down coordinates;
                # named destinations come back in PDF user space (bottom-up).
                target = dest.get("to") if isinstance(dest, dict) else None
                y = None
                if target is not None and dest.get("kind") == pymupdf.LINK_GOTO:
                    y = target.y
                elif target is not None and dest.get("kind") == pymupdf.LINK_NAMED:
                    y = opage.rect.height - target.y
                if y is not None:
                    ys[-1] = round(min(1.0, max(0.0, y / opage.rect.height)), 4)
                if ("o", page) not in cache:
                    cache["o", page] = _lines(opage)
                lines = cache["o", page]
                best = None
                for i, (rect, spans) in enumerate(lines):
                    acc, area, j = _norm("".join(s["text"] for s in spans)), pymupdf.Rect(rect), i
                    # a long heading may wrap onto following lines
                    while (key not in acc and len(acc) >= 4 and key.startswith(re.sub(r"^[0-9]+", "", acc))
                           and len(acc) < len(key) and j + 1 < len(lines)):
                        nxt = lines[j + 1]
                        if nxt[0].y0 - area.y1 > nxt[0].height or abs(nxt[0].x0 - area.x0) > 200:
                            break
                        j += 1
                        acc += _norm("".join(s["text"] for s in nxt[1]))
                        area |= nxt[0]
                    if key in acc and len(acc) <= len(key) + 8:
                        dist = abs(area.y0 - y) if y is not None else 0.0
                        if best is None or dist < best[0]:
                            bold = all(_bold(s) for k in range(i, j + 1) for s in lines[k][1])
                            best = (dist, area, bold, i)
                if best is None or best[0] > 60:
                    continue
                _, area, bold, first = best
                ys[-1] = round(min(1.0, max(0.0, area.y0 / opage.rect.height)), 4)
                if not _SECTION_NO.match(title):
                    raw = " ".join("".join(s["text"] for s in lines[first][1]).replace("\xa0", " ").split())
                    m = _HEAD_NO.match(raw)
                    if m and _norm(raw[m.end():]):
                        numbers[-1] = next(g for g in m.groups() if g)
                    elif first > 0:
                        # number set as its own text line beside the heading
                        prev_rect, prev_spans = lines[first - 1]
                        m = _NUM_ONLY.match("".join(s["text"] for s in prev_spans))
                        if m and abs((prev_rect.y0 + prev_rect.y1) - (area.y0 + lines[first][0].y1)) < area.height:
                            numbers[-1] = m.group(1)
                if dst is None or page > dst.page_count or (pages is not None and page not in pages):
                    continue
                if ("t", page) not in cache:
                    cache["t", page] = _lines(dst[page - 1])
                text = _band_text(cache["t", page], area, bold)
                if not _SECTION_NO.match(title):
                    text = _SECTION_NO.sub("", text)
                if _CJK.search(text) and len(text) <= max(80, len(title) * 2):
                    titles[-1] = text
    finally:
        if dst is not None:
            dst.close()
    return {"titles": titles, "numbers": numbers, "ys": ys}


def _clip(text: str, limit: int = 48) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _rows(lines):
    """Join fragments set on the same baseline (e.g. a section number and its title)."""
    out = []
    for rect, spans in lines:  # keep the extraction (reading) order: columns stay separate
        if out:
            prev_rect, prev_spans = out[-1]
            if (abs((rect.y0 + rect.y1) - (prev_rect.y0 + prev_rect.y1)) < min(rect.height, prev_rect.height)
                    and 0 <= rect.x0 - prev_rect.x1 < 30):
                out[-1] = (prev_rect | rect, prev_spans + [{**spans[0], "text": " " + spans[0]["text"]}] + spans[1:])
                continue
        out.append((pymupdf.Rect(rect), list(spans)))
    return out


def page_labels(original: Path, mono: Path | None, pages: set[int] | None, limit: int = 400) -> list[dict[str, Any]]:
    """One short label per page for PDFs without an outline.

    Prefers the most prominent line on the page (larger than body text or bold),
    skipping running headers, footers and page numbers; falls back to the first
    line of body text. The translated label is read from the same band of the
    translated page.
    """
    out: list[dict[str, Any]] = []
    with pymupdf.open(original) as src:
        n = min(src.page_count, limit)
        all_lines = [_rows(_lines(src[i])) for i in range(n)]
        seen: dict[str, int] = {}
        for lines in all_lines:
            for key in {_norm("".join(s["text"] for s in spans)) for _, spans in lines}:
                seen[key] = seen.get(key, 0) + 1
        repeated = {k for k, c in seen.items() if k and c >= max(3, n // 3)}
        dst = pymupdf.open(mono) if mono and mono.is_file() else None
        try:
            for i, lines in enumerate(all_lines):
                height = src[i].rect.height
                cand = []
                for rect, spans in lines:
                    text = " ".join("".join(s["text"] for s in spans).split())
                    key = _norm(text)
                    # skip running headers/footers, page numbers and vertical side text (arXiv stamp)
                    if (len(key) < 3 or key in repeated or rect.y1 < height * 0.06 or rect.y0 > height * 0.94
                            or rect.height > rect.width):
                        continue
                    # math symbols (large sigma, integrals) must not make a formula look like a heading
                    sized = [x["size"] for x in spans if re.search(r"[A-Za-z\u3400-\u9fff]{2}", x["text"])]
                    size = max(sized) if sized else 0.0
                    cand.append((rect, spans, text, size))
                label, area, bold = "", None, False
                if cand:
                    sizes = sorted(c[3] for c in cand)
                    body = sizes[len(sizes) // 2]
                    fit = [c for c in cand if 3 <= len(_norm(c[2])) <= 120]
                    big = [c for c in fit if c[3] >= body * 1.15]
                    bold = [c for c in fit if all(_bold(s) for s in c[1]) and len(_norm(c[2])) <= 60]
                    numbered = [c for c in bold if _HEAD_NO.match(c[2])]
                    if big:
                        top = max(c[3] for c in big)
                        pick = next(c for c in big if c[3] >= top - 0.5)
                    elif numbered:
                        pick = numbered[0]
                    elif [c for c in bold if len(_norm(c[2])) >= 8]:
                        pick = next(c for c in bold if len(_norm(c[2])) >= 8)
                    else:
                        pick = next((c for c in cand if len(_norm(c[2])) >= 12), cand[0])
                    area, label, bold = pick[0], pick[2], all(_bold(s) for s in pick[1])
                zh = None
                if dst is not None and area is not None and i < dst.page_count and (pages is None or i + 1 in pages):
                    text = _band_text(_lines(dst[i]), area, bold)
                    if _CJK.search(text):
                        zh = _clip(text)
                out.append({"page": i + 1, "orig": _clip(label), "zh": zh})
        finally:
            if dst is not None:
                dst.close()
    return out


class Library:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.docs: dict[str, dict[str, Any]] = {}
        self.styling = set()
        self.warming: dict[str, asyncio.Task] = {}
        for meta_file in self.root.glob("*/meta.json"):
            try:
                meta = json.loads(meta_file.read_text("utf-8"))
            except Exception:
                logger.exception("skip unreadable %s", meta_file)
                continue
            job = meta.get("job") or {}
            if job.get("status") in ("queued", "running"):
                job.update(status="interrupted", stage="上次關閉服務時中斷，可以接續翻譯")
            self.docs[meta["id"]] = meta

    # ---- paths ---------------------------------------------------------------
    def dir(self, doc_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{12}", doc_id):
            raise KeyError(doc_id)
        return self.root / doc_id

    def path(self, doc_id: str, kind: str) -> Path:
        names = {"original": "original.pdf", "mono": "translated.pdf", "dual": "bilingual.pdf"}
        return self.dir(doc_id) / names[kind]

    def rendered_path(self, doc_id: str, kind: str) -> Path:
        base = self.path(doc_id, kind)
        result = self.get(doc_id).get("result") or {}
        variant = result.get("variant", "")
        if kind != "original" and re.fullmatch(r"style-[a-z0-9_]+", variant):
            return base.parent / variant / base.name
        return base

    # ---- translation font --------------------------------------------------
    # Every font a document has been set in stays on disk next to the current
    # one (result["font_cache"]), so switching back is a metadata swap. After a
    # switch the other installed fonts are prepared in the background.
    @staticmethod
    def _variant_ok(doc_dir: Path, entry) -> bool:
        if not isinstance(entry, dict) or entry.get("layout") != LAYOUT_VERSION:
            return False
        name = entry.get("variant", "")
        if not isinstance(name, str) or (name and not re.fullmatch(r"style-[a-z0-9_]+", name)):
            return False
        try:
            return all((doc_dir / name / f).is_file() and (doc_dir / name / f).stat().st_size > 0
                       for f in ("translated.pdf", "bilingual.pdf"))
        except OSError:
            return False

    def _cached_font(self, doc_id: str, font: str):
        result = self.get(doc_id).get("result") or {}
        entry = (result.get("font_cache") or {}).get(font)
        return entry if self._variant_ok(self.dir(doc_id), entry) else None

    def _discard_unused_style(self, doc_id: str, result: dict, entry) -> None:
        # A failed save leaves the old result authoritative, including cached files.
        if not isinstance(entry, dict) or not entry.get("variant"):
            return
        refs = (result, *(result.get("font_cache") or {}).values())
        if not any(isinstance(ref, dict) and ref.get("variant") == entry["variant"] for ref in refs):
            self._drop_variant(doc_id, entry)

    def _swap_font(self, doc_id: str, font: str, entry: dict) -> dict:
        """Make a prepared variant current; the previous one joins the cache."""
        meta = self.get(doc_id)
        result = meta["result"]
        cache = {k: v for k, v in (result.get("font_cache") or {}).items() if k != font}
        current = {"variant": result.get("variant", ""), "layout": (result.get("style_stats") or {}).get("layout"),
                   "stats": result.get("style_stats")}
        previous_font = result.get("font") or "auto"
        if previous_font != font and self._variant_ok(self.dir(doc_id), current):
            cache[previous_font] = current
        meta["result"] = {**result, "font": font, "styled_at": time.time(), "variant": entry["variant"],
                          "style_stats": entry["stats"], "font_cache": cache}
        try:
            self.save(doc_id)
        except OSError:
            meta["result"] = result
            self._discard_unused_style(doc_id, result, entry)
            raise
        for old in (current, (result.get("font_cache") or {}).get(font)):
            self._discard_unused_style(doc_id, meta["result"], old)
        return meta

    async def _render_font(self, doc_id: str, font: str) -> dict:
        meta = self.get(doc_id)
        result = meta["result"]
        variant = Path(tempfile.mkdtemp(prefix="style-", dir=self.dir(doc_id)))
        try:
            pages = result.get("pages")
            stats = await style_files(self.path(doc_id, "original"), self.path(doc_id, "mono"),
                                      variant, font, sorted(spec_to_set(pages, meta["pages"])) if pages else None)
            if font != "auto" and not stats["glyphs"]:
                raise ValueError("沒有找到能換字型的中文譯文，原檔已保留。")
        except BaseException:
            shutil.rmtree(variant, ignore_errors=True)
            raise
        changed = (variant / "translated.pdf").is_file() and (variant / "bilingual.pdf").is_file()
        if not changed:
            shutil.rmtree(variant, ignore_errors=True)
        return {"variant": variant.name if changed else "", "layout": stats.get("layout"), "stats": stats}

    def _drop_variant(self, doc_id: str, entry) -> None:
        name = (entry or {}).get("variant", "")
        if isinstance(name, str) and re.fullmatch(r"style-[a-z0-9_]+", name):
            shutil.rmtree(self.dir(doc_id) / name, ignore_errors=True)

    async def change_font(self, doc_id: str, font: str) -> dict:
        font = normalize(font)
        meta = self.get(doc_id)
        result = meta.get("result")
        if not result or not result.get("has_mono"):
            raise ValueError("請先完成翻譯")
        if font not in FONTS or not any(c["available"] and c["id"] == font for c in choices()):
            raise ValueError("此電腦尚未安裝這個字型，請改用其他字型")
        if doc_id in self.styling or (meta.get("job") or {}).get("status") in ("running", "queued"):
            raise ValueError("文件處理中，請稍後再試")
        active = {"variant": result.get("variant", ""), "layout": (result.get("style_stats") or {}).get("layout")}
        if result.get("font") == font and self._variant_ok(self.dir(doc_id), active):
            return meta
        self.styling.add(doc_id)
        try:
            # A background pass may be preparing this very font: wait for it.
            warm = self.warming.get(doc_id)
            if warm and not self._cached_font(doc_id, font):
                await asyncio.shield(warm)
            entry = self._cached_font(doc_id, font)
            if entry is None:
                version = (self.get(doc_id).get("result") or {}).get("version")
                entry = await self._render_font(doc_id, font)
                if (self.get(doc_id).get("result") or {}).get("version") != version:
                    self._drop_variant(doc_id, entry)
                    raise ValueError("譯文剛更新，請再選一次字體")
            meta = self._swap_font(doc_id, font, entry)
        finally:
            self.styling.discard(doc_id)
        self.warm_fonts(doc_id)
        return meta

    def warm_fonts(self, doc_id: str) -> None:
        """Prepare every other installed font in the background, one at a time."""
        if doc_id in self.warming:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self.warming[doc_id] = loop.create_task(self._warm(doc_id))

    async def _warm(self, doc_id: str) -> None:
        try:
            for c in choices():
                # Finish the active render, then let the requested font go first.
                # change_font restarts warm-up after publishing the selection.
                if doc_id in self.styling:
                    return
                meta = self.docs.get(doc_id)
                result = (meta or {}).get("result") or {}
                if (not result.get("has_mono") or (meta.get("job") or {}).get("status") in ("running", "queued")):
                    return
                font = c["id"]
                if not c["available"] or font == result.get("font") or self._cached_font(doc_id, font):
                    continue
                version = result.get("version")
                try:
                    entry = await self._render_font(doc_id, font)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("background font %s failed for %s", font, doc_id, exc_info=True)
                    continue
                meta = self.docs.get(doc_id)
                result = (meta or {}).get("result") or {}
                if result.get("version") != version or font == result.get("font"):
                    self._drop_variant(doc_id, entry)
                    return
                cache = dict(result.get("font_cache") or {})
                previous = cache.get(font)
                cache[font] = entry
                meta["result"] = {**result, "font_cache": cache}
                try:
                    self.save(doc_id)
                except OSError:
                    meta["result"] = result
                    self._discard_unused_style(doc_id, result, entry)
                    return
                self._discard_unused_style(doc_id, meta["result"], previous)
        finally:
            self.warming.pop(doc_id, None)

    def save(self, doc_id: str) -> None:
        with self._lock:
            meta = self.docs[doc_id]
            f = self.dir(doc_id) / "meta.json"
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
            publish(tmp, f)

    # ---- token usage ledger --------------------------------------------------
    @property
    def usage_file(self) -> Path:
        return self.root.parent / "usage.jsonl"

    def record_usage(self, meta: dict[str, Any], job: dict[str, Any], usage: dict[str, Any]) -> None:
        def part(key: str) -> int:
            return sum(int((u or {}).get(key) or 0) for u in usage.values())
        entry = {
            "job_id": job.get("usage_id"),
            "at": time.time(), "doc_id": meta["id"], "doc_name": meta.get("name", ""),
            "profile_id": job.get("profile_id"), "profile_name": job.get("profile_name"),
            "kind": job.get("profile_kind"), "model": job.get("model", ""), "pages": job.get("usage_pages", job.get("todo", job.get("pages"))),
            "prompt": part("prompt"), "completion": part("completion"),
            "cache_hit": part("cache_hit_prompt"), "total": part("total"),
            "term_total": int((usage.get("term") or {}).get("total") or 0),
        }
        with self._lock, self.usage_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def usage_report(self) -> dict[str, Any]:
        # Each row is a cumulative snapshot. Earlier releases wrote one
        # row per job, without an ID, so keep every such row independently.
        latest = {}
        with self._lock:
            lines = self.usage_file.read_text("utf-8").splitlines() if self.usage_file.exists() else []
        for index, line in enumerate(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            key = entry.get("job_id") or index
            latest.pop(key, None)
            latest[key] = entry
        entries = list(latest.values())
        # Inclusive local dates, including today. Use calendar midnights even
        # across month/year boundaries or a daylight-saving change.
        now = time.time()
        today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        starts = {
            "days7": (today - timedelta(days=6)).timestamp(),
            "days30": (today - timedelta(days=29)).timestamp(),
            "month": today.replace(day=1).timestamp(),  # older clients
            "all": 0,
        }
        keys = ("prompt", "completion", "cache_hit", "total")
        def blank() -> dict[str, int]:
            return {k: 0 for k in keys} | {"jobs": 0}
        groups: dict[str, dict[str, Any]] = {}
        totals = {scope: blank() for scope in starts}
        for e in entries:
            if not e.get("total") or e["at"] > now:
                continue
            g = groups.setdefault(f"{e.get('profile_name')}|{e.get('model')}", {
                "profile_name": e.get("profile_name"), "model": e.get("model"),
                **{scope: blank() for scope in starts}, "last_at": 0})
            g["last_at"] = max(g["last_at"], e["at"])
            for scope, start in starts.items():
                if e["at"] < start:
                    continue
                for tgt in (g[scope], totals[scope]):
                    tgt["jobs"] += 1
                    for k in keys:
                        tgt[k] += int(e.get(k) or 0)
        recent = [e for e in reversed(entries)][:20]
        return {"totals": totals, "groups": sorted(groups.values(), key=lambda g: -g["last_at"]),
                "recent": recent, "month_label": f"{today.year} 年 {today.month} 月"}

    # ---- documents -----------------------------------------------------------
    def add(self, filename: str, src: Path) -> dict[str, Any]:
        # Validate the temporary upload before creating a library entry. On
        # Windows a failed open can keep the file locked via its traceback.
        error = None
        try:
            with pymupdf.open(src) as doc:
                if doc.needs_pass:
                    raise ValueError("這份 PDF 有密碼保護，請先解除密碼再匯入")
                pages = doc.page_count
                toc = _toc(doc)
                title = (doc.metadata or {}).get("title") or ""
        except ValueError as exc:
            error = str(exc)
        except Exception as exc:
            error = f"無法讀取這個檔案，可能不是有效的 PDF（{exc.__class__.__name__}）"
        if error is not None:
            raise ValueError(error)
        doc_id = uuid.uuid4().hex[:12]
        d = self.dir(doc_id)
        stem = Path(filename).stem or "未命名文件"
        meta = {
            "id": doc_id,
            "filename": filename,
            "name": stem,
            "pdf_title": title.strip(),
            "pages": pages,
            "size": src.stat().st_size,
            "added_at": time.time(),
            "toc": toc,
            "job": None,
            "result": None,
        }
        d.mkdir(parents=True)
        try:
            shutil.move(str(src), d / "original.pdf")
            with self._lock:
                self.docs[doc_id] = meta
                try:
                    self.save(doc_id)
                except Exception:
                    self.docs.pop(doc_id, None)
                    raise
        except Exception:
            shutil.rmtree(d)
            raise
        return meta

    def toc_details(self, doc_id: str) -> dict[str, list]:
        """Section numbers and translated titles, cached against the engine output."""
        meta = self.get(doc_id)
        if not meta.get("toc"):
            return {"titles": [], "numbers": [], "ys": []}
        result = meta.get("result") or {}
        mono = self.path(doc_id, "mono")
        has = bool(result.get("has_mono")) and mono.is_file()
        st = mono.stat() if has else None
        key = f"v4:{st.st_mtime_ns}:{st.st_size}:{result.get('pages') or ''}" if st else "v4:orig"
        cached = meta.get("toc_extra") or {}
        if cached.get("key") == key:
            return cached["data"]
        pages = spec_to_set(result["pages"], meta["pages"]) if has and result.get("pages") else None
        try:
            data = toc_details(self.path(doc_id, "original"), mono if has else None, pages)
        except Exception:
            logger.exception("TOC details failed for %s", doc_id)
            return {"titles": [], "numbers": [], "ys": []}
        with self._lock:
            meta["toc_extra"] = {"key": key, "data": data}
            try:
                self.save(doc_id)
            except OSError:
                pass
        return data

    def page_index(self, doc_id: str) -> list[dict[str, Any]]:
        """Per-page labels for documents without an outline, cached like the TOC."""
        meta = self.get(doc_id)
        if meta.get("toc"):
            return []
        result = meta.get("result") or {}
        mono = self.path(doc_id, "mono")
        has = bool(result.get("has_mono")) and mono.is_file()
        st = mono.stat() if has else None
        key = f"{st.st_mtime_ns}:{st.st_size}:{result.get('pages') or ''}" if st else "orig"
        key = "v4:" + key
        cached = meta.get("page_index") or {}
        if cached.get("key") == key:
            return cached.get("pages") or []
        pages = spec_to_set(result["pages"], meta["pages"]) if has and result.get("pages") else None
        try:
            labels = page_labels(self.path(doc_id, "original"), mono if has else None, pages)
        except Exception:
            logger.exception("page index failed for %s", doc_id)
            return []
        with self._lock:
            meta["page_index"] = {"key": key, "pages": labels}
            try:
                self.save(doc_id)
            except OSError:
                pass
        return labels

    def get(self, doc_id: str) -> dict[str, Any]:
        with self._lock:
            return self.docs[doc_id]

    def summary(self, meta: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in meta.items() if k != "toc"} | {"toc_count": len(meta.get("toc") or [])}

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            docs = sorted(self.docs.values(), key=lambda m: m["added_at"], reverse=True)
            return [self.summary(m) for m in docs]

    def delete(self, doc_id: str) -> None:
        if doc_id in self.styling:
            raise ValueError("正在套用字型，請稍後再試")
        warm = self.warming.pop(doc_id, None)
        if warm:
            warm.cancel()  # its child process is killed; leftovers go with the folder
        with self._lock:
            self.docs.pop(doc_id, None)
        shutil.rmtree(self.dir(doc_id), ignore_errors=True)


def _chunk_progress(start, before, weight, fraction):
    """Reserve 100% for publication, even after rounding to whole percentages."""
    fraction = min(1.0, max(0.0, fraction))
    return min(99.0, round(start + (100.0 - start) * (before + weight * fraction), 1))


class JobManager:
    """Runs one translation at a time; the rest wait in a FIFO queue."""

    def __init__(self, library: Library, build_settings, engine_ready: asyncio.Event, preflight, term_service=None):
        self.library = library
        self.term_service = term_service
        self.build_settings = build_settings
        self.preflight = preflight
        self.engine_ready = engine_ready
        self.queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()
        self.current: tuple[str, asyncio.Task] | None = None
        self.worker: asyncio.Task | None = None

    def start(self) -> None:
        self.worker = asyncio.create_task(self._run())

    def _set_job(self, doc_id: str, **fields) -> None:
        meta = self.library.get(doc_id)
        if meta.get("job") is None:
            meta["job"] = {}
        meta["job"].update(fields)  # in place: _translate keeps a reference to this dict
        self.library.save(doc_id)

    def submit(self, doc_id: str, pages: str | None, profile: dict, lang_in: str,
               ignore_cache: bool = False, requested: str | None = None, *, preserve_other_pages: bool = False) -> None:
        meta = self.library.get(doc_id)
        if doc_id in self.library.styling:
            raise ValueError("正在套用字型，請稍後再試")
        if meta.get("job") and meta["job"].get("status") in ("queued", "running"):
            raise ValueError("這份文件正在翻譯中")
        previous = meta.get("job")
        meta["job"] = {
            "status": "queued",
            "progress": 0.0,
            "stage": "排隊中" if self.current else "準備中",
            "pages": pages,
            "requested": requested if requested is not None else pages,
            "lang_in": lang_in,
            "ignore_cache": ignore_cache,
            "preserve_other_pages": preserve_other_pages,
            "profile_id": profile["id"],
            "profile_name": profile["name"],
            "profile_kind": profile.get("kind"),
            "model": profile.get("model") or profile.get("engine") or "",
            "started_at": None,
            "error": None,
        }
        try:
            self.library.save(doc_id)
        except OSError as exc:
            meta["job"] = previous
            raise ValueError("無法儲存任務，請確認資料夾可寫入，再重新提交。") from exc
        # A document may be cancelled and re-submitted before its old turn.
        self.queue.put_nowait((doc_id, meta["job"]))

    def cancel(self, doc_id: str) -> None:
        meta = self.library.get(doc_id)
        job = meta.get("job") or {}
        if job.get("status") == "queued":
            self._set_job(doc_id, status="cancelled", stage="已取消")
        elif self.current and self.current[0] == doc_id:
            self.current[1].cancel()

    async def _run(self) -> None:
        while True:
            doc_id, queued = await self.queue.get()
            if self.library.docs.get(doc_id, {}).get("job") is not queued or queued["status"] != "queued":
                self.queue.task_done()
                continue
            queued.update(status="running", stage="準備中")
            task = asyncio.create_task(self._translate(doc_id))
            self.current = (doc_id, task)
            try:
                await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise  # the worker itself is shutting down
                queued.update(status="cancelled", stage="已取消，翻好的頁面已保留，接續翻譯只補剩下的頁")
            except Exception as exc:  # noqa: BLE001
                logger.exception("translation failed")
                message = "檔案無法寫入，請關閉使用中的 PDF 並確認資料夾權限。" if isinstance(exc, PermissionError) else str(exc)[:600]
                queued.update(status="error", stage="翻譯失敗", error=message)
            finally:
                self.current = None
                self.queue.task_done()
                if queued["status"] in ("cancelled", "error"):
                    try:
                        self.library.save(doc_id)
                    except OSError:
                        logger.exception("cannot persist failed job %s", doc_id)

    @staticmethod
    async def _prepare_input(original, work, plans, indices, job):
        # A cancelled to_thread call keeps running. Stop between pages and
        # close the file before another job can reuse this document's folder.
        stop = threading.Event()
        loop = asyncio.get_running_loop()

        def report(stage, current, count):
            if stop.is_set():
                raise asyncio.CancelledError
            loop.call_soon_threadsafe(job.update, {"stage": f"準備文件：{stage}（{current}/{count}）"})

        task = asyncio.create_task(asyncio.to_thread(
            font_unshare.engine_input, original, work, plans, indices=indices, progress=report))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            stop.set()
            await asyncio.gather(task, return_exceptions=True)
            raise

    # ---- one job: glossary once, then pages a few at a time ------------------
    async def _translate(self, doc_id: str) -> None:
        meta = self.library.get(doc_id)
        job = meta["job"]
        # A background font pass reads translated.pdf, which this job replaces.
        warm = self.library.warming.get(doc_id)
        if warm:
            warm.cancel()
            await asyncio.gather(warm, return_exceptions=True)
        total = meta["pages"]
        doc_dir = self.library.dir(doc_id)
        original = self.library.path(doc_id, "original")
        mono_path = self.library.path(doc_id, "mono")
        requested = spec_to_set(job.get("requested"), total)
        preserve = job.get("preserve_other_pages", False)
        prev = meta.get("result") or {}
        if preserve and not (prev.get("has_mono") and mono_path.is_file()
                             and prev.get("model") == job["model"] and prev.get("profile_id") == job["profile_id"]
                             and prev.get("lang_in", "en") == job["lang_in"]):
            raise ValueError("無法保留其他頁，請重新確認舊譯本與翻譯設定。")
        zh_mode, engine_lang_in = await asyncio.to_thread(
            zh_policy.resolve_lang, job["lang_in"], original, sorted(requested))
        if zh_mode == "passthrough":
            prev = meta.get("result") or {}
            keep = preserve or bool(not job.get("ignore_cache") and prev.get("has_mono") and mono_path.is_file())
            kept = spec_to_set(prev.get("pages"), total) if keep else set()
            chunk = sorted(requested)
            target = kept | requested
            job.update(pages=set_to_spec(target, total), todo=set_to_spec(set(chunk), total),
                       done_pages="", stage="偵測為繁體中文，正在建立閱讀檔（不消耗 token）",
                       started_at=time.time(), progress=10.0)
            out_dir = doc_dir / "out"
            shutil.rmtree(out_dir, ignore_errors=True)
            out_dir.mkdir()
            try:
                copy_mono = out_dir / "passthrough.pdf"
                shutil.copy2(original, copy_mono)
                state = {"keep": keep, "done": set(), "variant_dirs": []}
                await self._merge(doc_id, meta, job, chunk, copy_mono, state, prev, {}, last=True)
                # Preserve prior translation provenance when keeping existing translated pages.
                if keep and prev.get("has_mono"):
                    for k in ("profile_id", "profile_name", "model", "lang_in", "token_usage"):
                        if k in prev:
                            meta["result"][k] = prev[k]
                    meta["result"]["mode"] = "passthrough_partial"
                else:
                    meta["result"]["mode"] = "passthrough"
                meta["result"]["detected_lang"] = "zh-TW"
                originals = passthrough_pages(prev, total) if keep else set()
                meta["result"]["passthrough_pages"] = set_to_spec(originals | requested, total)
                job.update(status="done", progress=100.0, stage="偵測為繁體中文，已直接保留原文（0 token）")
                self.library.save(doc_id)
                return
            finally:
                shutil.rmtree(out_dir, ignore_errors=True)

        if not self.engine_ready.is_set():
            self._set_job(doc_id, status="running", stage="第一次使用，正在下載版面模型與字型")
            await self.engine_ready.wait()
        self._set_job(doc_id, status="running", stage="確認翻譯服務可以使用", started_at=time.time(), progress=0.0)
        problem = await asyncio.to_thread(self.preflight, job["profile_id"])
        if problem:
            raise RuntimeError(problem)

        prev = meta.get("result") or {}
        # Same service and language, cache allowed: keep earlier pages, translate only the rest.
        keep = preserve or bool(not job.get("ignore_cache") and prev.get("has_mono") and mono_path.is_file()
                    and prev.get("model") == job["model"]
                    and prev.get("profile_id") == job["profile_id"] and prev.get("lang_in", "en") == job["lang_in"])
        kept = spec_to_set(prev.get("pages"), total) if keep else set()
        todo = sorted(requested) if preserve else translation_todo(requested, kept, passthrough_pages(prev, total) if keep else set())
        target = kept | requested
        job.update(pages=set_to_spec(target, total), todo=set_to_spec(set(todo), total), done_pages="")

        out_dir = doc_dir / "out"
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir()
        fail_file = out_dir / "fatal.txt"
        # Read inside the translation subprocess (spawn copies os.environ).
        os.environ[FAIL_FILE_ENV] = str(fail_file)
        consistency = out_dir / "consistency.jsonl"
        os.environ[batching.CONSISTENCY_ENV] = str(consistency)
        os.environ[batching.MODE_ENV] = zh_mode if zh_mode in ("zh-mixed", "zh-hans") else ""
        title = meta.get("paper_title")
        if title is None:
            title = await asyncio.to_thread(terms.paper_title, original) or meta.get("pdf_title") or ""
            meta["paper_title"] = title
        os.environ[batching.TITLE_ENV] = title

        usage: dict[str, dict[str, int]] = {}
        job["usage_id"] = uuid.uuid4().hex
        recorded = 0

        def checkpoint():
            nonlocal recorded
            amount = sum((v or {}).get("total", 0) for v in usage.values())
            if amount > recorded:
                try:
                    self.library.record_usage(meta, job, usage)
                    recorded = amount
                except OSError:
                    logger.exception("cannot record token usage for %s", doc_id)

        state = {"keep": keep, "done": set(), "variant_dirs": []}
        import word_boundaries, engine_aliases
        try:
            os.environ.pop(word_boundaries.ENV, None)
            os.environ.pop(word_boundaries.ENV_UNDERSCORES, None)
            if engine_lang_in == 'en':
                try:
                    gaps = await asyncio.to_thread(word_boundaries.collect, original, todo)
                    if gaps:
                        os.environ[word_boundaries.ENV] = gaps
                except (RuntimeError, ValueError, OSError, IndexError, TypeError):
                    logger.debug('skipping source word boundary hints', exc_info=True)
                try:
                    us_pairs = await asyncio.to_thread(word_boundaries.collect_underscore_pairs, original, todo)
                    os.environ[word_boundaries.ENV_UNDERSCORES] = us_pairs
                except (RuntimeError, ValueError, OSError, IndexError, TypeError):
                    logger.debug('skipping source underscore hints', exc_info=True)
            glossary_csv = await self._glossary(doc_id, job, todo if preserve else sorted(target), title, usage, engine_lang_in)
            checkpoint()
            # The engine only reads font metrics correctly on the first page that
            # uses a font object (font_unshare.py); give each page its own.
            self._set_job(doc_id, stage="準備文件")
            formula_plans = {}
            engine_pdf = await self._prepare_input(
                original, out_dir / "input", formula_plans, [n - 1 for n in todo], job)
            plan, i, size = [], 0, 2
            while i < len(todo):
                plan.append(todo[i:i + size])
                i += size
                size = min(size * 2, 16)
            start = float(job.get("progress") or 0.0)
            for k, chunk in enumerate(plan):
                label = set_to_spec(set(chunk), total) or "全部"
                before = len(state["done"]) / len(todo)
                weight = len(chunk) / len(todo)
                chunk_dir = out_dir / f"part{k}"
                chunk_dir.mkdir()
                os.environ[engine_aliases.ENV] = str(chunk_dir)
                if engine_lang_in == 'en':
                    try:
                        await asyncio.to_thread(word_boundaries.write_sentence_source, original, chunk, chunk_dir)
                    except (RuntimeError, ValueError, OSError, IndexError, TypeError):
                        logger.debug("skipping sentence spacing hints", exc_info=True)
                settings = self.build_settings(job["profile_id"], chunk_dir, set_to_spec(set(chunk), total), engine_lang_in)
                if await asyncio.to_thread(short_text_pages, original, chunk):
                    settings.pdf.skip_scanned_detection = True
                settings.translation.ignore_cache = bool(job.get("ignore_cache"))
                settings.translation.no_auto_extract_glossary = True
                if glossary_csv:
                    settings.translation.glossaries = str(glossary_csv)
                self._set_job(doc_id, stage=f"翻譯第 {label} 頁：準備中", progress=_chunk_progress(start, before, weight, 0))

                def progress(frac: float, stage: str) -> None:
                    job.update(progress=_chunk_progress(start, before, weight, .9 * min(1., frac)),
                               stage=f"翻譯第 {label} 頁：{stage}")

                mono, chunk_usage = await self._engine(doc_id, settings, engine_pdf, fail_file, progress)
                _add_usage(usage, chunk_usage)
                job["usage_pages"] = set_to_spec(state["done"] | set(chunk), total)
                checkpoint()
                job.update(stage=f"修整第 {label} 頁的文字與版面", progress=_chunk_progress(start, before, weight, .90))
                await polish_files(mono, engine_pdf, chunk)
                if formula_plans:
                    import formula_restore
                    mono = await asyncio.to_thread(formula_restore.restore_file, mono, original, formula_plans, chunk)
                job.update(stage=f"把第 {label} 頁加入譯文", progress=_chunk_progress(start, before, weight, .97))
                await self._merge(doc_id, meta, job, chunk, mono, state, prev, usage, last=k == len(plan) - 1)
                shutil.rmtree(chunk_dir, ignore_errors=True)
            if meta.get("result"):
                meta["result"]["consistency"] = _consistency(consistency)
            job.update(status="done", progress=100.0, stage="完成" + ("，" + job["glossary_note"] if job.get("glossary_note") else ""))
            self.library.save(doc_id)
            # Short documents get every font ready right away; long ones after
            # the reader first switches font.
            if meta["pages"] <= 80:
                self.library.warm_fonts(doc_id)
        finally:
            os.environ.pop(engine_aliases.ENV, None)
            os.environ.pop(word_boundaries.ENV, None)
            os.environ.pop(word_boundaries.ENV_UNDERSCORES, None)
            os.environ.pop(batching.MODE_ENV, None)
            checkpoint()
            current = (meta.get("result") or {}).get("variant", "")
            for d in doc_dir.glob("style-*"):
                if d.name != current and d.is_dir() and d in state["variant_dirs"]:
                    shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(out_dir, ignore_errors=True)

    async def _glossary(self, doc_id, job, pages, title, usage, lang_in: str | None = None) -> Path | None:
        """Build or extend the document glossary with a few large requests."""
        service = self.term_service(job["profile_id"]) if self.term_service else None
        if service is None:
            return None
        lang = lang_in or job["lang_in"]
        if lang == "zh-CN":
            return None
        path = terms.store_path(self.library.dir(doc_id), job["profile_id"], lang, job["model"])
        seen, entries, _ = terms.load(path)
        if job.get("ignore_cache") and not job.get("preserve_other_pages"):
            seen, entries = set(), {}
        new = [n for n in pages if n not in seen]
        csv_path = path.with_suffix(".csv")
        if not new:
            return csv_path if entries and csv_path.is_file() else None
        self._set_job(doc_id, stage="建立整份文件的術語表", progress=1.0)

        def on_progress(i: int, n: int) -> None:
            stage = f"建立術語表（已完成 {i}/{n} 批，最多等 90 秒）" if n else "正在統一有不同譯法的術語"
            job.update(stage=stage, progress=round(1.0 + 4.0 * i / n, 1) if n else 5.0)

        try:
            async with asyncio.timeout(terms.GLOSSARY_TIMEOUT):
                texts = await asyncio.to_thread(terms.page_texts, self.library.path(doc_id, "original"), new)
                merged = await terms.build(service, texts, title, lang, entries, on_progress)
                csv_path = terms.save(path, seen | set(new), merged, title)
        except (TimeoutError, RuntimeError, ValueError, KeyError, TypeError, IndexError, AttributeError, OSError) as exc:
            # Never catch CancelledError. A user cancellation must not start translation.
            job["glossary_note"] = "術語表逾時，已略過" if isinstance(exc, TimeoutError) else "無法建立術語表，已略過"
            logger.warning("glossary skipped (%s, %d requests)", type(exc).__name__, service.requests)
            return csv_path if entries and csv_path.is_file() else None
        finally:
            if service.usage["total"]:
                _add_usage(usage, {"term": service.usage})
        job["glossary_terms"] = len(merged)
        return csv_path if merged else None

    async def _engine(self, doc_id, settings, original, fail_file: Path, progress):
        from pdf2zh_next.high_level import do_translate_async_stream

        async def run():
            last_save = 0.0
            async for event in do_translate_async_stream(settings, original):
                etype = event.get("type")
                if etype in ("progress_start", "progress_update", "progress_end"):
                    stage = STAGE_LABELS.get(event.get("stage", ""), event.get("stage", ""))
                    cur, total = event.get("stage_current", 0), event.get("stage_total", 0)
                    progress(min(float(event.get("overall_progress", 0)) / 100.0, 1.0),
                             stage + (f"（{cur}/{total}）" if total and total > 1 else ""))
                    now = time.monotonic()
                    if now - last_save > 1.5:
                        self.library.save(doc_id)
                        last_save = now
                elif etype == "error":
                    raise RuntimeError(event.get("error") or "翻譯引擎回報錯誤")
                elif etype == "finish":
                    if fail_file.exists():
                        raise RuntimeError(fail_file.read_text("utf-8"))
                    result = event["translate_result"]
                    mono = getattr(result, "mono_pdf_path", None)
                    if not (mono and Path(mono).is_file()):
                        raise RuntimeError("翻譯引擎沒有產生譯文 PDF")
                    return Path(mono), event.get("token_usage") or {}
            raise RuntimeError("翻譯引擎沒有回傳結果就結束了")

        stream = asyncio.create_task(run())
        try:
            # Watch for a fatal error reported by the subprocess. Stopping through
            # cancellation lets pdf2zh shut the subprocess down cleanly.
            while not stream.done():
                await asyncio.wait({stream}, timeout=0.5)
                if fail_file.exists() and not stream.done():
                    stream.cancel()
                    try:
                        await stream
                    except BaseException:
                        pass
                    raise RuntimeError(fail_file.read_text("utf-8"))
            return stream.result()
        except asyncio.CancelledError:
            stream.cancel()
            try:
                await stream
            except BaseException:
                pass
            raise
        except Exception as exc:
            if fail_file.exists():  # the clearest explanation wins
                raise RuntimeError(fail_file.read_text("utf-8")) from None
            if isinstance(exc, RuntimeError):
                raise
            logger.exception("translation engine error")
            raise RuntimeError(f"翻譯引擎發生錯誤（{exc.__class__.__name__}），詳細內容已寫入記錄檔。") from None

    async def _merge(self, doc_id, meta, job, chunk, mono: Path, state, prev, usage, last: bool) -> None:
        """Put one finished chunk into translated.pdf / bilingual.pdf and publish it."""
        doc_dir = self.library.dir(doc_id)
        mono_path = self.library.path(doc_id, "mono")
        base_raw = mono_path if state["keep"] and mono_path.is_file() else None
        base_styled = self.library.rendered_path(doc_id, "mono") if base_raw else None
        choice = normalize(prev.get("font") or "auto")
        merge_dir = mono.parent / "merged"
        merge_dir.mkdir(exist_ok=True)
        stats = await assemble_files(self.library.path(doc_id, "original"), mono, base_raw, base_styled,
                                     choice, chunk, merge_dir, last)
        variant = Path(tempfile.mkdtemp(prefix="style-", dir=doc_dir))
        state["variant_dirs"].append(variant)
        publish(merge_dir / "translated.pdf", variant / "translated.pdf")
        publish(merge_dir / "bilingual.pdf", variant / "bilingual.pdf")
        publish(merge_dir / "raw.pdf", mono_path)
        if last:
            publish(merge_dir / "raw_bilingual.pdf", self.library.path(doc_id, "dual"))
        total = meta["pages"]
        old = (meta.get("result") or {}).get("variant", "")
        stale = list(((meta.get("result") or {}).get("font_cache") or {}).values())
        kept = spec_to_set((meta.get("result") or {}).get("pages"), total) if state["keep"] else set()
        originals = passthrough_pages(meta.get("result") or {}, total) & kept
        originals.difference_update(chunk)
        state["done"] |= set(chunk)
        state["keep"] = True
        now = time.time()
        meta["result"] = {
            "finished_at": now,
            "version": now,
            "font": choice, "style_stats": stats, "variant": variant.name,
            "pages": set_to_spec(kept | set(chunk), total),
            "lang_in": job["lang_in"],
            "profile_id": job["profile_id"],
            "profile_name": job["profile_name"],
            "model": job["model"],
            "has_mono": True,
            "has_dual": True,
            "token_usage": {k: dict(v) for k, v in usage.items()},
            "seconds": round(now - (job.get("started_at") or now), 1),
        }
        if originals:
            meta["result"]["passthrough_pages"] = set_to_spec(originals, total)
            meta["result"]["mode"] = "passthrough_partial"
        job["done_pages"] = set_to_spec(state["done"], total)
        if job.get("ignore_cache"):
            # Existing translations do not indicate which pages were replaced
            # by this job. Persist the remaining selection with each checkpoint.
            remaining = spec_to_set(job["requested"], total) - state["done"]
            job["remaining_pages"] = set_to_spec(remaining, total)
        self.library.save(doc_id)
        if re.fullmatch(r"style-[a-z0-9_]+", old):
            shutil.rmtree(doc_dir / old, ignore_errors=True)
        for entry in stale:
            self.library._drop_variant(doc_id, entry)


def _add_usage(total: dict, part: dict) -> None:
    for name, u in (part or {}).items():
        if not u:
            continue
        acc = total.setdefault(name, {"total": 0, "prompt": 0, "completion": 0, "cache_hit_prompt": 0})
        for k in acc:
            acc[k] += int(u.get(k) or 0)


def _consistency(path: Path) -> dict:
    """Glossary terms the translation did not use, counted locally (no extra requests)."""
    counts: dict[str, int] = {}
    try:
        for line in path.read_text("utf-8").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            key = f"{d.get('src')} → {d.get('tgt')}"
            counts[key] = counts.get(key, 0) + 1
    except OSError:
        pass
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:20]
    return {"misses": sum(counts.values()), "terms": [{"term": k, "count": v} for k, v in top]}
