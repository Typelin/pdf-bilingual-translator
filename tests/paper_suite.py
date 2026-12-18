"""Translate a folder of papers through the running app and check layout fidelity.

python paper_suite.py <app_url> <papers_dir> <review_dir> <data_dir> [pages] [profile_json]

Per translated page it compares original vs translated:
  * embedded images      (figures must survive)
  * vector drawing ops   (table rules, plots, diagrams must survive)
  * leftover English     (long Latin-only lines that should have been translated)
  * CJK share of text    (did translation actually land on the page)
and renders original | translated side by side into review_dir for visual inspection.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import httpx
import pymupdf

sys.stdout.reconfigure(encoding="utf-8")
APP, PAPERS, REVIEW, DATA = sys.argv[1].rstrip("/"), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
PAGES = sys.argv[5] if len(sys.argv) > 5 else "1-6"
PROFILE = json.loads(sys.argv[6]) if len(sys.argv) > 6 else {"kind": "free", "engine": "google"}
if PROFILE.get("kind") == "api":
    PROFILE["api_key"] = Path(os.environ["PDF_TEST_KEY_FILE"]).read_text("utf-8").strip()
REVIEW.mkdir(parents=True, exist_ok=True)
c = httpx.Client(base_url=APP, timeout=300)

CJK = re.compile(r"[一-鿿]")
LATIN_LINE = re.compile(r"^[A-Za-z][A-Za-z ,.;:'()\-]{60,}$")


def page_stats(page: pymupdf.Page) -> dict:
    text = page.get_text()
    lines = [ln.strip() for ln in text.splitlines()]
    letters = sum(ch.isalpha() for ch in text)
    return {
        "images": len(page.get_images(full=True)),
        "drawings": len(page.get_drawings()),
        "cjk": len(CJK.findall(text)) / max(1, letters),
        "latin_lines": [ln for ln in lines if LATIN_LINE.match(ln) and not CJK.search(ln)],
    }


def wait(doc_id: str, timeout: float = 1800) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        meta = c.get(f"/api/docs/{doc_id}").json()
        if (meta.get("job") or {}).get("status") in ("done", "error", "cancelled"):
            return meta
        time.sleep(2)
    return c.get(f"/api/docs/{doc_id}").json()


if Path(c.get("/api/state").raise_for_status().json()["data_dir"]).resolve() != DATA.resolve():
    raise RuntimeError("測試資料夾與服務不符")
profile = c.post("/api/profiles", json={**PROFILE, "activate": True}).raise_for_status().json()
c.post("/api/setup/done")
rows = []
for pdf in sorted(PAPERS.glob("*.pdf")):
    doc = c.post("/api/docs", files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")}).json()
    if "id" not in doc:
        print(f"[匯入失敗] {pdf.name}: {doc}", flush=True)
        continue
    t0 = time.time()
    a, _, b = PAGES.partition("-")
    last = min(int(b or a), doc["pages"])
    if int(a) > last:
        rows.append({"paper": pdf.stem, "status": "error", "error": "起始頁超出範圍"})
        continue
    pages = f"{a}-{last}"
    response = c.post(f"/api/docs/{doc['id']}/translate", json={"pages": pages, "profile_id": profile["id"]})
    if not response.is_success:
        print(f"[提交失敗] {pdf.name} HTTP {response.status_code}", flush=True)
        rows.append({"paper": pdf.stem, "status": "error", "error": response.text[:200]})
        continue
    meta = wait(doc["id"])
    job = meta.get("job") or {}
    secs = round(time.time() - t0, 1)
    if job.get("status") != "done":
        print(f"[失敗] {pdf.name} {job.get('status')} {job.get('error')}", flush=True)
        rows.append({"paper": pdf.stem, "status": job.get("status"), "error": job.get("error")})
        continue
    folder = DATA / "library" / doc["id"]
    orig, mono, dual = (pymupdf.open(folder / n) for n in ("original.pdf", "translated.pdf", "bilingual.pdf"))
    page_range = range(int(a), last + 1)
    issues = []
    for n in page_range:
        so, sm = page_stats(orig[n - 1]), page_stats(mono[n - 1])
        if sm["images"] < so["images"]:
            issues.append(f"p{n} 圖片 {so['images']}→{sm['images']}")
        if so["drawings"] and sm["drawings"] < so["drawings"] * 0.9:
            issues.append(f"p{n} 向量圖形 {so['drawings']}→{sm['drawings']}")
        if sm["cjk"] < 0.25 and so["cjk"] < 0.05 and len(orig[n - 1].get_text()) > 400:
            issues.append(f"p{n} 中文比例偏低 {sm['cjk']:.0%}")
        if len(sm["latin_lines"]) > 2:
            issues.append(f"p{n} 殘留英文長句 {len(sm['latin_lines'])} 行，例：{sm['latin_lines'][0][:70]}")
        pix = dual[n - 1].get_pixmap(dpi=72)
        pix.save(REVIEW / f"{pdf.stem}_p{n}.png")
    usage = (meta.get("result") or {}).get("token_usage")
    rows.append({"paper": pdf.stem, "status": "done", "seconds": secs, "pages": orig.page_count, "tested": pages,
                 "issues": issues, "usage": usage})
    orig.close()
    mono.close()
    dual.close()
    (REVIEW / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf-8")
    print(f"[完成] {pdf.stem}  {secs}s  共 {doc['pages']} 頁  問題 {len(issues)}", flush=True)
    for i in issues:
        print("      - " + i, flush=True)

(REVIEW / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf-8")
c.delete(f"/api/profiles/{profile['id']}")
ok = sum(r.get("status") == "done" for r in rows)
print(f"\n{ok}/{len(rows)} 篇完成；有問題的頁面：{sum(len(r.get('issues', [])) for r in rows)} 處", flush=True)
