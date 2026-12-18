"""Offline tests for optional glossary extraction, with real loopback connections."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import library
import terms


class GlossaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, PDF_TRANSLATOR_DATA=tmp.name))
        lib = library.Library(Path(tmp.name))
        self.doc = "ab12ab12ab12"
        lib.dir(self.doc).mkdir(exist_ok=True)
        self.job = {"model": "test", "profile_id": "demo", "lang_in": "en"}
        lib.docs[self.doc] = {"id": self.doc, "job": self.job}
        self.seen = 0
        self.closed = 0
        self.respond = False
        self.started = asyncio.Event()
        self.drained = asyncio.Event()
        server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        port = server.sockets[0].getsockname()[1]
        self.service = terms.Service(f"http://127.0.0.1:{port}/v1", None, "test", None, 8)
        self.manager = library.JobManager(lib, None, asyncio.Event(), None, lambda _: self.service)
        self.enterContext(patch.object(terms, "page_texts", return_value={i: "term " * 5000 for i in range(10)}))

    async def handle(self, reader, writer):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            size = int(headers.lower().split(b"content-length: ")[1].split(b"\r")[0])
            await reader.readexactly(size)
            self.seen += 1
            if self.seen == 8:
                self.started.set()
            if self.respond:
                content = json.dumps([{"src": "term", "tgt": "術語"}])
                body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                await writer.drain()
            else:
                await reader.read()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            self.closed += 1
            if self.closed == 8:
                self.drained.set()

    async def run_glossary(self):
        return await self.manager._glossary(self.doc, self.job, list(range(1, 11)), "Paper", {})

    async def test_cancel(self):
        task = asyncio.create_task(self.run_glossary())
        await asyncio.wait_for(self.started.wait(), 5)
        self.assertIn("0/10", self.job["stage"])
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(self.drained.wait(), 2)
        self.assertEqual((self.seen, self.service.requests), (8, 8))

    async def test_timeout(self):
        with patch.object(terms, "GLOSSARY_TIMEOUT", 1.5):
            self.assertIsNone(await asyncio.wait_for(self.run_glossary(), 5))
        await asyncio.wait_for(self.drained.wait(), 2)
        self.assertIn("逾時", self.job["glossary_note"])
        self.assertEqual((self.seen, self.service.requests), (8, 8))

    async def test_enabled_and_cached(self):
        self.respond = True
        path = await self.run_glossary()
        self.assertTrue(path.exists())
        self.assertEqual(self.job["glossary_terms"], 1)
        self.assertIn("10/10", self.job["stage"])
        self.assertEqual(await self.run_glossary(), path)
        self.assertEqual(self.service.requests, 10)
        self.job["model"] = "other"
        self.assertNotEqual(await self.run_glossary(), path)
        self.assertEqual(self.service.requests, 20)

    async def test_disabled(self):
        self.manager.term_service = lambda _: None
        self.assertIsNone(await self.run_glossary())
        self.assertEqual(self.seen, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
