"""Prepare pinned BabelDOC assets before opening the local translation UI."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time

import httpx

RETRY_DELAYS = (3, 6, 12)
ROUND_TIMEOUT = 120
CONNECTIONS = 16
TOKEN_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"


def inventory():
    # Only the checksums shipped in the pinned engine are trusted. No remote manifest.
    from babeldoc.assets import assets as a

    nodes = tuple(a.FONT_METADATA_URL)
    model = "doclayout_yolo_docstructbench_imgsz1024.onnx"
    yield (a.get_cache_file_path(model, "models"), a.DOCLAYOUT_YOLO_DOCSTRUCTBENCH_IMGSZ1024ONNX_SHA3_256,
           [(n, a.DOC_LAYOUT_ONNX_MODEL_URL[n]) for n in nodes if n in a.DOC_LAYOUT_ONNX_MODEL_URL])
    name = hashlib.sha1(TOKEN_URL.encode()).hexdigest()
    yield a.get_cache_file_path(name, "tiktoken"), a.TIKTOKEN_CACHES[name], [("OpenAI", TOKEN_URL)]
    for folder, files, urls in (("fonts", a.EMBEDDING_FONT_METADATA, a.FONT_URL_BY_UPSTREAM),
                                ("cmap", a.CMAP_METADATA, a.CMAP_URL_BY_UPSTREAM)):
        for name, info in sorted(files.items(), key=lambda item: -item[1]["size"]):
            yield (a.get_cache_file_path(name, folder), info["sha3_256"],
                   [(n, urls[n](name)) for n in nodes])


def intact(path, checksum):
    if not path.is_file():
        return False
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha3_256").hexdigest() == checksum


async def fetch(client, url, path, checksum, progress):
    digest = hashlib.sha3_256()
    tmp = None
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".part", delete=False) as f:
                tmp = Path(f.name)
                async for chunk in response.aiter_bytes(65536):
                    digest.update(chunk)
                    f.write(chunk)
                    progress(len(chunk))
        if digest.hexdigest() != checksum:
            raise ValueError("checksum mismatch")
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


async def download(missing, attempt):
    # Start the largest files first. Independent lanes avoid a single slow mirror
    # delaying the entire download, and do not open 180 connections at once.
    slots = asyncio.Semaphore(CONNECTIONS)
    received = done = 0
    start = last = time.monotonic()
    totals = {}

    def progress(size):
        nonlocal received, last
        received += size
        now = time.monotonic()
        if now - last >= 1 or done == len(missing):
            mb = received / 1_000_000
            print(f"      已驗證 {done}/{len(missing)} 個檔案　已傳輸 {mb:.1f} MB　"
                  f"平均 {mb / max(now - start, .01):.1f} MB/s", flush=True)
            last = now

    async def get(index, entry):
        nonlocal done
        path, checksum, nodes = entry
        offset = (attempt + (index if len(nodes) == 3 else 0)) % len(nodes)
        async with slots:
            for node, url in nodes[offset:] + nodes[:offset]:
                try:
                    await fetch(client, url, path, checksum, progress)
                except (httpx.HTTPError, ValueError) as exc:
                    print(f"      {node} 未完成 {path.name}（{type(exc).__name__}）", flush=True)
                    continue
                done += 1
                totals[node] = totals.get(node, 0) + 1
                progress(0)
                return

    limits = httpx.Limits(max_connections=CONNECTIONS, max_keepalive_connections=CONNECTIONS)
    async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=6), limits=limits,
                                 follow_redirects=True) as client:
        tasks = [asyncio.create_task(get(i, entry)) for i, entry in enumerate(missing)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    print("      各站完成檔數　" + "、".join(f"{n} {k}" for n, k in totals.items()), flush=True)


async def prepare(once=False):
    files = list(inventory())
    delays = () if once else RETRY_DELAYS
    missing = [entry for entry in files if not intact(*entry[:2])]
    for attempt in range(len(delays) + 1):
        if not missing:
            break
        if attempt:
            delay = delays[attempt - 1]
            print(f"      {delay} 秒後自動重試（第 {attempt}/{len(delays)} 次）", flush=True)
            await asyncio.sleep(delay)
        print(f"      並行下載 {len(missing)} 個缺少或損壞的檔案，完成後逐一驗證", flush=True)
        try:
            await asyncio.wait_for(download(missing, attempt), ROUND_TIMEOUT)
        except TimeoutError:
            print("      本輪下載逾時，已驗證的檔案會保留。", flush=True)
        missing = [entry for entry in missing if not intact(*entry[:2])]
    if missing:
        print(f"      仍缺少 {len(missing)} 個檔案，包括 {missing[0][0].name}。", flush=True)
        return 1
    print(f"      {len(files)} 個檔案均已通過完整性檢查。", flush=True)
    return 0


if __name__ == "__main__":
    if os.environ.get("PDF_TRANSLATOR_PORTABLE", "1") == "1":
        home = Path(__file__).resolve().parents[1] / "runtime" / "home"
        os.environ["USERPROFILE"] = os.environ["HOME"] = str(home)
    try:
        sys.exit(asyncio.run(prepare("--once" in sys.argv)))
    except OSError as exc:
        print(f"      無法存取本機資源檔案（{type(exc).__name__}），請檢查磁碟空間與資料夾權限。")
        sys.exit(1)
