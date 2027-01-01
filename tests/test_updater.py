"""No network required. Release selection, download verification, zip validation and result reporting."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import updater as U  # noqa: E402

ZIP_NAME = "pdf-bilingual-translator-v{}-windows.zip"


class FakeConfig:
    def __init__(self):
        self.prefs = {}

    def pref(self, name, default=None):
        return self.prefs.get(name, default)

    def set_pref(self, name, value):
        self.prefs[name] = value


def release_zip(version="1.2.0", extra=None, drop=None, app_version=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for req in U.REQUIRED:
            if req == drop:
                continue
            body = f'APP_VERSION = "{app_version or version}"\n' if req == "app/app_main.py" else "x"
            z.writestr(f"{U.TOP}/{req}", body)
        for name, body in (extra or {}).items():
            z.writestr(name, body)
    return buf.getvalue()


def release(version, body="", assets=None, **kw):
    return {"tag_name": f"v{version}", "body": body, "published_at": "2026-12-20T00:00:00Z",
            "html_url": f"https://github.com/{U.REPO}/releases/tag/v{version}", "assets": assets or [], **kw}


def asset(version, data, digest=True):
    out = {"name": ZIP_NAME.format(version), "size": len(data),
           "browser_download_url": f"https://github.com/{U.REPO}/releases/download/v{version}/{ZIP_NAME.format(version)}"}
    if digest:
        out["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    return out


class UpdaterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "app").mkdir()
        (self.root / "app" / "update.ps1").write_text("#", "utf-8")
        (self.root / "runtime" / "venv").mkdir(parents=True)
        (self.root / "data").mkdir()
        self.up = U.Updater(version="1.1.1", root=self.root, app_dir=self.root / "app",
                            data_dir=self.root / "data", config=FakeConfig())
        self.routes = {}

    def serve(self):
        def handler(request):
            body = self.routes.get(str(request.url))
            if body is None:
                return httpx.Response(404)
            if isinstance(body, httpx.Response):
                return body
            return httpx.Response(200, json=body) if not isinstance(body, bytes) else httpx.Response(200, content=body)
        transport = httpx.MockTransport(handler)
        return patch.object(self.up, "_client", lambda timeout: httpx.AsyncClient(transport=transport, follow_redirects=True))

    # ---- selection --------------------------------------------------------------
    async def test_patch_upgrade_from_110_and_no_repeat_offer(self):
        data = release_zip('1.1.1')
        package = asset('1.1.1', data)
        notes = '改善數學式顯示，測試 App 內更新。'
        self.routes[U.RELEASES_API] = [
            release('1.1.2', draft=True), release('1.1.2', prerelease=True),
            release('1.1.1', f'<!-- app-changelog -->{notes}<!-- /app-changelog -->', [package]),
            release('1.1.0')]
        self.routes[package['browser_download_url']] = data
        self.up.version = '1.1.0'
        with self.serve():
            latest = (await self.up.check())['latest']
            self.assertEqual(latest['version'], '1.1.1')
            self.assertEqual([x['notes'] for x in latest['notes']], [notes])
            self.up.start_download()
            await self.up._task
            self.assertEqual(self.up.download['status'], 'ready')
            self.up.version = '1.1.1'
            self.assertIsNone((await self.up.check())['latest'])

    async def test_picks_newest_and_collects_notes_of_every_newer_release(self):
        data = release_zip("1.3.0")
        self.routes[U.RELEASES_API] = [
            release("1.4.0", "beta", prerelease=True),
            release("1.3.0", "intro <!-- app-changelog -->\n### Fixes\n- three\n<!-- /app-changelog --> ### Checksum",
                    [asset("1.3.0", data)]),
            release("1.2.0", "- two"),
            release("1.1.1", "- current"),
            release("1.0.0", "- old"),
        ]
        with self.serve():
            s = await self.up.check()
        self.assertIsNone(s["error"])
        self.assertEqual(s["latest"]["version"], "1.3.0")
        self.assertEqual([n["version"] for n in s["latest"]["notes"]], ["1.3.0", "1.2.0"])
        self.assertEqual(s["latest"]["notes"][0]["notes"], "### Fixes\n- three")
        self.assertEqual(s["latest"]["asset"]["sha256"], hashlib.sha256(data).hexdigest())

    async def test_up_to_date_and_network_error(self):
        self.routes[U.RELEASES_API] = [release("1.1.1"), release("1.0.1")]
        with self.serve():
            s = await self.up.check()
        self.assertIsNone(s["latest"])
        self.assertIsNotNone(s["checked_at"])
        self.routes[U.RELEASES_API] = httpx.Response(500)
        with self.serve():
            s = await self.up.check()
        self.assertIn("GitHub", s["error"])

    def test_checksum_from_release_body_for_older_releases(self):
        data = b"zip"
        a = asset("1.2.0", data, digest=False)
        body = f"### Checksum\n- `{a['name']}` SHA-256: `{hashlib.sha256(data).hexdigest().upper()}`"
        self.assertEqual(U.asset_sha256(a, body), hashlib.sha256(data).hexdigest())
        self.assertIsNone(U.asset_sha256(a, "no checksum"))

    def test_untrusted_hosts(self):
        self.assertTrue(self.up._trusted("https://objects.githubusercontent.com/x"))
        self.assertFalse(self.up._trusted("http://github.com/x"))
        self.assertFalse(self.up._trusted("https://github.com.evil.example/x"))
        self.assertFalse(self.up._trusted("http://127.0.0.1:9/x"))

    # ---- download, verify, stage ---------------------------------------------------
    async def _download(self, data, published=None):
        a = asset("1.2.0", data)
        if published:
            a["digest"] = "sha256:" + published
        self.routes[U.RELEASES_API] = [release("1.2.0", assets=[a])]
        self.routes[a["browser_download_url"]] = data
        with self.serve():
            await self.up.check()
            self.up.start_download()
            await self.up._task
        return self.up.download

    async def test_download_verifies_and_stages(self):
        d = await self._download(release_zip("1.2.0", extra={f"{U.TOP}/NEW.txt": "n"}))
        self.assertEqual(d["status"], "ready", d)
        staging = self.root / "runtime" / "update" / "staging"
        self.assertTrue((staging / "app" / "server.py").is_file())
        self.assertIn("NEW.txt", U.Updater._root_files(staging))
        self.assertFalse(any(p.suffix in (".zip", ".part") for p in staging.parent.iterdir()))

    async def test_transient_lock_after_extraction(self):
        real_replace = Path.replace
        attempts = []

        def locked_once(path, target):
            if path.name == U.TOP:
                attempts.append(path)
                if len(attempts) == 1:
                    raise PermissionError("sharing violation")
            return real_replace(path, target)

        with patch.object(Path, "replace", locked_once):
            result = await self._download(release_zip("1.2.0"))
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(attempts), 2)

    async def test_hash_mismatch_is_rejected(self):
        d = await self._download(release_zip("1.2.0"), published="0" * 64)
        self.assertEqual(d["status"], "error")
        self.assertIn("SHA-256", d["error"])
        self.assertFalse((self.root / "runtime" / "update" / "staging").exists())

    async def test_bad_archives_are_rejected(self):
        cases = {
            "traversal": release_zip("1.2.0", extra={f"{U.TOP}/../evil.txt": "x"}),
            "outside": release_zip("1.2.0", extra={"other/evil.txt": "x"}),
            "missing": release_zip("1.2.0", drop="app/server.py"),
            "version": release_zip("1.2.0", app_version="1.1.9"),
            "corrupt": b"PK\x03\x04 not a zip",
        }
        for name, data in cases.items():
            with self.subTest(name):
                self.up.download = {"status": "idle", "received": 0, "total": 0, "error": None, "version": None}
                d = await self._download(data)
                self.assertEqual(d["status"], "error")
                self.assertFalse((self.root / "runtime" / "update" / "staging").exists())

    async def test_missing_checksum_refuses_install(self):
        a = asset("1.2.0", b"x", digest=False)
        self.routes[U.RELEASES_API] = [release("1.2.0", assets=[a])]
        with self.serve():
            await self.up.check()
        with self.assertRaisesRegex(U.UpdateError, "SHA-256"):
            self.up.start_download()

    # ---- guards and results ------------------------------------------------------
    def test_blocked_in_source_checkout_and_while_busy(self):
        if sys.platform != "win32":
            self.skipTest("Windows only")
        self.assertIsNone(self.up.blocked_reason())
        self.up.busy = lambda: "busy"
        self.assertEqual(self.up.blocked_reason(), "busy")
        self.up.busy = lambda: None
        (self.root / ".git").mkdir()
        self.assertIn("git pull", self.up.blocked_reason())

    def test_result_reporting(self):
        pending = self.up.pending_file
        pending.write_text(json.dumps({"from": "1.0.1", "to": "1.1.1", "notes": []}), "utf-8")
        self.assertEqual(self.up.read_result()["status"], "ok")  # running the new version
        pending.write_text(json.dumps({"from": "1.1.0", "to": "1.2.0", "notes": []}), "utf-8")
        self.assertEqual(self.up.read_result()["status"], "failed")  # still old, no outcome
        self.up.outcome_file.write_text(json.dumps({"ok": False, "to": "1.2.0", "message": "restored"}), "utf-8")
        r = self.up.read_result()
        self.assertEqual((r["status"], r["message"]), ("failed", "restored"))
        self.up.dismiss_result()
        self.assertIsNone(self.up.read_result())

    def test_scripts_are_readable_by_windows_powershell(self):
        # Windows PowerShell 5.1 reads BOM-less scripts as ANSI and garbles the Chinese text.
        for script in (Path(__file__).resolve().parents[1] / "app").glob("*.ps1"):
            with self.subTest(script.name):
                self.assertTrue(script.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_skip_preference(self):
        self.up.latest = {"version": "1.2.0", "notes": [], "asset": None}
        self.up.set_prefs({"skip": "1.2.0", "auto": False})
        self.assertTrue(self.up.status()["skipped"])
        self.assertFalse(self.up.auto)
        self.up.set_prefs({"skip": None})
        self.assertFalse(self.up.summary()["skipped"])


if __name__ == "__main__":
    unittest.main()
