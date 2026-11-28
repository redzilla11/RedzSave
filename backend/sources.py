"""Accepted public URL shapes and a destination-pinned HTTPS transport."""
from __future__ import annotations

import http.client
import ipaddress
import os
import re
import socket
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlsplit


@dataclass(frozen=True)
class Source:
    slug: str
    name: str
    hosts: tuple[str, ...]
    path: str
    outbound: tuple[str, ...]
    extractor: str = ""


SOURCES = (
    Source("commons", "Wikimedia Commons", ("upload.wikimedia.org", "commons.wikimedia.org"),
           r"/(?:wikipedia/commons/[a-f0-9]/[a-f0-9]{2}/[^/]+|wiki/File:[^/]+)\.(?:webm|mp4)", ("upload.wikimedia.org", "commons.wikimedia.org", "thumb.wikimedia.org")),
    Source("mdn", "MDN", ("developer.mozilla.org",), r"/shared-assets/videos/flower\.(?:mp4|webm)", ("developer.mozilla.org",)),
    Source("tiktok", "TikTok", ("www.tiktok.com", "tiktok.com", "vm.tiktok.com", "vt.tiktok.com"),
           r"/(?:@[\w.-]+/video/\d+|t/[\w-]+|[A-Za-z0-9]+?)/?", ("tiktok.com", "tiktokv.com", "tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com"), "TikTok"),
    Source("pinterest", "Pinterest", ("pinterest.com", "www.pinterest.com", "ru.pinterest.com", "pin.it"), r"/(?:pin/(?:[\w-]+--)?\d+|[A-Za-z0-9]+)/?", ("pinterest.com", "pinimg.com", "pin.it"), "Pinterest"),
    Source("vkvideo", "VK Video", ("vk.com", "www.vk.com", "m.vk.com", "m.vk.ru", "vkvideo.ru", "www.vkvideo.ru"), r"/video-?\d+_\d+/?", ("vk.com", "m.vk.ru", "vkvideo.ru", "userapi.com", "vkuser.net", "vk-cdn.net", "okcdn.ru"), "VK"),
    Source("vkclips", "VK Clips", ("vk.com", "www.vk.com", "m.vk.com", "m.vk.ru", "vkvideo.ru", "www.vkvideo.ru"), r"/clip-?\d+_\d+/?", ("vk.com", "m.vk.ru", "vkvideo.ru", "userapi.com", "vkuser.net", "vk-cdn.net", "okcdn.ru"), "VK"),
    Source("youtube", "YouTube", ("www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"), r"/(?:watch|shorts/[\w-]{11}|[\w-]{11})/?", ("youtube.com", "youtu.be", "googlevideo.com", "ytimg.com", "youtubei.googleapis.com"), "Youtube"),
    Source("instagram", "Instagram", ("instagram.com", "www.instagram.com"), r"/reel/[\w-]+/?", ("instagram.com", "cdninstagram.com", "fbcdn.net"), "Instagram"),
    Source("reddit", "Reddit", ("www.reddit.com", "reddit.com", "old.reddit.com"), r"/r/\w+/comments/[a-z0-9]+(?:/[\w-]+)?/?", ("reddit.com", "redd.it", "redditmedia.com"), "Reddit"),
    Source("rutube", "Rutube", ("rutube.ru",), r"/video/[a-f0-9]{32}/?", ("rutube.ru", "rutubelist.ru"), "Rutube"),
    Source("dailymotion", "Dailymotion", ("dailymotion.com", "www.dailymotion.com", "dai.ly"), r"/(?:video/)?[a-zA-Z0-9]+/?", ("dailymotion.com", "dai.ly", "dmcdn.net"), "Dailymotion"),
    Source("x", "X", ("x.com", "www.x.com", "twitter.com", "www.twitter.com"), r"/[a-zA-Z0-9_]+/status/\d+/?", ("x.com", "twitter.com", "twimg.com"), "Twitter"),
    Source("vimeo", "Vimeo", ("vimeo.com", "www.vimeo.com"), r"/\d+/?", ("vimeo.com", "vimeocdn.com"), "Vimeo"),
)


class LimitError(Exception):
    pass


