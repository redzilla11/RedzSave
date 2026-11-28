"""One bounded media task. All outbound bytes travel through sources.response."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit, urljoin

from .sources import LimitError, allowed_destination, enabled_platforms, identify, read_limited, response


class Unavailable(Exception):
    pass


def emit(**event):
    print(json.dumps(event, ensure_ascii=True, allow_nan=False), flush=True)


def text_data(source, url, limit=2_000_000):
    with response(source, url) as (r, _):
        if r.status != 200:
            raise Unavailable()
        return read_limited(r, limit)


def fetch(source, url, destination, limit, progress=None):
    used = 0
    with response(source, url) as (r, _):
        if r.status != 200:
            raise Unavailable()
        length = r.getheader("Content-Length")
        total = int(length) if length is not None else 0
        if total > limit:
            raise LimitError()
        with destination.open("wb") as f:
            while block := r.read(min(65536, limit - used + 1)):
                used += len(block)
                if used > limit:
                    raise LimitError()
                f.write(block)
                if total and progress:
                    progress(used, total)
        if not used or total and used != total:
            raise Unavailable()
    return used


def input_args(path, ext):
    # A fixed demuxer prevents a renamed playlist from introducing further inputs.
    demux = "mov" if ext in ("mp4", "mov", "m4a") else "matroska"
    return ["-protocol_whitelist", "file", "-f", demux, "-threads", "1", "-i", str(path)]


def run_media(tool, args, timeout=40):
    cmd = [os.getenv(tool.upper()) or tool, "-v", "error", *args]
    run = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=timeout, check=True)
    return run.stdout


def probe(path, ext, max_duration):
    data = json.loads(run_media("ffprobe", ["-show_entries", "format=duration:stream=codec_type,codec_name,height,width,duration,codec_tag_string",
                                          "-of", "json", *input_args(path, ext)]))
    streams = data["streams"]
    duration = float(data.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or not 0 < duration <= max_duration + 0.05:
        raise LimitError()
    for s in streams:
        if s.get("codec_tag_string") in ("encv", "enca") or s.get("codec_name") in ("none", "unknown"):
            raise Unavailable()
        if int(s.get("width") or 0) * int(s.get("height") or 0) > 4096 * 2304:
            raise LimitError()
    return streams, duration


def thumbnail(path, ext, folder):
    try:
        run_media("ffmpeg", ["-nostdin", "-y", *input_args(path, ext), "-map", "0:v:0",
                             "-frames:v", "1", "-vf", "scale=400:-2", "-threads", "1", str(folder / "thumb.jpg")], 12)
    except (OSError, subprocess.SubprocessError):
        pass


def rendition(url, fmt, height, size=None, audio=True, ident=None, audio_track=None):
    item = {"url": url, "format": fmt, "height": int(height), "size": size, "audio": audio}
    if audio_track:
        item["track"] = audio_track
    item["id"] = ident or f"{fmt}-{height}"
    return item


def direct(source, url, folder, limit, max_duration):
    temp = folder / "analysis.media"
    try:
        size = fetch(source, url, temp, limit)
        with temp.open("rb") as media:
            signature = media.read(16)
        if signature[4:8] == b"ftyp":
            ext = "mp4"
        elif signature.startswith(bytes.fromhex("1a45dfa3")):
            ext = "webm"
        else:
            raise Unavailable()
        streams, duration = probe(temp, ext, max_duration)
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        if not video:
            raise Unavailable()
        thumbnail(temp, ext, folder)
        option = rendition(url, ext, video["height"], size, any(s.get("codec_type") == "audio" for s in streams))
        return duration, [option]
    finally:
        temp.unlink(missing_ok=True)


def commons(source, url, folder, limit, max_duration):
    path = urlsplit(url).path
    title = unquote(path.rsplit("/", 1)[-1]).removeprefix("File:").replace("_", " ")
    if "/" in title or "\\" in title or len(title) > 255:
        raise Unavailable()
    query = urlencode({"action": "query", "format": "json", "prop": "videoinfo",
                        "viprop": "url|size|derivatives", "viurlwidth": 400, "titles": "File:" + title})
    result = json.loads(text_data(source, "https://commons.wikimedia.org/w/api.php?" + query))
    page = next(iter(result.get("query", {}).get("pages", {}).values()), {})
    infos = page.get("videoinfo", [])
    if not infos:
        raise Unavailable()
    info = infos[0]
    thumb = info.get("thumburl", "")
    if thumb:
        try:
            image = text_data(source, thumb, 300_000)
            if image.startswith(b"\xff\xd8\xff") and image.endswith(b"\xff\xd9"):
                (folder / "thumb.jpg").write_bytes(image)
        except (OSError, ValueError, Unavailable, LimitError):
            pass
    original = info["url"]
    if path.startswith("/wikipedia/") and unquote(path) != unquote(urlsplit(original).path):
        raise Unavailable()
    duration = float(info.get("duration") or 0)
    if not math.isfinite(duration) or not 0 < duration <= max_duration:
        raise LimitError()
    options = []
    if 0 < info["size"] <= limit:
        options.append(rendition(original, title.rsplit(".", 1)[-1].lower(), info["height"], info["size"], audio=None))
    for variant in info.get("derivatives", []):
        height = variant.get("height")
        mime = variant.get("type", "").lower()
        if not height or height > info["height"] or height > 2160:
            continue
        if mime.startswith("video/webm") and variant["src"].endswith(".webm"):
            has_audio = any(x in mime for x in ("opus", "vorbis"))
            options.append(rendition(variant["src"], "webm", height, audio=has_audio))
        elif mime.startswith("video/mp4") and variant["src"].endswith(".mp4"):
            options.append(rendition(variant["src"], "mp4", height, audio=None))
    # A rendition that advertises an audio codec also confirms audio for the original.
    if any(o["audio"] for o in options):
        for o in options:
            if o["audio"] is None:
                o["audio"] = True
    if not options:
        raise LimitError()
    return title, duration, options


def resolved_page(source, url):
    host = urlsplit(url).hostname
    short = host in ("vm.tiktok.com", "vt.tiktok.com", "pin.it", "dai.ly", "youtu.be") or urlsplit(url).path.startswith("/t/")
    if short:
        with response(source, url, method="HEAD") as (r, final):
            if r.status != 200 or identify(final) != source:
                raise Unavailable()
            url = final
    return url


class SourceError(Exception):
    pass


def vod_playlist(source, url):
    text = text_data(source, url, 128000).decode("utf-8")
    if not text.startswith("#EXTM3U") or any(tag in text for tag in ("#EXT-X-KEY", "#EXT-X-SESSION-KEY", "#EXT-X-DISCONTINUITY")):
        raise SourceError("protected_playlist")
    return text


def single_cmaf(source, url, suffix, max_duration):
    playlist = vod_playlist(source, url)
    init = re.search(r'^#EXT-X-MAP:URI="([^"]+)"', playlist, re.M)
    segments = {line.strip() for line in playlist.splitlines() if line.strip() and not line.startswith("#")}
    if not init or segments != {init[1]} or "#EXT-X-ENDLIST" not in playlist or not init[1].endswith(suffix):
        raise SourceError("unsupported_playlist")
    duration = sum(float(x) for x in re.findall(r'^#EXTINF:([0-9.]+)', playlist, re.M))
    if not 0 < duration <= max_duration:
        raise LimitError()
    media = urljoin(url, init[1])
    allowed_destination(media, source)
    return media, duration


def pinterest_cmaf(source, master, max_duration, folder, limit):
    playlist = vod_playlist(source, master)
    audio = re.search(r'^#EXT-X-MEDIA:TYPE=AUDIO,.*?URI="([^"]+)"', playlist, re.M)
    if not audio:
        raise SourceError("unsupported_playlist")
    audio_url, _ = single_cmaf(source, urljoin(master, audio[1]), ".cmfa", max_duration)
    variants = re.findall(r'#EXT-X-STREAM-INF:[^\n]*RESOLUTION=\d+x(\d+)[^\n]*\n([^#\s]+)', playlist)
    options = []
    for height, path in variants[:10]:
        if int(height) > 2160:
            continue
        media, duration = single_cmaf(source, urljoin(master, path), ".cmfv", max_duration)
        options.append(rendition(media, "mp4", height, audio_track={"url":audio_url, "format":"m4a"}))
    if not options:
        raise SourceError("unsupported_playlist")
    preview = folder / "preview.media"
    try:
        fetch(source, options[0]["url"], preview, limit)
        probe(preview, "mp4", max_duration)
        thumbnail(preview, "mp4", folder)
    finally:
        preview.unlink(missing_ok=True)
    return duration, options


def public_post(source, url, folder, limit, max_duration):
    url = resolved_page(source, url)
    post_id = urlsplit(url).path.rstrip("/").split("/")[-1]
    approved = source.slug + "/" + post_id in os.getenv("REDZSAVE_APPROVED_POSTS", "").split(",")
    with response(source, url) as (r, final):
        if r.status != 200 or identify(final) != source:
            raise SourceError("page_unavailable")
        page = read_limited(r, 6000000).decode("utf-8", "replace")
    if source.slug == "tiktok":
        match = re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', page, re.S)
        if not match:
            raise SourceError("metadata_unavailable")
        detail = json.loads(match[1]).get("__DEFAULT_SCOPE__", {}).get("webapp.video-detail", {})
        item = detail.get("itemInfo", {}).get("itemStruct", {})
        if detail.get("statusCode") != 0 or item.get("id") != post_id or item.get("privateItem") is not False or item.get("secret") is not False:
            raise SourceError("page_unavailable")
        media = item.get("video", {}).get("downloadAddr")
        if not media or item.get("author", {}).get("downloadSetting") == 3:
            raise SourceError("download_disabled")
        if not approved and item.get("videoControl", {}).get("allowDownload") is not True:
            raise SourceError("permission_unknown")
        duration, options = direct(source, media, folder, limit, max_duration)
        return item.get("desc") or "TikTok", duration, options

    # Parse JSON arguments as data. Only inspect the pin matching the submitted ID.
    pins = []
    for m in re.finditer(r'__PWS_RELAY_REGISTER_COMPLETED_REQUEST__\("[^"]+",\s*', page):
        try:
            data, _ = json.JSONDecoder().raw_decode(page, m.end())
        except ValueError:
            continue
        pin = data.get("data", {}).get("v3GetPinQueryv2", {}).get("data") or {}
        if str(pin.get("entityId")) == post_id and pin.get("seoUrl", "").rstrip("/") == "/pin/" + post_id:
            pins.append(pin)
    if not pins:
        raise SourceError("metadata_unavailable")
    flags = [p.get("isEligibleForVideoDownload") for p in pins]
    if False in flags:
        raise SourceError("download_disabled")
    if not approved and True not in flags:
        raise SourceError("permission_unknown")
    manifests = []
    for pin in pins:
        blocks = [b.get("videoDataV2") for page in (pin.get("storyPinData") or {}).get("pages", [])
                  for b in page.get("blocks", []) if b.get("__typename") == "StoryPinVideoBlock"]
        for video in [pin.get("videos"), *blocks]:
            variants = (video or {}).get("videoList") or {}
            for v in variants.values():
                media = v.get("url", "")
                if urlsplit(media).path.lower().endswith(".m3u8"):
                    manifests.append(media)
                if urlsplit(media).path.lower().endswith(".mp4"):
                    duration, options = direct(source, media, folder, limit, max_duration)
                    return pin.get("title") or pin.get("gridTitle") or "Pinterest " + post_id, duration, options
    if manifests:
        duration, options = pinterest_cmaf(source, manifests[0], max_duration, folder, limit)
        return pins[0].get("title") or pins[0].get("gridTitle") or "Pinterest " + post_id, duration, options
    raise SourceError("no_public_mp4")


def vk_clip(source, url, folder, limit, max_duration):
    owner, clip = urlsplit(url).path.strip("/").removeprefix("clip").split("_", 1)
    page = text_data(source, url, 6000000).decode("utf-8", "replace")
    for record in re.finditer(r'"type"\s*:\s*"short_video_full"\s*,\s*"item"\s*:\s*', page):
        try:
            item, _ = json.JSONDecoder().raw_decode(page, record.end())
        except ValueError:
            continue
        if str(item.get("owner_id")) != owner or str(item.get("id")) != clip:
            continue
        if (item.get("access") or {}).get("can_download") is not True:
            raise SourceError("download_disabled")
        if not 0 < float(item.get("duration_seconds", 0)) <= max_duration:
            raise LimitError()
        files = item.get("files") or {}
        for label in ("mp4_720", "mp4_480", "mp4_360", "mp4_240", "mp4_144"):
            media = files.get(label)
            if isinstance(media, str) and media.startswith("https://"):
                duration, options = direct(source, media, folder, limit, max_duration)
                return item.get("description") or "VK Clips " + clip, duration, options
        raise SourceError("no_public_mp4")
    raise SourceError("metadata_unavailable")


def authorized(source, url, folder, limit, max_duration):
    """Operator records bind reviewed rights and a source export to one public post."""
    url = resolved_page(source, url)
    records = json.loads(Path(os.environ["REDZSAVE_AUTHORIZED_MEDIA"]).read_text(encoding="utf-8"))
    record = records.get(url)
    if not isinstance(record, dict):
        raise Unavailable()
    # Only public, non-secret page URLs are admitted by identify(). Entries requiring
    # permission tokens or private/unlisted sharing links must never be configured.
    if source.slug in ("tiktok", "pinterest", "vimeo", "vkvideo", "vkclips") or record.get("download_url"):
        export = record.get("download_url", "")
        if not export:
            raise Unavailable()
        allowed_destination(export, source)
        with response(source, url) as (r, _):
            if r.status != 200:
                raise Unavailable()
            page = read_limited(r, 5_000_000).decode("utf-8", errors="replace")
        # Recheck the official author-enabled export against the current public page.
        import html
        page = html.unescape(page).replace(r"\u002F", "/").replace(r"\/", "/").replace(r"\u0026", "&")
        if export not in page:
            raise Unavailable()
        duration, options = direct(source, export, folder, limit, max_duration)
        return str(record.get("title") or source.name), duration, options
    if record.get("extractor_authorized") is not True:
        raise Unavailable()
    return extracted(source, url, limit, max_duration)


def extracted(source, url, limit, max_duration):
    from yt_dlp import YoutubeDL
    from yt_dlp.extractor import get_info_extractor
    from yt_dlp.networking import Request, Response
    from yt_dlp.networking.exceptions import HTTPError, TransportError

    class GuardedDL(YoutubeDL):
        remaining = 50

        def urlopen(self, req):
            if isinstance(req, str):
                req = Request(req)
            self.remaining -= 1
            if self.remaining < 0:
                raise TransportError("request limit")
            try:
                with response(source, req.url, req.method, req.headers, req.data) as (r, final):
                    payload = b"" if req.method == "HEAD" else read_limited(r, 5_000_000)
                    res = Response(io.BytesIO(payload), final, r.headers, r.status, r.reason)
                    if r.status >= 400:
                        raise HTTPError(res)
                    return res
            except (ValueError, OSError, LimitError) as exc:
                raise TransportError("source unavailable") from exc

    settings = {"quiet": True, "no_warnings": True, "noprogress": True, "cachedir": False,
                "noplaylist": True, "geo_bypass": False, "js_runtimes": {}, "remote_components": [],
                "socket_timeout": 7, "extractor_retries": 0, "skip_download": True}
    with GuardedDL(settings, auto_init=False) as ydl:
        ie = get_info_extractor(source.extractor)(ydl)
        if not ie.suitable(url):
            raise Unavailable()
        info = ie.extract(url)
    if info.get("_type", "video") != "video" or info.get("is_live") or info.get("live_status") not in (None, "not_live", "was_live") or info.get("availability") not in (None, "public") or info.get("has_drm") or (info.get("age_limit") or 0) >= 18:
        raise Unavailable()
    duration = float(info.get("duration") or 0)
    if not math.isfinite(duration) or not 0 < duration <= max_duration:
        raise LimitError()
    formats = []
    for f in info.get("formats", []):
        if f.get("has_drm") or f.get("fragments") or f.get("manifest_url") or f.get("protocol") not in (None, "https"):
            continue
        try:
            allowed_destination(f.get("url"), source)
        except ValueError:
            continue
        if f.get("ext") in ("mp4", "m4a", "webm") and (f.get("filesize") or 0) <= limit:
            formats.append(f)
    options = []
    for f in formats:
        height, fmt = f.get("height"), f["ext"]
        if not height or height > 2160 or fmt not in ("mp4", "webm") or f.get("vcodec") == "none":
            continue
        track, size = None, f.get("filesize")
        if f.get("acodec") == "none":
            a = next((x for x in reversed(formats) if x.get("vcodec") == "none" and x["ext"] in (("m4a", "mp4") if fmt == "mp4" else ("webm",))), None)
            if not a:
                continue
            track = {"url": a["url"], "format": a["ext"]}
            size = size + a["filesize"] if size and a.get("filesize") else None
            if size and size > limit:
                continue
        options.append(rendition(f["url"], fmt, height, size, audio=True, audio_track=track))
    return info.get("title") or source.name, duration, options


def analyze(source, url, folder, limit, max_duration):
    if source.slug == "vkclips":
        title, duration, options = vk_clip(source, url, folder, limit, max_duration)
    elif source.slug in ("tiktok", "pinterest"):
        title, duration, options = public_post(source, url, folder, limit, max_duration)
    elif source.slug == "commons":
        title, duration, options = commons(source, url, folder, limit, max_duration)
    elif source.slug == "mdn":
        duration, options = direct(source, url, folder, limit, max_duration)
        title = "Flower · MDN"
    else:
        title, duration, options = authorized(source, url, folder, limit, max_duration)
    unique = {}
    for o in options:
        allowed_destination(o["url"], source)
        unique.setdefault(o["id"], o)
    options = sorted(unique.values(), key=lambda o: o["height"], reverse=True)
    if not options:
        raise Unavailable()
    audio = next((o for o in reversed(options) if o.get("audio")), None)
    if audio:
        options.append({**audio, "input_format": audio["format"], "id": "mp3", "format": "mp3", "height": None, "size": None})
    plan = {"input": hashlib.sha256(url.encode()).hexdigest(), "options": options}
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    public = [{key: o[key] for key in ("id", "format", "height", "size")} for o in options]
    return {"platform": source.name, "duration": duration, "title": str(title)[:300],
            "options": public, "thumbnail": (folder / "thumb.jpg").is_file()}


def prepare(source, url, folder, limit, max_duration, option):
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    if plan["input"] != hashlib.sha256(url.encode()).hexdigest():
        raise Unavailable()
    selected = next((o for o in plan["options"] if o["id"] == option), None)
    if selected is None:
        raise Unavailable()
    dest_fmt = selected["format"]
    src_fmt = selected.get("input_format", dest_fmt)
    src = folder / "source.media"
    track_path = folder / "track.media"
    out = folder / ("output." + dest_fmt)
    last = -1

    def progress(done, total):
        nonlocal last
        percent = min(99, int(100 * done / total))
        if percent > last:
            emit(progress=percent)
            last = percent

    try:
        size = fetch(source, selected["url"], src, limit, progress if not selected.get("track") else None)
        streams, _ = probe(src, src_fmt, max_duration)
        if not any(s.get("codec_type") == "video" for s in streams):
            raise Unavailable()
        args = input_args(src, src_fmt)
        if track := selected.get("track"):
            fetch(source, track["url"], track_path, limit - size)
            probe(track_path, track["format"], max_duration)
            args.extend(input_args(track_path, track["format"]))
        if dest_fmt == "mp3":
            args += ["-map", "1:a:0" if track else "0:a:0", "-vn", "-c:a", "libmp3lame", "-b:a", "128k"]
        elif track:
            args += ["-map", "0:v:0", "-map", "1:a:0", "-c", "copy"]
        else:
            # Preserve original container and bytes exactly.
            src.replace(out)
            return {"file": out.name}
        run_media("ffmpeg", ["-nostdin", "-y", *args, "-threads", "1", "-map_metadata", "-1",
                             "-fs", str(limit + 65536), str(out)], timeout=80)
        if out.stat().st_size > limit:
            raise LimitError()
        if out.stat().st_size == 0:
            raise Unavailable()
        return {"file": out.name}
    finally:
        src.unlink(missing_ok=True)
        track_path.unlink(missing_ok=True)


def main():
    try:
        req = json.loads(sys.stdin.buffer.readline(16_384))
        url, folder = req["url"], Path(req["folder"])
        source = identify(url)
        if source.name not in enabled_platforms():
            emit(error="unsupported")
            return
        limit, max_duration = int(req["max_bytes"]), int(req["max_duration"])
        if req["action"] == "analyze":
            result = analyze(source, url, folder, limit, max_duration)
        elif req["action"] == "prepare":
            option = req.get("option")
            result = prepare(source, url, folder, limit, max_duration, option.get("id") if isinstance(option, dict) else option)
        else:
            raise ValueError("action")
        emit(result=result)
    except SourceError as exc:
        emit(error=str(exc))
    except LimitError:
        emit(error="limit")
    except (OSError, subprocess.TimeoutExpired) as exc:
        emit(error="unavailable")
    except Exception:
        emit(error="source")


if __name__ == "__main__":
    main()


