"""No external network or profile required. Exercise asset start, retry and recovery."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, PDF_TRANSLATOR_DATA=tmp.name))
        import app_main
        self.app = app_main
        self.enterContext(patch.dict(app_main.engine_state))
        self.enterContext(patch.object(app_main, "RETRY_DELAYS", (0, 0, 0)))
        self.state = SimpleNamespace(engine_ready=asyncio.Event(), download_task=None)
        self.request = SimpleNamespace(app=SimpleNamespace(state=self.state))

    async def test_transient_failure(self):
        app = self.app
        with patch.object(app, "_prepare_assets", side_effect=[OSError(), TimeoutError(), None]) as call:
            app._start_warmup(self.state)
            await self.state.download_task
            self.assertTrue(self.state.engine_ready.is_set())
            self.assertEqual(call.await_count, 3)
            self.assertIsNone(app.engine_state["error"])

    async def test_manual_retry_once_and_same_job(self):
        app = self.app
        doc = {"job": {"status": "running", "stage": "正在下載"}}
        with patch.object(app, "_prepare_assets", side_effect=TimeoutError) as call:
            app._start_warmup(self.state)
            await self.state.download_task
            self.assertEqual(call.await_count, 4)
            self.assertFalse(self.state.engine_ready.is_set())
            for status in ("queued", "running"):
                job = app._download_status({"job": {"status": status}})["job"]
                self.assertEqual(job["status"], "download_failed")
                self.assertIn("失敗", job["stage"])
            cancelled = {"job": {"status": "cancelled"}}
            self.assertIs(app._download_status(cancelled), cancelled)
        gate = asyncio.Event()
        with patch.object(app, "_prepare_assets", side_effect=gate.wait) as call:
            await asyncio.gather(*(app.engine_retry(self.request) for _ in range(8)))
            self.assertEqual(app._download_status(doc)["job"]["status"], "preparing")
            gate.set()
            await self.state.download_task
            await app.engine_retry(self.request)
            self.assertEqual(call.await_count, 1)
            self.assertTrue(self.state.engine_ready.is_set())
            self.assertIs(app._download_status(doc), doc)

    async def test_hung_download_is_reaped(self):
        app = self.app
        child = SimpleNamespace(returncode=None)
        child.wait = AsyncMock(side_effect=[asyncio.CancelledError(), 1])
        with patch.object(child, "kill", create=True) as kill, \
             patch.object(asyncio, "create_subprocess_exec", return_value=child):
            with self.assertRaises(asyncio.CancelledError):
                await app._prepare_assets()
            kill.assert_called_once()
            self.assertEqual(child.wait.await_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
