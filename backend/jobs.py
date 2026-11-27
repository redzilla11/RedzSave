import asyncio
import contextlib
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException

from .quota import Quota

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = min(100_000_000, max(1, int(os.getenv("MAX_BYTES", "100000000"))))
MAX_DURATION = max(1, int(os.getenv("MAX_DURATION", "600")))
TTL = int(os.getenv("JOB_TTL", "300"))
TIMEOUT = int(os.getenv("JOB_TIMEOUT", "180"))
SLOTS = max(1, min(4, int(os.getenv("WORKERS", "1"))))
QUEUE = max(1, min(32, int(os.getenv("QUEUE_LIMIT", "6"))))


@dataclass
class Job:
    id: str
    url: str
    owner: str
    folder: Path
    state: str = "queued"
    updated: float = field(default_factory=time.monotonic)
    progress: float | None = None
    info: dict | None = None
    error: str | None = None
    file: Path | None = None
    op: asyncio.Task | None = None
    option: str | None = None
    cancel_stream: bool = False


async def kill_tree(proc):
    if os.name == "nt":
        if proc.returncode is None:
            killer = await asyncio.create_subprocess_exec("taskkill", "/T", "/F", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await killer.wait()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    await proc.wait()


class Jobs:
    def __init__(self, data):
        data.mkdir(parents=True, exist_ok=True)
        self.root = data / "jobs"
        self.root.mkdir(exist_ok=True)
        for folder in self.root.glob("job-*"):
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
        self.jobs = {}
        self.slots = asyncio.Semaphore(SLOTS)
        self.quota = Quota(data, int(os.getenv("MONTHLY_BYTES", "3000000000")))

    def room(self):
        if sum(j.state in ("queued","analyzing","preparing") for j in self.jobs.values()) >= SLOTS + QUEUE:
            raise HTTPException(429, "queue")
        if shutil.disk_usage(self.root).free < 4 * MAX_BYTES:
            raise HTTPException(503, "disk")

    def new(self, url, owner):
        self.room()
        if len(self.jobs) >= 64 or sum(j.owner == owner and j.state not in ("error","done") for j in self.jobs.values()) >= 3:
            raise HTTPException(429, "rate")
        job = Job(secrets.token_urlsafe(32), url, owner, Path(tempfile.mkdtemp(prefix="job-", dir=self.root)))
        self.jobs[job.id] = job
        self.schedule(job, "analyze")
        return job

    def schedule(self, job, action):
        job.progress = None
        job.state = "queued"
        job.updated = time.monotonic()
        job.op = asyncio.create_task(self.run(job, action))

    async def run(self, job, action):
        try:
            async with self.slots:
                job.state = "analyzing" if action == "analyze" else "preparing"
                async with asyncio.timeout(TIMEOUT):
                    await self.worker(job, action)
        except TimeoutError:
            job.state, job.error = "error", "timeout"
        except Exception:
            job.state, job.error = "error", "source"
        finally:
            job.updated = time.monotonic()
            if job.state == "error":
                shutil.rmtree(job.folder, ignore_errors=True)

    async def worker(self, job, action):
        env = {k:v for k,v in os.environ.items() if k.upper() in {
            "PATH","SYSTEMROOT","WINDIR","TEMP","TMP","TMPDIR","LANG","SSL_CERT_FILE","FFMPEG","FFPROBE","REDZSAVE_PLATFORMS","REDZSAVE_AUTHORIZED_MEDIA","REDZSAVE_APPROVED_POSTS","COMSPEC","PATHEXT","SYSTEMDRIVE"}}
        env["PYTHONUTF8"] = "1"
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "backend.worker",
            cwd=ROOT, env=env, start_new_session=os.name != "nt",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            payload = dict(action=action, url=job.url, folder=str(job.folder.resolve()), option=job.option,
                           max_bytes=MAX_BYTES, max_duration=MAX_DURATION)
            proc.stdin.write(json.dumps(payload).encode())
            await proc.stdin.drain()
            proc.stdin.close()
            result = None
            async for line in proc.stdout:
                event = json.loads(line)
                if "error" in event:
                    job.state, job.error = "error", event["error"]
                    return
                if "progress" in event:
                    job.progress = max(0, min(100, float(event["progress"])))
                result = event.get("result", result)
            if await proc.wait() or not isinstance(result, dict):
                raise ValueError("worker failed")
            if action == "analyze":
                job.info, job.state = result, "options"
            else:
                name = result["file"]
                file = job.folder / name
                if name not in ("output.mp4","output.webm","output.mp3") or not file.is_file() or not 0 < file.stat().st_size <= MAX_BYTES:
                    raise ValueError("invalid output")
                job.file, job.state = file, "ready"
        finally:
            await kill_tree(proc)

    async def discard(self, job):
        if job.state in ("streaming","reserving"):
            job.cancel_stream = True
            return
        self.jobs.pop(job.id, None)
        if job.op and not job.op.done():
            job.op.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job.op
        shutil.rmtree(job.folder, ignore_errors=True)

    async def sweep(self):
        while True:
            await asyncio.sleep(10)
            for job in list(self.jobs.values()):
                if job.state not in ("queued","analyzing","preparing","streaming","reserving") and time.monotonic()-job.updated > TTL:
                    await self.discard(job)


