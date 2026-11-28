"""Read-only public-page checks. No media fetch or challenge handling."""
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urljoin
import json
import re
import ssl
from backend.sources import identify, connect, response, read_limited

URLS = (
    "https://www.tiktok.com/@leenabhushan/video/6748451240264420610",
    "https://www.tiktok.com/@hankgreen1/video/7047596209028074758",
    "https://vk.com/video205387401_165548505",
    "https://vkvideo.ru/video-18403220_456239696",
    "https://vk.com/clip30014565_456240946",
)

def check(url):
    src = identify(url)
    result = {"source":src.name, "host":urlsplit(url).hostname}
    try:
        p = urlsplit(url)
        conn = connect(p.hostname)
        try:
            conn.request("GET",p.path,headers={"User-Agent":"RedzSave/1.0 (+https://t.me/RedzDev)"})
            first = conn.getresponse()
            result["first_status"] = first.status
            location = first.getheader("Location")
            if location:
                result["next_host"] = urlsplit(urljoin(url,location)).hostname
            if first.status == 418:
                body = first.read(32000).decode(errors="replace").lower()
                result["challenge_markers"] = [v for v in ("captcha","challenge","security check","security check required") if v in body]
        finally:
            conn.close()
        with response(src, url) as (r,_):
            result["final_status"] = r.status
            if r.status==200 and src.slug=="tiktok":
                html=read_limited(r,4000000).decode(errors="replace")
                match=re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',html,re.S)
                if match:
                    detail=json.loads(match[1])["__DEFAULT_SCOPE__"]["webapp.video-detail"]
                    item=detail.get("itemInfo",{}).get("itemStruct",{})
                    result.update(status=detail.get("statusCode"),message=detail.get("statusMsg"),download_addr=bool(item.get("video",{}).get("downloadAddr")),allow_download=item.get("videoControl",{}).get("allowDownload"))
    except ssl.SSLCertVerificationError as exc:
        result["error"] = exc.verify_message
    except (ValueError,OSError,KeyError) as exc:
        result["error"] = str(exc)[:120]
    return result

if __name__ == "__main__":
    with ThreadPoolExecutor(3) as pool:
        print(json.dumps(list(pool.map(check,URLS)),indent=2))
