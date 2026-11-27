"""Exercise a running service against an operator-approved public Pinterest URL."""
import hashlib
import os
import subprocess
import tempfile
import time
from pathlib import Path

import httpx

URL = os.environ["TEST_POST"]
BASE = os.environ.get("SMOKE_API", "http://127.0.0.1:8000") + "/api"
client = httpx.Client(trust_env=False,timeout=40)

def finished(job):
    until = time.monotonic() + 240
    while time.monotonic() < until:
        res = client.get(job)
        res.raise_for_status()
        state = res.json()
        if state["state"] == "error":
            raise RuntimeError(state["error"])
        if state["state"] in ("options","ready"):
            return state
        time.sleep(1)
    raise TimeoutError("job did not finish")

for _ in range(30):
    try:
        client.get(BASE+"/health").raise_for_status()
        break
    except httpx.HTTPError:
        time.sleep(1)
res = client.post(BASE+"/jobs",json={"url":URL})
res.raise_for_status()
job = BASE + "/jobs/" + res.json()["id"]
info = finished(job)["info"]
choice = next(o for o in info["options"] if o["format"]=="mp4")
client.post(job+"/prepare",json={"option":choice["id"]}).raise_for_status()
finished(job)
file = client.get(job+"/file")
file.raise_for_status()
with tempfile.TemporaryDirectory() as td:
    path = Path(td)/"verified.mp4"
    path.write_bytes(file.content)
    subprocess.run([os.environ.get("FFPROBE","ffprobe"),"-v","error","-show_entries","stream=codec_name,width,height:format=duration,size","-of","json",str(path)],check=True)
print("SHA-256", hashlib.sha256(file.content).hexdigest(),flush=True)
