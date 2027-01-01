"""FastAPI app: settings, provider probing, library, jobs, static UI."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import logging.handlers
import os
import re
import socket
import sys
import tempfile
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import httpx
import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from config_store import FREE_ENGINES, ConfigStore
from library import (SOURCE_LANGS, TARGET_LANG, JobManager, Library, parse_pages,
                     set_to_spec, spec_to_set)
import batching
import providers
import pdf_style
import terms
import qr
from search import SearchService
from lan import COOKIE, COOKIE_MAX_AGE, LanAccess, is_loopback
from updater import Updater, UpdateError

APP_ID = "pdf-bilingual-translator"
APP_VERSION = "1.1.3"
APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
DATA_DIR = Path(os.environ.get("PDF_TRANSLATOR_DATA") or ROOT_DIR / "data")
STATIC_DIR = APP_DIR / "static"
MAX_UPLOAD = 300 * 1024 * 1024
PORT_RANGE = range(7860, 7880)

DATA_DIR.mkdir(parents=True, exist_ok=True)
(DATA_DIR / "logs").mkdir(exist_ok=True)
(DATA_DIR / "tmp").mkdir(exist_ok=True)

config = ConfigStore(DATA_DIR)
library = Library(DATA_DIR / "library")
lan = LanAccess(config)
searcher = SearchService()


def _update_blocker() -> str | None:
    if any((d.get("job") or {}).get("status") in ("queued", "running") for d in library.docs.values()):
        return "還有文件正在翻譯或排隊，等翻譯完成（或取消）後再更新。"
    if library.styling:
        return "正在套用字型，請稍後再更新。"
    return None


updater = Updater(version=APP_VERSION, root=ROOT_DIR, app_dir=APP_DIR, data_dir=DATA_DIR,
                  config=config, busy=_update_blocker)


# ---- logging with secret redaction ------------------------------------------
class RedactFormatter(logging.Formatter):
    pattern = re.compile(r"(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+|api[_-]?key['\"=:\s]+\S+)", re.I)

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        clean = self.pattern.sub("[已遮蔽]", msg)
        for p in config.data.get("profiles", []):
            key = config.get_api_key(p["id"]) if p.get("kind") != "free" else None
            if key and len(key) > 6:
                clean = clean.replace(key, "[已遮蔽]")
        return clean


def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(
        DATA_DIR / "logs" / "server.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(RedactFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(RedactFormatter("%(asctime)s %(message)s", "%H:%M:%S"))
    console.setLevel(logging.WARNING)
    # The console window only shows this app's own messages; the engine's
    # detailed output goes to data/logs/server.log.
    console.addFilter(lambda r: r.name == "app" or r.name.startswith(("library", "uvicorn.error")))
    root = logging.getLogger()
    root.handlers[:] = [handler, console]
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "openai", "uvicorn.access", "multipart", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


logger = logging.getLogger("app")

# ---- engine warmup (fonts and layout model, first run downloads them) ------
engine_state = {"ready": False, "error": None, "started": None, "stage": ""}
ASSET_TIMEOUT = 120
RETRY_DELAYS = (3, 6, 12)


async def _prepare_assets():
    # Isolate blocking downloads (including the tokenizer) and library SystemExit.
    # A timeout must reap this attempt before another may write to the cache.
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-X", "utf8", str(APP_DIR / "prepare_assets.py"), "--once",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        if await child.wait():
            raise RuntimeError(f"asset preparation exited with code {child.returncode}")
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


async def _warmup(ready):
    for attempt in range(len(RETRY_DELAYS) + 1):
        if attempt:
            engine_state["stage"] = f"正在重新下載版面模型與字型（第 {attempt}/{len(RETRY_DELAYS)} 次重試）"
        try:
            await asyncio.wait_for(_prepare_assets(), timeout=ASSET_TIMEOUT)
        except (OSError, RuntimeError, TimeoutError) as exc:
            logger.warning("Asset preparation attempt %d failed (%s)", attempt + 1, type(exc).__name__)
            if attempt < len(RETRY_DELAYS):
                wait = RETRY_DELAYS[attempt]
                engine_state["stage"] = f"下載未完成，{wait} 秒後自動重試（第 {attempt + 1}/{len(RETRY_DELAYS)} 次）"
                await asyncio.sleep(wait)
                continue
            message = "版面模型或字型下載失敗，請確認網路後重試。"
            engine_state.update(error=message, stage=message)
            return
        engine_state.update(ready=True, error=None, stage="")
        ready.set()
        return


def _start_warmup(state):
    if state.engine_ready.is_set() or (state.download_task and not state.download_task.done()):
        return
    engine_state.update(ready=False, error=None, started=time.time(), stage="正在準備版面模型與字型")
    state.download_task = asyncio.create_task(_warmup(state.engine_ready))


def _download_status(doc):
    # Keep queue order and cancellation intact. Both the library and the reader
    # report the same shared download state, even for jobs added after a failure.
    job = doc.get("job") or {}
    if engine_state["ready"] or job.get("status") not in ("queued", "running"):
        return doc
    failed = engine_state["error"]
    return {**doc, "job": {**job, "status": "download_failed" if failed else "preparing",
                           "stage": engine_state["stage"], "error": failed}}


def build_settings(profile_id: str, out_dir: Path, pages: str | None, lang_in: str):
    from pdf2zh_next.config.cli_env_model import CLIEnvSettingsModel

    p = config.get_profile(profile_id)
    if not p:
        raise ValueError("這組翻譯設定已被刪除，請重新選擇")
    c = CLIEnvSettingsModel()
    c.report_interval = 0.5
    t = c.translation
    t.lang_in = lang_in
    t.lang_out = TARGET_LANG
    t.output = str(out_dir)
    t.qps = int(p.get("qps") or 4)
    # The engine default (5) skips short table/list labels such as "No" and "key".
    t.min_text_length = 2
    if p["kind"] == "free":
        t.pool_max_workers = t.qps
        os.environ.pop(batching.CONCURRENCY_ENV, None)
    else:
        # Many engine workers queue their small prompts at once so batching.py
        # can merge them; qps is the number of merged requests in flight.
        t.pool_max_workers = 96
        os.environ[batching.CONCURRENCY_ENV] = str(max(1, t.qps))
        os.environ.setdefault(batching.BATCH_CHARS_ENV, str(batching.DEFAULT_BATCH_CHARS))
    c.pdf.pages = pages
    # pdf_merge creates the bilingual copy from corrected pages and links.
    # The engine's uncorrected dual file would be thrown away on every chunk.
    c.pdf.no_dual = True
    if p["kind"] == "free":
        setattr(c, p["engine"], True)
        t.no_auto_extract_glossary = True
    else:
        c.openaicompatible = True
        d = c.openaicompatible_detail
        d.openai_compatible_model = p["model"]
        d.openai_compatible_base_url = p["base_url"]
        d.openai_compatible_api_key = config.get_api_key(p["id"]) or "not-needed"
        d.openai_compatible_timeout = "180"
        effort = p.get("reasoning_effort") or "off"
        if effort != "off" and p.get("reasoning_supported"):
            d.openai_compatible_reasoning_effort = effort
            d.openai_compatible_send_reasoning_effort = True
        # The document glossary is built once per document (terms.py) and
        # passed in as a glossary file; the engine's per-paragraph extraction is off.
        t.no_auto_extract_glossary = True
    return c.to_settings_model()


def term_service(profile_id: str):
    p = config.get_profile(profile_id)
    if not p or p["kind"] == "free" or not p.get("term_extraction", False):
        return None
    effort = p.get("reasoning_effort")
    effort = effort if effort and effort != "off" and p.get("reasoning_supported") else None
    return terms.Service(p["base_url"], config.get_api_key(p["id"]), p["model"], effort, int(p.get("qps") or 4))


def preflight(profile_id: str) -> str | None:
    p = config.get_profile(profile_id)
    if not p:
        return "這組翻譯設定已被刪除，請重新選擇"
    if p["kind"] == "free":
        if p["engine"] == "siliconflowfree":
            return None
        result = providers.test_free(p["engine"])
        return None if result.get("ok") else result.get("error")
    effort = p.get("reasoning_effort")
    effort = effort if effort and effort != "off" and p.get("reasoning_supported") else None
    return providers.preflight(p["base_url"], config.get_api_key(p["id"]), p["model"], effort)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ready = asyncio.Event()
    app.state.engine_ready = ready
    app.state.jobs = JobManager(library, build_settings, ready, preflight, term_service)
    app.state.jobs.start()
    app.state.download_task = None
    if os.environ.pop("PDF_TRANSLATOR_ASSETS_READY", None) == "1":
        engine_state.update(ready=True, error=None, stage="")
        ready.set()
    else:  # Standalone developer launch without the PowerShell installer.
        _start_warmup(app.state)
    if config.lan_settings()["enabled"] and getattr(app.state, "main_port", None):
        try:
            await lan.start(app, app.state.main_port)
        except ValueError as exc:
            logger.warning("%s", exc)
    update_task = asyncio.create_task(updater.run_periodic())
    yield
    update_task.cancel()
    await asyncio.gather(update_task, return_exceptions=True)
    await updater.close()
    await lan.stop()
    worker = app.state.jobs.worker
    worker.cancel()
    tasks = [worker]
    if app.state.download_task:
        app.state.download_task.cancel()
        tasks.append(app.state.download_task)
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

# Reachable by other devices without pairing (the pairing page itself).
PUBLIC_PATHS = {"/pair.html", "/api/pair"}
# Only from this PC: turning LAN access on/off, pairing codes, shutting down.
LOCAL_ONLY_PREFIXES = ("/api/lan", "/api/shutdown", "/api/update/")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def access_guard(request: Request, call_next):
    client = request.client.host if request.client else ""
    local = is_loopback(client)
    host = request.headers.get("host", "")
    if not lan.host_allowed(host, local):
        return PlainTextResponse("Invalid host", status_code=421)
    path = request.url.path
    if request.method in UNSAFE_METHODS:
        origin = request.headers.get("origin")
        if (origin and origin != f"http://{host}") or (not origin and not local):
            return JSONResponse({"detail": "拒絕跨網站的請求"}, status_code=403)
    request.state.local = local
    request.state.device = None
    if not local:
        if path.startswith(LOCAL_ONLY_PREFIXES):
            return JSONResponse({"detail": "這項設定只能在電腦上操作"}, status_code=403)
        if path == "/pair.html" and lan.device_for(request.cookies.get(COOKIE), client):
            return RedirectResponse("/", status_code=303)
        if path not in PUBLIC_PATHS:
            device = lan.device_for(request.cookies.get(COOKIE), client)
            if not device:
                if path.startswith("/api/"):
                    return JSONResponse({"detail": "這台裝置還沒配對，請重新整理頁面後輸入配對碼", "pair": True},
                                        status_code=401)
                return RedirectResponse("/pair.html", status_code=303)
            request.state.device = device
    response = await call_next(request)
    if "cache-control" not in response.headers:
        # Revalidate on every load (cheap 304s) so an updated app is never served stale.
        response.headers["Cache-Control"] = "private, no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.exception_handler(ValueError)
async def value_error_handler(_: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(KeyError)
async def key_error_handler(_: Request, exc: KeyError):
    return JSONResponse({"detail": "找不到這份文件"}, status_code=404)


# ---- app state ------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"app": APP_ID, "version": APP_VERSION, "instance": INSTANCE}


@app.get("/api/state")
def state(request: Request):
    return {
        **config.state(),
        "engine": engine_state,
        "free_engines": FREE_ENGINES,
        "source_langs": SOURCE_LANGS,
        "target_lang": TARGET_LANG,
        "pdf_fonts": pdf_style.choices(),
        "version": APP_VERSION,
        "update": updater.summary(),
        "data_dir": str(DATA_DIR),
        "client": {"local": request.state.local,
                   "device": (request.state.device or {}).get("name")},
    }


@app.post("/api/engine/retry")
async def engine_retry(request: Request):
    _start_warmup(request.app.state)
    return engine_state


@app.post("/api/setup/done")
def setup_done():
    config.finish_setup()
    return {"ok": True}


# ---- profiles ---------------------------------------------------------------------
def _resolve_key(body: dict) -> str | None:
    key = (body.get("api_key") or "").strip()
    if key:
        return key
    if body.get("profile_id"):
        p = config.get_profile(body["profile_id"])
        if not p:
            raise ValueError("找不到原本的設定，請重新整理")
        key = config.get_api_key(p["id"])
        if key and p.get("base_url") != body.get("base_url", "").strip().rstrip("/"):
            raise ValueError("更換 API 網址後，請重新輸入金鑰。")
        return key
    return None


def _require_idle_profile(profile_id: str, operation: str) -> None:
    if any(
        (job := doc.get("job")) and job.get("profile_id") == profile_id
        and job.get("status") in ("queued", "running") for doc in list(library.docs.values())
    ):
        raise ValueError(f"這組設定還有翻譯任務，請等翻譯完成或取消後再{operation}。")


@app.post("/api/profiles")
async def save_profile(request: Request):
    body = await request.json()
    if body.get("id"):
        _require_idle_profile(body["id"], "修改")
    return config.upsert_profile(body)


@app.delete("/api/profiles/{profile_id}")
async def delete_profile(profile_id: str):
    # Keep the check and removal on the same event loop as job submission.
    _require_idle_profile(profile_id, "刪除")
    config.delete_profile(profile_id)
    return config.state()


@app.post("/api/profiles/{profile_id}/activate")
def activate_profile(profile_id: str):
    config.activate(profile_id)
    return config.state()


@app.post("/api/provider/models")
async def provider_models(request: Request):
    body = await request.json()
    base = (body.get("base_url") or "").strip()
    if not base.startswith(("http://", "https://")):
        raise ValueError("API 網址要以 http:// 或 https:// 開頭")
    return await asyncio.to_thread(providers.list_models, base, _resolve_key(body))


@app.post("/api/provider/test")
async def provider_test(request: Request):
    body = await request.json()
    if body.get("kind") == "free":
        return await asyncio.to_thread(providers.test_free, body.get("engine", "google"))
    base = (body.get("base_url") or "").strip()
    model = (body.get("model") or "").strip()
    if not base.startswith(("http://", "https://")):
        raise ValueError("API 網址要以 http:// 或 https:// 開頭")
    if not model:
        raise ValueError("請先選擇或輸入模型")
    return await asyncio.to_thread(providers.test_model, base, _resolve_key(body), model, body.get("reasoning_effort"))


@app.get("/api/provider/local")
async def provider_local():
    """Look for LM Studio and Ollama on their default ports."""
    found = []
    async with httpx.AsyncClient(timeout=1.5) as c:
        for name, base in (("LM Studio", "http://127.0.0.1:1234/v1"), ("Ollama", "http://127.0.0.1:11434/v1")):
            try:
                r = await c.get(base + "/models")
                if r.status_code == 200:
                    found.append({"name": name, "base_url": base})
            except httpx.HTTPError:
                pass
    return {"found": found}


# ---- library ------------------------------------------------------------------------
@app.get("/api/docs")
def list_docs(request: Request):
    docs = library.list()
    return {"docs": [_download_status(d) for d in docs], "queue": sum((d.get("job") or {}).get("status") == "queued" for d in docs)}


@app.post("/api/docs")
async def upload(file: UploadFile = File(...)):
    name = Path(file.filename or "未命名文件.pdf").name
    if not name.lower().endswith(".pdf"):
        raise ValueError("只能匯入 PDF 檔")
    fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=DATA_DIR / "tmp")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise ValueError("檔案超過 300 MB，請先分割再匯入")
                out.write(chunk)
        meta = await asyncio.to_thread(library.add, name, Path(tmp))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return library.summary(meta)


@app.get("/api/docs/{doc_id}")
def get_doc(doc_id: str):
    return _download_status(library.get(doc_id))


@app.get("/api/docs/{doc_id}/toc-extra")
async def get_toc_extra(doc_id: str):
    try:
        library.get(doc_id)
    except KeyError:
        raise HTTPException(404, "找不到這份文件")
    details = await asyncio.to_thread(library.toc_details, doc_id)
    pages = await asyncio.to_thread(library.page_index, doc_id)
    return {**details, "pages": pages}


@app.get("/api/docs/{doc_id}/search")
async def search_doc(doc_id: str, q: str = ""):
    meta = library.get(doc_id)
    q = q.strip()[:200]
    if not q:
        return {"hits": [], "approx": False}
    sources = [("orig", library.path(doc_id, "original"), None)]
    result = meta.get("result") or {}
    mono = library.rendered_path(doc_id, "mono")
    glossary = ()
    if result.get("has_mono") and mono.is_file():
        sources.append(("trans", mono, spec_to_set(result.get("pages"), meta["pages"])))
        if result.get("profile_id") and result.get("model"):
            store = terms.store_path(library.dir(doc_id), result["profile_id"],
                                     result.get("lang_in") or "en", result["model"])
            glossary = terms.load(store)[1].values()
    return await asyncio.to_thread(searcher.search, sources, q, glossary)


@app.delete("/api/docs/{doc_id}")
async def delete_doc(doc_id: str, request: Request):
    jobs: JobManager = request.app.state.jobs
    job = library.get(doc_id).get("job") or {}
    if job.get("status") in ("queued", "running"):
        raise ValueError("翻譯進行中，請先取消再刪除")
    library.delete(doc_id)
    return {"ok": True}


@app.post("/api/docs/{doc_id}/translate")
async def translate(doc_id: str, request: Request):
    body = await request.json()
    meta = library.get(doc_id)
    pages = parse_pages(body.get("pages"), meta["pages"])
    profile = config.get_profile(body["profile_id"]) if body.get("profile_id") else config.active_profile()
    if not profile:
        raise ValueError("還沒有設定翻譯服務")
    lang_in = body.get("lang_in") or "en"
    if lang_in not in SOURCE_LANGS:
        raise ValueError("不支援這個原文語言")
    ignore_cache = bool(body.get("ignore_cache"))
    requested = pages
    prev = meta.get("result") or {}
    # Same service and language as last time: keep the pages translated before.
    model = profile.get("model") or profile.get("engine") or ""
    if body.get("expected_model", model) != model:
        raise ValueError("服務模型已變更，請重新整理後確認翻譯範圍。")
    compatible = (prev.get("profile_id") == profile["id"] and prev.get("model") == model
                  and prev.get("lang_in", "en") == lang_in and prev.get("has_mono")
                  and library.path(doc_id, "mono").is_file())
    preserve = bool(ignore_cache and body.get("preserve_other_pages") and pages is not None)
    if preserve and not compatible:
        raise ValueError("舊譯本或翻譯設定已變更，請重新整理後確認翻譯範圍。")
    if compatible and (not ignore_cache or preserve):
        merged = spec_to_set(pages, meta["pages"]) | spec_to_set(prev.get("pages"), meta["pages"])
        pages = set_to_spec(merged, meta["pages"])
    request.app.state.jobs.submit(doc_id, pages, profile, lang_in, ignore_cache, requested, preserve_other_pages=preserve)
    return _download_status(library.get(doc_id))


@app.get("/api/usage")
async def usage():
    return library.usage_report()


@app.post("/api/docs/{doc_id}/reading")
async def save_reading(doc_id: str, request: Request):
    body = await request.json()
    meta = library.get(doc_id)
    page = int(body.get("page") or 1)
    reading = {
        "page": max(1, min(page, meta["pages"])),
        "offset": max(0.0, min(float(body.get("offset") or 0), 1.0)),
        "section": str(body.get("section") or "")[:120],
        "zoom": body.get("zoom") if body.get("zoom") in ("fit", "page") else max(0.25, min(float(body.get("zoom") or 1), 5.0)),
        "view": body.get("view") if body.get("view") in ("side", "stack", "trans", "orig") else "side",
        "opened_at": (meta.get("reading") or {}).get("opened_at") or time.time(),
        "updated_at": time.time(),
    }
    if body.get("opened"):
        reading["opened_at"] = time.time()
    meta["reading"] = reading
    library.save(doc_id)
    return reading


@app.post("/api/docs/{doc_id}/cancel")
async def cancel(doc_id: str, request: Request):
    request.app.state.jobs.cancel(doc_id)
    return library.get(doc_id)


@app.post("/api/docs/{doc_id}/font")
async def set_pdf_font(doc_id: str, request: Request):
    return await library.change_font(doc_id, (await request.json()).get("font", "auto"))


@app.get("/api/docs/{doc_id}/file/{kind}")
def doc_file(doc_id: str, kind: str, download: int = 0):
    if kind not in ("original", "mono", "dual"):
        raise HTTPException(404)
    path = library.rendered_path(doc_id, kind)
    if not path.exists():
        raise HTTPException(404, "這個檔案還沒產生")
    meta = library.get(doc_id)
    suffix = {"original": "", "mono": ".繁中", "dual": ".雙語"}[kind]
    filename = f"{meta['name']}{suffix}.pdf"
    disp = "attachment" if download else "inline"
    headers = {
        "Content-Disposition": f"{disp}; filename=\"document.pdf\"; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "no-cache",
    }
    return FileResponse(path, media_type="application/pdf", headers=headers)


# ---- LAN access ---------------------------------------------------------------------------
def _lan_status(with_firewall: bool = False) -> dict:
    out = lan.status()
    primary = out["urls"][0] if out["urls"] else None
    out["qr"] = None
    if primary:
        code = out["code"]["code"] if out["code"] else ""
        out["pair_url"] = f"{primary}pair.html" + (f"#{code}" if code else "")
        out["qr"] = qr.svg(out["pair_url"])
    if with_firewall and out["running"]:
        out["firewall"] = lan.firewall()
    return out


def _sync_server_file() -> None:
    try:
        info = json.loads(SERVER_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return
    if info.get("pid") == os.getpid():
        info["lan"] = lan.urls()[0] if lan.urls() else None
        SERVER_FILE.write_text(json.dumps(info), "utf-8")


@app.get("/api/lan")
async def lan_get(fw: int = 1):
    return await asyncio.to_thread(_lan_status, bool(fw))


@app.post("/api/lan")
async def lan_set(request: Request):
    enabled = bool((await request.json()).get("enabled"))
    config.set_lan_enabled(enabled)
    if enabled:
        await lan.start(request.app, request.app.state.main_port)
        if not lan.code_info():
            lan.new_code()
    else:
        await lan.stop()
    _sync_server_file()
    return await asyncio.to_thread(_lan_status, True)


@app.post("/api/lan/code")
def lan_code():
    if not lan.running:
        raise ValueError("請先開啟手機連線")
    lan.new_code()
    return _lan_status()


@app.delete("/api/lan/devices/{device_id}")
def lan_remove_device(device_id: str):
    config.remove_lan_device(device_id)
    return _lan_status()


@app.post("/api/pair")
async def pair(request: Request):
    body = await request.json()
    client = request.client.host if request.client else ""
    if request.state.local:
        return {"ok": True, "local": True}
    try:
        token, device = lan.pair(str(body.get("code") or ""), str(body.get("name") or ""),
                                 request.headers.get("user-agent", ""), client)
    except ValueError as exc:
        await asyncio.sleep(0.6)
        raise exc
    logger.warning("已配對新裝置：%s（%s）", device["name"], client)
    response = JSONResponse({"ok": True, "device": device})
    response.set_cookie(COOKIE, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="strict", path="/")
    return response


# ---- shutdown ---------------------------------------------------------------------------
@app.post("/api/shutdown")
def shutdown(request: Request):
    server: uvicorn.Server = request.app.state.server
    server.should_exit = True
    return {"ok": True}


# ---- updates ----------------------------------------------------------------------------
@app.get("/api/update")
async def update_status(check: int = 0):
    if check:
        return await updater.check()
    return updater.status()


@app.post("/api/update/settings")
async def update_settings(body: dict):
    updater.set_prefs(body)
    return updater.status()


@app.post("/api/update/download")
async def update_download():
    try:
        updater.start_download()
    except UpdateError as exc:
        raise HTTPException(409, str(exc))
    return updater.status()


@app.post("/api/update/apply")
async def update_apply(request: Request):
    try:
        updater.apply(str(request.base_url))
    except UpdateError as exc:
        raise HTTPException(409, str(exc))
    request.app.state.server.should_exit = True
    return {"ok": True}


@app.post("/api/update/dismiss")
async def update_dismiss():
    updater.dismiss_result()
    return updater.status()


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")


# ---- startup ----------------------------------------------------------------------------
SERVER_FILE = DATA_DIR / "server.json"  # read by the launcher to find the port
INSTANCE = hashlib.sha256(str(DATA_DIR.resolve()).casefold().encode()).hexdigest()[:16]


def _probe_existing() -> str | None:
    wanted = os.environ.get("PDF_TRANSLATOR_PORT")
    for port in ([int(wanted)] if wanted else PORT_RANGE):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.06):
                pass
            r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=0.6, trust_env=False)
            if r.status_code == 200 and r.json().get("app") == APP_ID and r.json().get("instance") == INSTANCE:
                return f"http://127.0.0.1:{port}/"
        except Exception:
            continue
    return None


def _free_port() -> int:
    wanted = os.environ.get("PDF_TRANSLATOR_PORT")
    candidates = [int(wanted)] if wanted else list(PORT_RANGE)
    for port in candidates:
        # Windows lets us bind 127.0.0.1:port even when another program already
        # listens on 0.0.0.0:port, so first check whether anyone answers there.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"找不到可用的連接埠（{candidates[0]}–{candidates[-1]} 都被占用）")


def run() -> None:
    setup_logging()
    no_browser = os.environ.get("PDF_TRANSLATOR_NO_BROWSER") == "1"
    existing = _probe_existing()
    if existing:
        print(f"翻譯工具已經在執行：{existing}", flush=True)
        if not no_browser:
            webbrowser.open(existing)
        return
    port = _free_port()
    url = f"http://127.0.0.1:{port}/"
    app.state.main_port = port
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False,
                         proxy_headers=False, server_header=False, timeout_graceful_shutdown=5)
    server = uvicorn.Server(cfg)
    app.state.server = server

    def open_when_ready():
        for _ in range(100):
            try:
                if httpx.get(url + "api/health", timeout=0.5, trust_env=False).json().get("instance") == INSTANCE:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            logger.error("啟動檢查未通過，請查看 data/logs/server.log")
            server.should_exit = True
            return
        lan_url = lan.urls()[0] if lan.urls() else None
        SERVER_FILE.write_text(json.dumps({"url": url, "pid": os.getpid(), "instance": INSTANCE, "lan": lan_url,
                                           "launch": os.environ.get("PDF_TRANSLATOR_LAUNCH_ID", "")}), "utf-8")
        if lan_url:
            print(f"  手機連線：{lan_url}", flush=True)
        print(f"\n  PDF 雙語翻譯工具已啟動：{url}\n"
              "  在網頁「設定」按「關閉服務」即可結束。\n", flush=True)
        if not no_browser:
            webbrowser.open(url)

    threading.Thread(target=open_when_ready, daemon=True).start()
    try:
        server.run()
    finally:
        try:
            if json.loads(SERVER_FILE.read_text("utf-8")).get("pid") == os.getpid():
                SERVER_FILE.unlink()
        except (OSError, ValueError):
            pass
