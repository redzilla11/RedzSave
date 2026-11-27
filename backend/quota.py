"""Reserve response bytes before sending them. A disconnect never refunds a reservation."""
from contextlib import closing
import asyncio
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx


class QuotaError(Exception):
    def __init__(self, code):
        self.code = code


class Quota:
    def __init__(self, root: Path, limit: int):
        self.path = root / "traffic.sqlite"
        self.limit = limit
        self.remote = os.getenv("QUOTA_URL", "")
        self.secret = os.getenv("QUOTA_SECRET", "")
        self.credit = 0
        self.month = ""
        self.lock = asyncio.Lock()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS traffic (month TEXT PRIMARY KEY, bytes INTEGER NOT NULL)")

    async def reserve(self, count: int):
        async with self.lock:
            month = datetime.now(timezone.utc).strftime("%Y-%m")
            if self.month != month:
                self.credit = 0
                self.month = month
            if os.getenv("RENDER") and not self.remote:
                raise QuotaError("unavailable")
            with closing(sqlite3.connect(self.path)) as db, db:
                row = db.execute("SELECT bytes FROM traffic WHERE month=?", (month,)).fetchone()
                if count + (row[0] if row else 0) > self.limit:
                    raise QuotaError("quota")
            if self.remote:
                if not self.remote.startswith("https://") or len(self.secret) < 32:
                    raise QuotaError("unavailable")
                if self.credit < count:
                    try:
                        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                            while self.credit < count:
                                res = await client.post(self.remote, headers={"Authorization": "Bearer " + self.secret})
                                if res.status_code == 429:
                                    raise QuotaError("quota")
                                res.raise_for_status()
                                lease = res.json()
                                if lease["month"] != month or lease["bytes"] != 25_000_000:
                                    raise ValueError("invalid lease")
                                self.credit += lease["bytes"]
                    except (ValueError, KeyError, httpx.HTTPError) as exc:
                        raise QuotaError("unavailable") from exc
                self.credit -= count
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT INTO traffic VALUES (?,?) ON CONFLICT(month) DO UPDATE SET bytes=bytes+excluded.bytes", (month,count))

