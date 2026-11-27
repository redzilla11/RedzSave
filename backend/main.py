import asyncio
import contextlib
import hashlib
import os
import secrets
import shutil
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .jobs import Jobs, MAX_BYTES, MAX_DURATION
from .quota import QuotaError
from .sources import enabled_platforms, platform


@asynccontextmanager
async def lifespan(app):
    app.state.pool = Jobs(Path(os.getenv("DATA_DIR", ".data")).resolve())
    app.state.clients = {}
    app.state.salt = secrets.token_bytes(32)
    sweeper = asyncio.create_task(app.state.pool.sweep())
    try:
        yield
    finally:
        sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper
        for job in list(app.state.pool.jobs.values()):
            await app.state.pool.discard(job)


app = FastAPI(title="RedzSave", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
origins = [s.strip() for s in os.getenv("CORS_ORIGINS","http://localhost:5173,http://127.0.0.1:5173").split(",") if s.strip()]


class BodyLimits:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST":
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > 4096:
                    await JSONResponse({"detail":"limit"},413)(scope,receive,send)
                    return
                if not message.get("more_body"):
                    break
            consumed = False
            async def replay():
                nonlocal consumed
                if consumed:
                    return await receive()
                consumed = True
                return {"type":"http.request","body":bytes(body),"more_body":False}
            return await self.app(scope,replay,send)
        await self.app(scope,receive,send)


@app.middleware("http")
async def guard(request: Request, call_next):
    peer = request.client.host if request.client else "unknown"
    owner = hashlib.blake2s(peer.encode(), key=app.state.salt).hexdigest()
    request.state.owner = owner
    clients = app.state.clients
    now = time.monotonic()
    if len(clients) >= 1024:
        for key in list(clients):
            if clients[key][-1] < now - 60:
                del clients[key]
    ticks = clients.get(owner)
    if ticks is None and len(clients) < 1024:
        ticks = clients[owner] = deque()
    if ticks is not None:
        while ticks and ticks[0] < now-60:
            ticks.popleft()
    if ticks is None or len(ticks) >= 120:
        res = JSONResponse({"detail":"rate"},429,headers={"Retry-After":"60"})
    else:
        ticks.append(now)
        res = await call_next(request)
    for key, value in {"X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer","Cache-Control":"no-store",
        "Content-Security-Policy":"default-src 'none'; frame-ancestors 'none'","X-Frame-Options":"DENY",
        "Strict-Transport-Security":"max-age=31536000"}.items():
        res.headers[key] = value
    if not request.url.path.startswith("/api/"):
        res.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'"
    return res


app.add_middleware(BodyLimits)
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET","POST","DELETE"],
                   allow_headers=["Content-Type"], expose_headers=["Content-Length","Content-Disposition"])


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8,max_length=2048)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    option: str = Field(min_length=1,max_length=128)


def get_job(token):
    job = app.state.pool.jobs.get(token)
    if not job:
        raise HTTPException(404,"expired")
    return job


def status(job):
    return dict(id=job.id,state=job.state,progress=job.progress,info=job.info,error=job.error)


@app.get("/api/health")
async def health():
    return {"status":"ok","platforms":enabled_platforms(),"max_bytes":MAX_BYTES,"max_duration":MAX_DURATION}


@app.post("/api/jobs", status_code=202)
async def create(body:Link, request:Request):
    try:
        name = platform(body.url)
        if name not in enabled_platforms():
            raise ValueError()
    except ValueError:
        raise HTTPException(422,"unsupported")
    return status(app.state.pool.new(body.url,request.state.owner))


@app.get("/api/jobs/{token}")
async def poll(token:str):
    return status(get_job(token))


@app.post("/api/jobs/{token}/prepare", status_code=202)
async def prepare(token:str, body:Choice):
    job = get_job(token)
    if job.state != "options":
        raise HTTPException(409,"state")
    if body.option not in {opt["id"] for opt in job.info["options"]}:
        raise HTTPException(422,"option")
    app.state.pool.room()
    job.option = body.option
    app.state.pool.schedule(job,"prepare")
    return status(job)


@app.delete("/api/jobs/{token}", status_code=204)
async def cancel(token:str):
    await app.state.pool.discard(get_job(token))
    return Response(status_code=204)


@app.exception_handler(QuotaError)
async def quota_error(request, exc):
    return JSONResponse({"detail":exc.code},429 if exc.code == "quota" else 503)


@app.get("/api/jobs/{token}/thumbnail")
async def thumbnail(token:str):
    job = get_job(token)
    path = job.folder / "thumb.jpg"
    if not job.info or not job.info.get("thumbnail") or not path.is_file():
        raise HTTPException(404,"source")
    size = path.stat().st_size
    if size > 500_000:
        raise HTTPException(413,"limit")
    data = path.read_bytes()
    await app.state.pool.quota.reserve(size)
    return Response(data,media_type="image/jpeg")


@app.get("/api/jobs/{token}/file")
async def download(token:str):
    job = get_job(token)
    if job.state != "ready" or not job.file:
        raise HTTPException(409,"state")
    size = job.file.stat().st_size
    job.state = "reserving"
    try:
        await app.state.pool.quota.reserve(size)
        if job.cancel_stream:
            job.state = "ready"
            await app.state.pool.discard(job)
            raise HTTPException(410, "expired")
        stream = job.file.open("rb")
    except BaseException:
        job.state = "ready"
        raise
    job.state = "streaming"
    name = "".join(c for c in job.info["title"] if c.isalnum() or c in " _-").strip()[:75] or "RedzSave"
    ext = job.file.suffix
    async def chunks():
        try:
            async with asyncio.timeout(600):
                while not job.cancel_stream and (chunk := stream.read(128*1024)):
                    yield chunk
                    await asyncio.sleep(0)
        finally:
            stream.close()
            job.state = "done"
            job.updated = time.monotonic()
            shutil.rmtree(job.folder,ignore_errors=True)
    return StreamingResponse(chunks(),media_type={".mp4":"video/mp4",".webm":"video/webm",".mp3":"audio/mpeg"}[ext],
        headers={"Content-Length":str(size),"Content-Disposition":"attachment; filename=RedzSave"+ext+"; filename*=UTF-8''"+quote(name+ext,safe="")})


from fastapi.staticfiles import StaticFiles
web = Path(__file__).resolve().parents[1] / "frontend" / "dist"
if web.is_dir():
    app.mount("/", StaticFiles(directory=web, html=True), name="frontend")