def parts(url):
    if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError("invalid URL")
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None or p.port not in (None, 443) or p.fragment:
        raise ValueError("invalid HTTPS address")
    if not re.fullmatch(r"[a-z0-9.-]+", p.hostname):
        raise ValueError("invalid hostname")
    return p


def identify(url):
    p = parts(url)
    for s in SOURCES:
        if p.hostname not in s.hosts or not re.fullmatch(s.path, p.path, re.ASCII):
            continue
        if p.query and s.slug not in ("mdn", "commons"):
            keys = parse_qs(p.query, keep_blank_values=True)
            allowed = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"}
            if s.slug == "youtube" and p.path == "/watch":
                allowed.add("v")
            if keys.keys() - allowed:
                break
        if s.slug in ("mdn", "commons") and p.query:
            break
        if s.slug == "commons" and (p.hostname.startswith("upload.") != p.path.startswith("/wikipedia/")):
            break
        if s.slug == "pinterest" and (p.hostname == "pin.it") == p.path.startswith("/pin/"):
            break
        if s.slug == "tiktok" and not p.hostname.startswith(("vm.", "vt.")) and not p.path.startswith(("/@", "/t/")):
            break
        if s.slug == "youtube" and p.path == "/watch" and not re.fullmatch(r"[\w-]{11}", parse_qs(p.query).get("v", [""])[0], re.ASCII):
            break
        return s
    raise ValueError("unsupported URL")


def platform(url):
    return identify(url).name


def enabled_platforms():
    requested = os.environ.get("REDZSAVE_PLATFORMS", "pinterest,vkclips").split(",")
    return [s.name for s in SOURCES if s.slug in requested and
            (s.slug in ("pinterest", "tiktok", "vkclips", "commons", "mdn") or os.environ.get("REDZSAVE_AUTHORIZED_MEDIA"))]


def allowed_destination(url, source):
    p = parts(url)
    if not any(p.hostname == d or p.hostname.endswith("." + d) for d in source.outbound):
        raise ValueError("destination outside source")
    return p


def public_addresses(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    for family, _, _, _, addr in addresses:
        ip = ipaddress.ip_address(addr[0])
        if (not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None)
            or getattr(ip, "sixtofour", None) or getattr(ip, "teredo", None)
            or (ip.version == 6 and (ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48")))):
            raise ValueError("non-public address")
    return sorted(addresses, key=lambda entry: entry[0] != socket.AF_INET)


def connect(host):
    if os.name == "nt":
        import truststore
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    else:
        context = ssl.create_default_context()
    last = OSError("No reachable address")
    for family, kind, protocol, _, addr in public_addresses(host):
        sock = socket.socket(family, kind, protocol)
        sock.settimeout(7)
        try:
            sock.connect(addr)  # Numeric sockaddr validated above, no second DNS resolution.
            tls = context.wrap_socket(sock, server_hostname=host)
            conn = http.client.HTTPSConnection(host, timeout=10, context=context)
            conn.sock = tls
            return conn
        except OSError as exc:
            sock.close()
            last = exc
    raise last


@contextmanager
def response(source, url, method="GET", headers=None, body=None):
    if method not in ("GET", "POST", "HEAD") or body and (not isinstance(body, bytes) or len(body) > 128_000):
        raise ValueError("unsupported request")
    safe = {"User-Agent": "RedzSave/1.0 (+https://t.me/RedzDev)", "Accept-Encoding": "identity", "Connection": "close"}
    for k, v in (headers or {}).items():
        if k.lower() in ("accept", "referer", "content-type", "x-pinterest-pws-handler") and isinstance(v, str):
            safe[k] = v
    for _ in range(6):
        p = allowed_destination(url, source)
        conn = connect(p.hostname)
        try:
            conn.request(method, p.path + ("?" + p.query if p.query else ""), body=body, headers=safe)
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                location = r.getheader("Location")
                if not location:
                    raise ValueError("invalid redirect")
                if method == "POST":
                    if r.status in (307, 308):
                        raise ValueError("POST redirect")
                    method, body = "GET", None
                url = urljoin(url, location)
                continue
            yield r, url
            return
        finally:
            conn.close()
    raise ValueError("redirect limit")


def read_limited(r, limit):
    length = r.getheader("Content-Length")
    if length and int(length) > limit:
        raise LimitError()
    data = r.read(limit + 1)
    if len(data) > limit:
        raise LimitError()
    return data



