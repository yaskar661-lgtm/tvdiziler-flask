import re
import threading
import time
from urllib.parse import urlparse

import requests
from flask import Flask, jsonify, redirect, request
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

app = Flask(__name__)

BASE = "https://tvdiziler.tv"
CACHE_TTL_SECONDS = 600  # 10 dakika

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Referer": BASE + "/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

# slug -> (expires_at_timestamp, video_url)
_cache: dict[str, tuple[float, str]] = {}
_cache_lock = threading.Lock()


def create_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=0.7,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
    )
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.mount("http://", HTTPAdapter(max_retries=retry))
    return s


def normalize_slug(raw_slug: str) -> str:
    slug = (raw_slug or "").strip()
    if slug.startswith("http://") or slug.startswith("https://"):
        parsed = urlparse(slug)
        slug = parsed.path
    return slug.lstrip("/")


def youtube_id_bul(metin: str) -> str | None:
    if not metin:
        return None
    kalip_listesi = (
        r"youtube\.com/embed/([A-Za-z0-9_-]{11})",
        r"youtube\.com/watch\?v=([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"youtube\.com/v/([A-Za-z0-9_-]{11})",
    )
    for k in kalip_listesi:
        m = re.search(k, metin)
        if m:
            return m.group(1)
    return None


def ham_video_bul(s: requests.Session, slug: str) -> str | None:
    """Detay sayfası -> player (/vid/ply/...) -> YouTube veya m3u8/mp4"""
    detail_url = f"{BASE}/{slug}"
    try:
        r = s.get(detail_url, timeout=25)
        if r.status_code != 200:
            return None
        html = r.text

        oynaticilar = re.findall(
            r'data-hhs="([^"]+)"[^>]*?title="([^"]*)"', html
        ) or [(m, "") for m in re.findall(r'data-hhs="([^"]+)"', html)]

        yt_detail = youtube_id_bul(html)
        if not oynaticilar:
            if yt_detail:
                return "https://www.youtube.com/watch?v=" + yt_detail
            return None

        secili = None
        for link, baslik in oynaticilar:
            if "tek part" in baslik.lower():
                secili = link
                break
        if not secili:
            for link, baslik in oynaticilar:
                if "part" in baslik.lower():
                    secili = link
                    break
        if not secili:
            secili = oynaticilar[0][0]

        yt_secili = youtube_id_bul(secili)
        if yt_secili:
            return "https://www.youtube.com/watch?v=" + yt_secili

        if secili.startswith("//"):
            player_url = "https:" + secili
        elif secili.startswith("/"):
            player_url = BASE + secili
        elif secili.startswith("http"):
            player_url = secili
        else:
            player_url = f"{BASE}/{secili}"

        pr = s.get(player_url, timeout=25, headers={"Referer": detail_url})
        if pr.status_code != 200:
            return None
        player_html = pr.text

        yt = youtube_id_bul(player_html)
        if yt:
            return "https://www.youtube.com/watch?v=" + yt

        kalip = (
            r"""sources\s*:\s*\[\s*\{\s*file\s*:\s*["']([^"']+)["']""",
            r"""file\s*:\s*["']([^"']+\.(?:m3u8|mp4)[^"']*)["']""",
            r"""["'](https?://[^"'<>\\]+?\.(?:m3u8|mp4)(?:\?[^"'<>\\]*)?)["']""",
        )
        for k in kalip:
            m = re.search(k, player_html)
            if m:
                url = m.group(1).replace("\\/", "/").strip()
                if url.startswith("//"):
                    url = "https:" + url
                if url.startswith("http"):
                    return url
    except requests.RequestException:
        return None
    return None


def get_cached_or_resolve(slug: str) -> tuple[str | None, bool]:
    """(video_url, cache_hit) döndürür."""
    now = time.monotonic()

    with _cache_lock:
        entry = _cache.get(slug)
        if entry and entry[0] > now:
            return entry[1], True
        if entry:
            del _cache[slug]

    with create_session() as s:
        video_url = ham_video_bul(s, slug)

    if video_url:
        parsed = urlparse(video_url)
        if parsed.scheme in ("http", "https"):
            with _cache_lock:
                _cache[slug] = (time.monotonic() + CACHE_TTL_SECONDS, video_url)
            return video_url, False

    return None, False


@app.route("/watch")
@app.route("/watch/<path:slug>")
def watch(slug: str | None = None):
    raw_slug = request.args.get("slug") if slug is None else slug
    clean_slug = normalize_slug(raw_slug or "")
    if not clean_slug:
        return jsonify({"error": "slug parametresi gerekli"}), 400

    video_url, hit = get_cached_or_resolve(clean_slug)
    if not video_url:
        return jsonify({"error": "Video URL bulunamadı", "slug": clean_slug}), 404

    resp = redirect(video_url, code=302)
    resp.headers["X-Cache"] = "HIT" if hit else "MISS"
    return resp


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
