"""In-app updates from the project's GitHub Releases.

check -> download the Windows zip -> verify its SHA-256 against the digest
GitHub publishes for the asset -> validate and extract it under
runtime/update/staging -> hand over to update.ps1. The script waits for this
server to exit, backs up the program files, moves the new ones in, starts the
new version through the normal launcher and restores the backup when the new
version does not come up.

Only program files are replaced: data/ (library, settings, logs) and runtime/
(Python, packages, models) stay where they are. API keys live in the Windows
Credential Manager and are never touched.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("app.update")

REPO = "Typelin/pdf-bilingual-translator"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
TOP = "PDF雙語翻譯工具"  # top folder inside the release zip
ASSET_RE = re.compile(r"^pdf-bilingual-translator-v(\d+\.\d+\.\d+)-windows\.zip$")
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
NOTES_RE = re.compile(r"<!--\s*app-changelog\s*-->(.*?)<!--\s*/app-changelog\s*-->", re.S)
# Files next to app/ that a release may replace. Everything else in the
# program folder (data/, runtime/, the user's own files) is left alone.
ROOT_FILES = ("啟動翻譯工具.bat", "關閉翻譯工具.bat", "使用說明.md", "CHANGELOG.md", "AGPL-3.0.txt")
REQUIRED = ("app/server.py", "app/app_main.py", "app/setup.ps1", "app/stop.ps1", "app/update.ps1",
            "app/requirements.txt", "app/static/index.html", "啟動翻譯工具.bat", "關閉翻譯工具.bat")
FIRST_CHECK_DELAY = 8
CHECK_EVERY = 12 * 3600
MAX_ASSET = 200 * 1024 * 1024


class UpdateError(Exception):
    """A user-facing reason why an update step stopped."""


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    m = VERSION_RE.match((text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def release_notes(body: str | None) -> str:
    """The part of a release body meant for the in-app changelog."""
    body = body or ""
    m = NOTES_RE.search(body)
    text = m.group(1) if m else re.split(r"^#{1,6}\s*Checksum\b", body, flags=re.M | re.I)[0]
    return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()[:20000]


def asset_sha256(asset: dict[str, Any], body: str | None) -> str | None:
    digest = str(asset.get("digest") or "")
    if digest.startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", digest[7:]):
        return digest[7:]
    # Older releases: the checksum line in the release notes.
    m = re.search(re.escape(asset.get("name", "")) + r"[^\n]*?\b([0-9a-fA-F]{64})\b", body or "")
    return m.group(1).lower() if m else None


class Updater:
    def __init__(self, *, version: str, root: Path, app_dir: Path, data_dir: Path, config,
                 busy: Callable[[], str | None] = lambda: None):
        self.version = version
        self.root = root
        self.app_dir = app_dir
        self.data_dir = data_dir
        self.config = config
        self.busy = busy
        override = os.environ.get("PDF_TRANSLATOR_UPDATE_URL")
        self.api_url = override or RELEASES_API
        self.local_source = bool(override)  # test feed on this PC
        self.work = root / "runtime" / "update"
        self.pending_file = data_dir / "update_result.json"
        self.outcome_file = data_dir / "update_outcome.json"
        self.checking = False
        self.checked_at: float | None = None
        self.error: str | None = None
        self.latest: dict[str, Any] | None = None
        self.download: dict[str, Any] = {"status": "idle", "received": 0, "total": 0, "error": None, "version": None}
        self.applying = False
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    # ---- preferences ---------------------------------------------------------
    @property
    def auto(self) -> bool:
        return bool(self.config.pref("update_auto", True))

    def set_prefs(self, body: dict[str, Any]) -> None:
        if "auto" in body:
            self.config.set_pref("update_auto", bool(body["auto"]))
        if "skip" in body:
            skip = body["skip"]
            self.config.set_pref("update_skip", str(skip) if skip else None)

    # ---- network -------------------------------------------------------------
    def _trusted(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if self.local_source and parts.scheme == "http" and host in ("127.0.0.1", "localhost"):
            return True
        return parts.scheme == "https" and (host in ("github.com", "api.github.com")
                                            or host.endswith(".githubusercontent.com"))

    def _client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"pdf-bilingual-translator/{self.version}",
        })

    async def check(self) -> dict[str, Any]:
        async with self._lock:
            self.checking = True
            self.error = None
            try:
                if not self._trusted(self.api_url):
                    raise UpdateError("更新來源不是 GitHub，已停止檢查。")
                async with self._client(httpx.Timeout(15, connect=8)) as client:
                    r = await client.get(self.api_url)
                if r.status_code in (403, 429) and r.headers.get("x-ratelimit-remaining") == "0":
                    raise UpdateError("GitHub 暫時限制查詢次數，請過一小時再檢查。")
                r.raise_for_status()
                self.latest = self._pick(r.json())
                self.checked_at = time.time()
            except UpdateError as exc:
                self.error = str(exc)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("update check failed (%s)", type(exc).__name__)
                self.error = "連不上 GitHub，無法檢查更新。請確認網路後再試。"
            finally:
                self.checking = False
        return self.status()

    def _pick(self, releases: Any) -> dict[str, Any] | None:
        current = parse_version(self.version) or (0, 0, 0)
        newer = []
        for rel in releases if isinstance(releases, list) else []:
            if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
                continue
            v = parse_version(rel.get("tag_name"))
            if v and v > current:
                newer.append((v, rel))
        if not newer:
            return None
        newer.sort(key=lambda x: x[0], reverse=True)
        v, rel = newer[0]
        version = ".".join(map(str, v))
        out = {
            "version": version,
            "date": rel.get("published_at"),
            "url": rel.get("html_url") or RELEASES_PAGE,
            "notes": [{"version": ".".join(map(str, x)), "date": r.get("published_at"),
                       "notes": release_notes(r.get("body"))} for x, r in newer],
            "asset": None,
        }
        for asset in rel.get("assets") or []:
            m = ASSET_RE.match(str(asset.get("name") or ""))
            if m and m.group(1) == version and asset.get("browser_download_url"):
                out["asset"] = {"name": asset["name"], "size": int(asset.get("size") or 0),
                                "url": asset["browser_download_url"], "sha256": asset_sha256(asset, rel.get("body"))}
                break
        return out

    async def run_periodic(self) -> None:
        await asyncio.sleep(FIRST_CHECK_DELAY)
        while True:
            if self.auto:
                await self.check()
            await asyncio.sleep(CHECK_EVERY)

    # ---- state -----------------------------------------------------------------
    def blocked_reason(self) -> str | None:
        if sys.platform != "win32":
            return "自動更新只支援 Windows 版。"
        if (self.root / ".git").exists():
            return "這是原始碼資料夾，請用 git pull 更新。"
        if not (self.root / "runtime" / "venv").is_dir():
            return "找不到 runtime 資料夾，請改用手動更新。"
        if not (self.app_dir / "update.ps1").is_file():
            return "缺少更新程式 app\\update.ps1，請改用手動更新。"
        return self.busy()

    def summary(self) -> dict[str, Any]:
        latest = self.latest["version"] if self.latest else None
        result = self.read_result()
        return {"available": latest, "skipped": bool(latest and self.config.pref("update_skip") == latest),
                "result": result["status"] if result else None}

    def status(self) -> dict[str, Any]:
        latest = self.latest
        blocked = self.blocked_reason()
        return {
            "current": self.version,
            "auto": self.auto,
            "checking": self.checking,
            "checked_at": self.checked_at,
            "error": self.error,
            "latest": latest,
            "skipped": bool(latest and self.config.pref("update_skip") == latest["version"]),
            "download": dict(self.download),
            "applying": self.applying,
            "can_apply": blocked is None,
            "blocked": blocked,
            "result": self.read_result(),
            "releases_url": RELEASES_PAGE,
        }

    # ---- download and staging ---------------------------------------------------
    def start_download(self) -> None:
        latest = self.latest
        if not latest:
            raise UpdateError("目前沒有可安裝的新版本，請先檢查更新。")
        asset = latest["asset"]
        if not asset:
            raise UpdateError("這一版沒有附 Windows 安裝檔，請到 GitHub 發布頁手動下載。")
        if not asset["sha256"]:
            raise UpdateError("這一版沒有公布檔案指紋（SHA-256），為了安全不自動安裝，請到 GitHub 發布頁手動下載。")
        reason = self.blocked_reason()
        if reason:
            raise UpdateError(reason)
        if self._task and not self._task.done():
            return
        if self.download["status"] == "ready" and self.download["version"] == latest["version"] \
                and (self.work / "staging" / "app" / "server.py").is_file():
            return
        self.download = {"status": "downloading", "received": 0, "total": asset["size"], "error": None,
                         "version": latest["version"]}
        self._task = asyncio.create_task(self._download(latest["version"], asset))

    async def _download(self, version: str, asset: dict[str, Any]) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        target = self.work / asset["name"]
        part = target.with_suffix(".part")
        try:
            if not self._trusted(asset["url"]):
                raise UpdateError("下載網址不是 GitHub，已停止。")
            digest = hashlib.sha256()
            async with self._client(httpx.Timeout(30, connect=10)) as client:
                async with client.stream("GET", asset["url"]) as r:
                    if not self._trusted(str(r.url)):
                        raise UpdateError("下載被導向 GitHub 以外的網址，已停止。")
                    r.raise_for_status()
                    self.download["total"] = int(r.headers.get("content-length") or asset["size"] or 0)
                    with open(part, "wb") as out:
                        async for chunk in r.aiter_bytes(256 * 1024):
                            self.download["received"] += len(chunk)
                            if self.download["received"] > MAX_ASSET:
                                raise UpdateError("下載的檔案大小異常，已停止。")
                            digest.update(chunk)
                            out.write(chunk)
            self.download["status"] = "verifying"
            if digest.hexdigest() != asset["sha256"].lower():
                raise UpdateError("下載的檔案指紋（SHA-256）和 GitHub 公布的不同，已刪除，請稍後再試。")
            os.replace(part, target)
            await asyncio.to_thread(self.stage, target, version)
            target.unlink(missing_ok=True)
            self.download["status"] = "ready"
            logger.warning("Update %s downloaded and verified", version)
        except asyncio.CancelledError:
            raise
        except UpdateError as exc:
            self._fail(str(exc))
        except zipfile.BadZipFile:
            self._fail("更新檔損壞，請重新下載。")
        except (httpx.HTTPError, OSError) as exc:
            logger.warning("update download failed (%s)", type(exc).__name__)
            self._fail("下載更新失敗，請確認網路和剩餘空間後再試。")
        finally:
            part.unlink(missing_ok=True)

    def _fail(self, message: str) -> None:
        logger.warning("Update stopped: %s", message)
        self.download.update(status="error", error=message)

    def stage(self, zip_path: Path, version: str) -> Path:
        """Validate the release zip and extract it to runtime/update/staging."""
        staging = self.work / "staging"
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            for name in names:
                p = PurePosixPath(name)
                if (p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name
                        or not name.startswith(TOP + "/")):
                    raise UpdateError("更新檔的內容不符合格式，已停止。")
            for req in REQUIRED:
                if f"{TOP}/{req}" not in names:
                    raise UpdateError(f"更新檔缺少必要檔案（{req}），已停止。")
            main = z.read(f"{TOP}/app/app_main.py").decode("utf-8", "replace")
            m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', main, re.M)
            if not m or m.group(1) != version:
                raise UpdateError("更新檔裡的版本號和 GitHub 標示的不同，已停止。")
            if z.testzip() is not None:
                raise UpdateError("更新檔損壞，請重新下載。")
            tmp = self.work / "staging.part"
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(staging, ignore_errors=True)
            z.extractall(tmp)
        # Windows can briefly hold a file open after extraction. Retry only
        # the atomic rename; never extract over a live or half-staged tree.
        for delay in (0.1, 0.2, 0.4, 0.8, 1.6, None):
            try:
                (tmp / TOP).replace(staging)
                break
            except PermissionError as exc:
                if delay is None:
                    raise UpdateError("更新暫存資料夾無法更名，請關閉正在使用該資料夾的程式後重試。") from exc
                time.sleep(delay)
        shutil.rmtree(tmp, ignore_errors=True)
        return staging

    # ---- hand over to update.ps1 ---------------------------------------------------
    def apply(self, url: str) -> None:
        reason = self.blocked_reason()
        if reason:
            raise UpdateError(reason)
        if self.download["status"] != "ready":
            raise UpdateError("更新檔還沒下載完成。")
        staging = self.work / "staging"
        if not (staging / "app" / "server.py").is_file():
            self.download.update(status="idle")
            raise UpdateError("暫存的更新檔不見了，請重新下載。")
        version = self.download["version"]
        notes = self.latest["notes"] if self.latest and self.latest["version"] == version else []
        script = self.work / "update.ps1"
        shutil.copyfile(self.app_dir / "update.ps1", script)  # app/ is about to be moved away
        plan = {
            "root": str(self.root), "staging": str(staging), "backup": str(self.work / "backup"),
            "from": self.version, "to": version, "url": url, "pid": os.getpid(),
            "data_dir": str(self.data_dir), "outcome": str(self.outcome_file),
            "log": str(self.data_dir / "logs" / "update.log"), "root_files": self._root_files(staging),
        }
        plan_file = self.work / "plan.json"
        plan_file.write_text(json.dumps(plan, ensure_ascii=False, indent=1), "utf-8")
        self.outcome_file.unlink(missing_ok=True)
        self.pending_file.write_text(json.dumps({"from": self.version, "to": version, "notes": notes,
                                                 "started_at": time.time()}, ensure_ascii=False), "utf-8")
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 7 if os.environ.get("PDF_TRANSLATOR_UPDATE_WINDOW") == "min" else 1
        try:
            subprocess.Popen(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-Plan", str(plan_file)],
                cwd=str(self.work), env=self._child_env(), startupinfo=startup, close_fds=True,
                creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as exc:
            self.pending_file.unlink(missing_ok=True)
            raise UpdateError("無法啟動更新程式，請改用手動更新。") from exc
        self.applying = True
        logger.warning("Handing over to update.ps1: %s -> %s", self.version, version)

    @staticmethod
    def _root_files(staging: Path) -> list[str]:
        # A newer release may ship extra top-level files this version does not know about.
        shipped = {p.name for p in staging.iterdir() if p.is_file()}
        return sorted((set(ROOT_FILES) | shipped) - {"data", "runtime", "app"})

    @staticmethod
    def _child_env() -> dict[str, str]:
        env = dict(os.environ)
        for name in ("PDF_TRANSLATOR_LAUNCH_ID", "PDF_TRANSLATOR_CONSOLE_LOG",
                     "PDF_TRANSLATOR_NO_BROWSER", "PDF_TRANSLATOR_ASSETS_READY"):
            env.pop(name, None)
        # server.py points the home folder into runtime/; give the launcher the real one.
        for name in ("USERPROFILE", "HOME"):
            original = os.environ.get(f"PDF_TRANSLATOR_ORIG_{name}")
            if original is None:
                continue
            if original:
                env[name] = original
            else:
                env.pop(name, None)
        return env

    # ---- outcome of the last update -------------------------------------------------
    def read_result(self) -> dict[str, Any] | None:
        try:
            pending = json.loads(self.pending_file.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        try:
            outcome = json.loads(self.outcome_file.read_text("utf-8-sig"))
        except (OSError, ValueError):
            outcome = {}
        if outcome.get("to") != pending.get("to"):
            outcome = {}
        result = {"from": pending.get("from"), "to": pending.get("to"), "notes": pending.get("notes") or [],
                  "message": outcome.get("message") or "", "at": outcome.get("at") or pending.get("started_at")}
        if outcome:
            result["status"] = "ok" if outcome.get("ok") and self.version == pending.get("to") else "failed"
            if result["status"] == "failed" and not result["message"]:
                result["message"] = "新版沒有正常啟動，已還原。"
        elif self.version == pending.get("to"):
            result["status"] = "ok"
        elif self.applying:
            result["status"] = "running"
        else:
            result["status"] = "failed"
            result["message"] = "更新程式沒有執行完成，目前仍是舊版。詳細紀錄在 data\\logs\\update.log。"
        return result

    def dismiss_result(self) -> None:
        self.pending_file.unlink(missing_ok=True)
        self.outcome_file.unlink(missing_ok=True)

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
