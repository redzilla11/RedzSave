import asyncio
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastapi import HTTPException
from backend.main import app
from backend.jobs import Jobs, Job, SLOTS, QUEUE
from backend.quota import Quota, QuotaError
from backend.sources import platform, public_addresses, allowed_destination, identify


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"DATA_DIR": self.folder.name, "QUOTA_URL": "", "REDZSAVE_PLATFORMS":"mdn,commons"})
        self.env.start()
        self.api = TestClient(app)
        self.api.__enter__()

    def tearDown(self):
        self.api.__exit__(None,None,None)
        self.env.stop()
        self.folder.cleanup()

    def test_sources(self):
        for url in ["http://localhost", "https://example.org/video", "https://[::1]/"]:
            self.assertEqual(self.api.post("/api/jobs",json={"url":url}).status_code,422)
        self.assertEqual(platform("https://vm.tiktok.com/abc/"),"TikTok")
        self.assertEqual(platform("https://pin.it/abc"),"Pinterest")

    def test_rate(self):
        for _ in range(120):
            self.assertEqual(self.api.get("/api/health").status_code,200)
        self.assertEqual(self.api.get("/api/health").status_code,429)

    def test_size(self):
        self.assertEqual(self.api.post("/api/jobs",content=b"a"*4100).status_code,413)

    def test_quota_restart(self):
        root=Path(self.folder.name)
        asyncio.run(Quota(root,10).reserve(7))
        with self.assertRaises(QuotaError):
            asyncio.run(Quota(root,10).reserve(4))

    def test_queue_bound(self):
        root=Path(self.folder.name)
        pool=Jobs(root)
        for i in range(SLOTS+QUEUE):
            pool.jobs[str(i)]=Job(str(i),"","",root)
        with self.assertRaises(HTTPException) as e:
            pool.room()
        self.assertEqual(e.exception.status_code,429)

    def test_address_policy(self):
        source = identify("https://developer.mozilla.org/shared-assets/videos/flower.mp4")
        with self.assertRaises(ValueError):
            allowed_destination("https://example.com/file", source)
        for family, addr in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"), (socket.AF_INET, "192.168.5.1")):
            records = [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addr, 443))]
            with patch("socket.getaddrinfo", return_value=records), self.assertRaises(ValueError):
                public_addresses("test.invalid")
