"""SAL SEO & Growth Automation Suite (shared core for all SAL platforms).

Provides automated, admin-configurable:
1. Classic SEO meta tags, canonical URLs, Google/Bing Webmaster verification & JSON-LD structured data
2. Automatic /sitemap.xml, /robots.txt, and IndexNow verification + HTTP pinging
3. Open Graph & Twitter Card tags + dynamic 1200x630 share preview card renderer (PNG/WebP via Pillow, SVG fallback)
4. Cross-platform internal linking bar & mobile-first /hub bio-link page (TikTok / YouTube Bio)
5. Automated RSS 2.0 feed (/rss.xml, /feed.xml)
6. Performance helpers (WebP quality settings, Cache-Control headers, Nginx caching snippet)
7. Unified, self-contained Admin Panel HTML/JS UI + FastAPI and Flask route installers
"""

import copy
import datetime as _dt
import email.utils as _email_utils
import hmac
import html as _html
import io
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from xml.sax.saxutils import escape as _xml_escape

try:
    from PIL import Image, ImageDraw, ImageFont

    HAS_PILLOW = True
except Exception:
    HAS_PILLOW = False


SEO_SETTING_KEY = "sal_seo_suite_config"
SEO_HEAD_MARKER = "<!-- sal-seo-suite -->"
SEO_RELATED_MARKER = "<!-- sal-seo-related-links -->"


DEFAULT_HUB_LINKS: List[Dict[str, str]] = [
    {
        "label": "SAL Music",
        "url": (os.getenv("SAL_MUSIC_PUBLIC_URL") or (((os.getenv("SAL_PUBLIC_URL") or os.getenv("SAL_SUITE_URL") or "").strip().rstrip("/")) + "/SALMUSIC")).strip().rstrip("/") or "/SALMUSIC",
        "subtitle": "Songs, Alben, Songtexte & Releases",
        "icon": "🎵",
        "badge": "Musik",
    },
    {
        "label": "SAL Video",
        "url": (os.getenv("SAL_VIDEO_PUBLIC_URL") or (((os.getenv("SAL_PUBLIC_URL") or os.getenv("SAL_SUITE_URL") or "").strip().rstrip("/")) + "/SALVideos")).strip().rstrip("/") or "/SALVideos",
        "subtitle": "Videos, Podcasts, Livestreams & Karaoke",
        "icon": "🎬",
        "badge": "Video",
    },
    {
        "label": "SAL Social",
        "url": (os.getenv("SAL_SOCIAL_PUBLIC_URL") or (((os.getenv("SAL_PUBLIC_URL") or os.getenv("SAL_SUITE_URL") or "").strip().rstrip("/")) + "/SALSocial")).strip().rstrip("/") or "/SALSocial",
        "subtitle": "Community, Beiträge, Forum & Gruppen",
        "icon": "🌐",
        "badge": "Community",
    },
    {
        "label": "SAL Agency & News",
        "url": ((os.getenv("SAL_PUBLIC_URL") or os.getenv("SAL_SUITE_URL") or "").strip().rstrip("/")) or "/",
        "subtitle": "Künstler-Websites, Blog & Neuigkeiten",
        "icon": "🚀",
        "badge": "Portal",
    },
]


DEFAULT_SEO_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "site_name": "SAL Plattform",
    "title_template": "{title} | {site_name}",
    "default_title": "SAL Plattform",
    "default_description": "Entdecke Musik, Videos, Podcasts, Community und mehr im SAL Universum.",
    "default_keywords": "SAL, Musik, Videos, Podcasts, Community",
    "default_author": "SAL Unternehmensgruppe",
    "canonical_base_url": "",
    "robots_meta": "index, follow, max-image-preview:large",
    "robots_txt_extra": "",
    "disallow_paths": ["/admin", "/api/", "/cp/", "/sso/", "/internal/"],
    "sitemap_enabled": True,
    "sitemap_cache_seconds": 300,
    "sitemap_extra_urls": "",
    "indexnow_enabled": False,
    "indexnow_key": "",
    "indexnow_auto_ping": True,
    "indexnow_endpoint": "https://api.indexnow.org/indexnow",
    "indexnow_last_ping_at": "",
    "indexnow_last_status": "",
    "indexnow_last_count": 0,
    "jsonld_enabled": True,
    "org_name": "SAL Unternehmensgruppe",
    "org_logo_url": "",
    "same_as_urls": "",
    "sync_brand_links_all_platforms": True,
    "og_enabled": True,
    "og_card_enabled": True,
    "og_default_image": "",
    "og_badge_text": "SAL",
    "og_accent_color": "#6366f1",
    "og_bg_start": "#0f172a",
    "og_bg_end": "#1e1b4b",
    "og_text_color": "#f8fafc",
    "og_format": "png",
    "rss_enabled": True,
    "rss_title": "",
    "rss_description": "",
    "rss_limit": 30,
    "hub_enabled": True,
    "hub_title": "",
    "hub_subtitle": "Alle Songs, Videos, Podcasts, News & Kanäle an einem Ort.",
    "hub_avatar_url": "",
    "hub_links": DEFAULT_HUB_LINKS,
    "internal_linking_enabled": False,
    "universe_footer_enabled": False,
    "related_links_title": "Mehr aus dem SAL Universum",
    "google_site_verification": "",
    "bing_site_verification": "",
    "webp_enabled": True,
    "webp_quality": 82,
    "cache_max_age_static": 86400,
    "cache_max_age_seo": 300,
    "index_public_shares": False,
}


def _clean_str(val: Any, max_len: int = 1000) -> str:
    if val is None:
        return ""
    return str(val).strip()[:max_len]


def _clean_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        v = val.strip().lower()
        if v in ("1", "true", "yes", "on", "ja"):
            return True
        if v in ("0", "false", "no", "off", "nein", ""):
            return False
    return default


def _clean_int(val: Any, default: int, min_v: int, max_v: int) -> int:
    try:
        n = int(val)
    except Exception:
        return default
    return max(min_v, min(max_v, n))


def _clean_hex_color(val: Any, default: str) -> str:
    s = _clean_str(val, 20)
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s.lower()
    return default


def generate_indexnow_key() -> str:
    return secrets.token_hex(16)


def merge_seo_config(
    raw: Optional[Dict[str, Any]],
    platform_defaults: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_SEO_CONFIG)
    if platform_defaults:
        for k, v in platform_defaults.items():
            cfg[k] = copy.deepcopy(v)
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in cfg:
                cfg[k] = v

    # Sanitize types
    cfg["enabled"] = _clean_bool(cfg.get("enabled"), True)
    cfg["site_name"] = _clean_str(cfg.get("site_name"), 160) or "SAL Plattform"
    cfg["title_template"] = _clean_str(cfg.get("title_template"), 200) or "{title} | {site_name}"
    cfg["default_title"] = _clean_str(cfg.get("default_title"), 200) or cfg["site_name"]
    cfg["default_description"] = _clean_str(cfg.get("default_description"), 500)
    cfg["default_keywords"] = _clean_str(cfg.get("default_keywords"), 500)
    cfg["default_author"] = _clean_str(cfg.get("default_author"), 160)
    cfg["canonical_base_url"] = _clean_str(cfg.get("canonical_base_url"), 300).rstrip("/")
    cfg["robots_meta"] = _clean_str(cfg.get("robots_meta"), 160) or "index, follow, max-image-preview:large"
    cfg["robots_txt_extra"] = _clean_str(cfg.get("robots_txt_extra"), 4000)

    dp = cfg.get("disallow_paths")
    if isinstance(dp, str):
        cfg["disallow_paths"] = [line.strip() for line in dp.splitlines() if line.strip()]
    elif isinstance(dp, list):
        cfg["disallow_paths"] = [_clean_str(x, 200) for x in dp if _clean_str(x, 200)]
    else:
        cfg["disallow_paths"] = list(DEFAULT_SEO_CONFIG["disallow_paths"])

    cfg["sitemap_enabled"] = _clean_bool(cfg.get("sitemap_enabled"), True)
    cfg["sitemap_cache_seconds"] = _clean_int(cfg.get("sitemap_cache_seconds"), 300, 30, 86400)
    cfg["sitemap_extra_urls"] = _clean_str(cfg.get("sitemap_extra_urls"), 8000)

    cfg["indexnow_enabled"] = _clean_bool(cfg.get("indexnow_enabled"), False)
    key = re.sub(r"[^a-zA-Z0-9\-]", "", _clean_str(cfg.get("indexnow_key"), 128))
    cfg["indexnow_key"] = key if len(key) >= 8 else generate_indexnow_key()
    cfg["indexnow_auto_ping"] = _clean_bool(cfg.get("indexnow_auto_ping"), True)
    cfg["indexnow_endpoint"] = (
        _clean_str(cfg.get("indexnow_endpoint"), 300) or "https://api.indexnow.org/indexnow"
    )
    cfg["indexnow_last_ping_at"] = _clean_str(cfg.get("indexnow_last_ping_at"), 64)
    cfg["indexnow_last_status"] = _clean_str(cfg.get("indexnow_last_status"), 240)
    cfg["indexnow_last_count"] = _clean_int(cfg.get("indexnow_last_count"), 0, 0, 100000)

    cfg["jsonld_enabled"] = _clean_bool(cfg.get("jsonld_enabled"), True)
    cfg["org_name"] = _clean_str(cfg.get("org_name"), 160) or "SAL Unternehmensgruppe"
    cfg["org_logo_url"] = _clean_str(cfg.get("org_logo_url"), 500)
    cfg["same_as_urls"] = _clean_str(cfg.get("same_as_urls"), 4000)
    cfg["sync_brand_links_all_platforms"] = _clean_bool(cfg.get("sync_brand_links_all_platforms"), True)

    cfg["og_enabled"] = _clean_bool(cfg.get("og_enabled"), True)
    cfg["og_card_enabled"] = _clean_bool(cfg.get("og_card_enabled"), True)
    cfg["og_default_image"] = _clean_str(cfg.get("og_default_image"), 500)
    cfg["og_badge_text"] = _clean_str(cfg.get("og_badge_text"), 48) or cfg["site_name"][:24]
    cfg["og_accent_color"] = _clean_hex_color(cfg.get("og_accent_color"), "#6366f1")
    cfg["og_bg_start"] = _clean_hex_color(cfg.get("og_bg_start"), "#0f172a")
    cfg["og_bg_end"] = _clean_hex_color(cfg.get("og_bg_end"), "#1e1b4b")
    cfg["og_text_color"] = _clean_hex_color(cfg.get("og_text_color"), "#f8fafc")
    fmt = _clean_str(cfg.get("og_format"), 10).lower()
    cfg["og_format"] = fmt if fmt in ("png", "webp") else "png"

    cfg["rss_enabled"] = _clean_bool(cfg.get("rss_enabled"), True)
    cfg["rss_title"] = _clean_str(cfg.get("rss_title"), 200)
    cfg["rss_description"] = _clean_str(cfg.get("rss_description"), 500)
    cfg["rss_limit"] = _clean_int(cfg.get("rss_limit"), 30, 5, 200)

    cfg["hub_enabled"] = _clean_bool(cfg.get("hub_enabled"), True)
    cfg["hub_title"] = _clean_str(cfg.get("hub_title"), 160)
    cfg["hub_subtitle"] = _clean_str(cfg.get("hub_subtitle"), 400)
    cfg["hub_avatar_url"] = _clean_str(cfg.get("hub_avatar_url"), 500)
    raw_links = cfg.get("hub_links")
    if isinstance(raw_links, str):
        try:
            raw_links = json.loads(raw_links)
        except Exception:
            raw_links = []
    clean_links: List[Dict[str, str]] = []
    if isinstance(raw_links, list):
        for item in raw_links[:40]:
            if not isinstance(item, dict):
                continue
            label = _clean_str(item.get("label"), 100)
            url = _clean_str(item.get("url"), 500)
            if not label or not url:
                continue
            clean_links.append(
                {
                    "label": label,
                    "url": url,
                    "subtitle": _clean_str(item.get("subtitle"), 180),
                    "icon": _clean_str(item.get("icon"), 8) or "🔗",
                    "badge": _clean_str(item.get("badge"), 32),
                }
            )
    cfg["hub_links"] = clean_links

    cfg["internal_linking_enabled"] = _clean_bool(cfg.get("internal_linking_enabled"), False)
    cfg["universe_footer_enabled"] = _clean_bool(cfg.get("universe_footer_enabled"), False)
    cfg["related_links_title"] = _clean_str(cfg.get("related_links_title"), 120) or "Mehr aus dem SAL Universum"

    cfg["google_site_verification"] = _clean_str(cfg.get("google_site_verification"), 200)
    cfg["bing_site_verification"] = _clean_str(cfg.get("bing_site_verification"), 200)

    cfg["webp_enabled"] = _clean_bool(cfg.get("webp_enabled"), True)
    cfg["webp_quality"] = _clean_int(cfg.get("webp_quality"), 82, 40, 98)
    cfg["cache_max_age_static"] = _clean_int(cfg.get("cache_max_age_static"), 86400, 0, 31536000)
    cfg["cache_max_age_seo"] = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
    cfg["index_public_shares"] = _clean_bool(cfg.get("index_public_shares"), False)
    return cfg


def resolve_base_url(config: Dict[str, Any], request_base_url: str = "") -> str:
    configured = _clean_str(config.get("canonical_base_url"), 300).rstrip("/")
    if configured:
        return configured
    return _clean_str(request_base_url, 300).rstrip("/")


def absolute_url(base_url: str, path_or_url: str) -> str:
    val = _clean_str(path_or_url, 1000)
    if not val:
        return base_url
    if val.startswith(("http://", "https://")):
        return val
    if not base_url:
        return val
    if not val.startswith("/"):
        val = "/" + val
    return f"{base_url.rstrip('/')}{val}"


def _iso_date(val: Any) -> str:
    if not val:
        return ""
    if isinstance(val, _dt.datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=_dt.timezone.utc)
        return val.isoformat()
    if isinstance(val, _dt.date):
        return val.isoformat()
    if isinstance(val, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(val), tz=_dt.timezone.utc).isoformat()
        except Exception:
            return ""
    return _clean_str(val, 64)


def _rfc2822_date(val: Any) -> str:
    if isinstance(val, _dt.datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=_dt.timezone.utc)
        return _email_utils.format_datetime(dt)
    if isinstance(val, (int, float)):
        try:
            dt = _dt.datetime.fromtimestamp(float(val), tz=_dt.timezone.utc)
            return _email_utils.format_datetime(dt)
        except Exception:
            pass
    if isinstance(val, str) and val.strip():
        try:
            dt = _dt.datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            return _email_utils.format_datetime(dt)
        except Exception:
            pass
    return _email_utils.format_datetime(_dt.datetime.now(tz=_dt.timezone.utc))


def _iso_duration(seconds: Any) -> str:
    try:
        sec = int(float(seconds))
    except Exception:
        return ""
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    parts = ["PT"]
    if h:
        parts.append(f"{h}H")
    if m:
        parts.append(f"{m}M")
    if s or (not h and not m):
        parts.append(f"{s}S")
    return "".join(parts)


# ---------------------------------------------------------------------------
# JSON-LD Structured Data Builders
# ---------------------------------------------------------------------------

def build_jsonld_website(
    config: Dict[str, Any],
    base_url: str,
    search_url_template: str = "",
) -> Dict[str, Any]:
    same_as = [
        line.strip()
        for line in _clean_str(config.get("same_as_urls"), 4000).splitlines()
        if line.strip().startswith(("http://", "https://"))
    ]
    publisher: Dict[str, Any] = {
        "@type": "Organization",
        "name": config.get("org_name") or config.get("site_name") or "SAL",
    }
    if config.get("org_logo_url"):
        publisher["logo"] = {
            "@type": "ImageObject",
            "url": absolute_url(base_url, config["org_logo_url"]),
        }
    if same_as:
        publisher["sameAs"] = same_as

    data: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": config.get("site_name") or "SAL",
        "url": base_url or "/",
        "description": config.get("default_description") or "",
        "publisher": publisher,
    }
    if search_url_template:
        data["potentialAction"] = {
            "@type": "SearchAction",
            "target": absolute_url(base_url, search_url_template),
            "query-input": "required name=search_term_string",
        }
    return data


def build_jsonld_music_recording(
    *,
    name: str,
    url: str,
    artist_name: str,
    album_name: str = "",
    genre: str = "",
    duration_sec: Any = None,
    lyrics_text: str = "",
    description: str = "",
    image_url: str = "",
    date_published: Any = None,
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "MusicRecording",
        "name": _clean_str(name, 200),
        "url": url,
        "byArtist": {"@type": "MusicGroup", "name": _clean_str(artist_name, 160) or "Unbekannt"},
    }
    if album_name:
        obj["inAlbum"] = {"@type": "MusicAlbum", "name": _clean_str(album_name, 200)}
    if genre:
        obj["genre"] = _clean_str(genre, 100)
    dur = _iso_duration(duration_sec)
    if dur:
        obj["duration"] = dur
    if description:
        obj["description"] = _clean_str(description, 600)
    if image_url:
        obj["image"] = image_url
    dt = _iso_date(date_published)
    if dt:
        obj["datePublished"] = dt
    if lyrics_text:
        obj["recordingOf"] = {
            "@type": "MusicComposition",
            "name": _clean_str(name, 200),
            "lyrics": {
                "@type": "CreativeWork",
                "text": _clean_str(lyrics_text, 4000),
            },
        }
    return obj


def build_jsonld_music_album(
    *,
    name: str,
    url: str,
    artist_name: str,
    tracks: Optional[List[Dict[str, str]]] = None,
    genre: str = "",
    image_url: str = "",
    date_published: Any = None,
    description: str = "",
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "MusicAlbum",
        "name": _clean_str(name, 200),
        "url": url,
        "byArtist": {"@type": "MusicGroup", "name": _clean_str(artist_name, 160) or "Unbekannt"},
    }
    if genre:
        obj["genre"] = _clean_str(genre, 100)
    if description:
        obj["description"] = _clean_str(description, 600)
    if image_url:
        obj["image"] = image_url
    dt = _iso_date(date_published)
    if dt:
        obj["datePublished"] = dt
    if tracks:
        obj["numTracks"] = len(tracks)
        obj["track"] = [
            {
                "@type": "MusicRecording",
                "name": _clean_str(t.get("name"), 200),
                "url": _clean_str(t.get("url"), 500),
            }
            for t in tracks[:50]
            if t.get("name")
        ]
    return obj


def build_jsonld_video(
    *,
    name: str,
    url: str,
    description: str = "",
    thumbnail_url: str = "",
    upload_date: Any = None,
    duration_sec: Any = None,
    author_name: str = "",
    embed_url: str = "",
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "VideoObject",
        "name": _clean_str(name, 200),
        "url": url,
        "description": _clean_str(description, 600) or _clean_str(name, 200),
    }
    if thumbnail_url:
        obj["thumbnailUrl"] = [thumbnail_url]
    dt = _iso_date(upload_date)
    if dt:
        obj["uploadDate"] = dt
    dur = _iso_duration(duration_sec)
    if dur:
        obj["duration"] = dur
    if author_name:
        obj["author"] = {"@type": "Person", "name": _clean_str(author_name, 160)}
    if embed_url:
        obj["embedUrl"] = embed_url
    return obj


def build_jsonld_podcast_episode(
    *,
    name: str,
    url: str,
    series_name: str = "",
    description: str = "",
    audio_url: str = "",
    image_url: str = "",
    date_published: Any = None,
    duration_sec: Any = None,
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "PodcastEpisode",
        "name": _clean_str(name, 200),
        "url": url,
    }
    if description:
        obj["description"] = _clean_str(description, 600)
    if series_name:
        obj["partOfSeries"] = {"@type": "PodcastSeries", "name": _clean_str(series_name, 160)}
    if audio_url:
        obj["associatedMedia"] = {"@type": "MediaObject", "contentUrl": audio_url}
    if image_url:
        obj["image"] = image_url
    dt = _iso_date(date_published)
    if dt:
        obj["datePublished"] = dt
    dur = _iso_duration(duration_sec)
    if dur:
        obj["timeRequired"] = dur
    return obj


def build_jsonld_article(
    *,
    headline: str,
    url: str,
    description: str = "",
    author_name: str = "",
    image_url: str = "",
    date_published: Any = None,
    date_modified: Any = None,
    publisher_name: str = "SAL Unternehmensgruppe",
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": _clean_str(headline, 200),
        "url": url,
        "mainEntityOfPage": url,
        "publisher": {"@type": "Organization", "name": _clean_str(publisher_name, 160)},
    }
    if description:
        obj["description"] = _clean_str(description, 600)
    if author_name:
        obj["author"] = {"@type": "Person", "name": _clean_str(author_name, 160)}
    if image_url:
        obj["image"] = [image_url]
    dp = _iso_date(date_published)
    if dp:
        obj["datePublished"] = dp
    dm = _iso_date(date_modified)
    if dm:
        obj["dateModified"] = dm
    return obj


def build_jsonld_person(
    *,
    name: str,
    url: str,
    description: str = "",
    image_url: str = "",
    same_as: Optional[List[str]] = None,
    job_title: str = "",
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Person",
        "name": _clean_str(name, 160),
        "url": url,
    }
    if description:
        obj["description"] = _clean_str(description, 600)
    if image_url:
        obj["image"] = image_url
    if job_title:
        obj["jobTitle"] = _clean_str(job_title, 120)
    if same_as:
        clean_sa = [u for u in same_as if isinstance(u, str) and u.startswith(("http://", "https://"))]
        if clean_sa:
            obj["sameAs"] = clean_sa
    return obj


def build_jsonld_social_post(
    *,
    headline: str,
    text: str,
    url: str,
    author_name: str = "",
    image_url: str = "",
    date_published: Any = None,
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "SocialMediaPosting",
        "headline": _clean_str(headline, 180),
        "articleBody": _clean_str(text, 2000),
        "url": url,
    }
    if author_name:
        obj["author"] = {"@type": "Person", "name": _clean_str(author_name, 160)}
    if image_url:
        obj["image"] = image_url
    dp = _iso_date(date_published)
    if dp:
        obj["datePublished"] = dp
    return obj


def build_jsonld_webapp(
    *,
    name: str,
    url: str,
    description: str = "",
    category: str = "WebApplication",
) -> Dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "WebApplication",
        "name": _clean_str(name, 160),
        "url": url,
        "applicationCategory": category,
        "operatingSystem": "Web, Android, Windows, iOS",
        "description": _clean_str(description, 500),
    }


# ---------------------------------------------------------------------------
# Head Meta + Open Graph + JSON-LD HTML Builder
# ---------------------------------------------------------------------------

def build_og_card_url(
    config: Dict[str, Any],
    base_url: str,
    *,
    title: str = "",
    subtitle: str = "",
    badge: str = "",
) -> str:
    ext = "webp" if config.get("og_format") == "webp" else "png"
    params = {}
    if title:
        params["title"] = _clean_str(title, 120)
    if subtitle:
        params["subtitle"] = _clean_str(subtitle, 180)
    if badge:
        params["badge"] = _clean_str(badge, 40)
    qs = urllib.parse.urlencode(params)
    path = f"/seo/og-card.{ext}" + (f"?{qs}" if qs else "")
    return absolute_url(base_url, path)


def build_seo_head_html(
    config: Dict[str, Any],
    base_url: str,
    page_meta: Optional[Dict[str, Any]] = None,
    jsonld_items: Optional[List[Dict[str, Any]]] = None,
    include_title_tag: bool = False,
) -> str:
    if not config.get("enabled", True):
        return ""

    meta = page_meta or {}
    site_name = config.get("site_name") or "SAL Plattform"
    raw_title = _clean_str(meta.get("title"), 200) or config.get("default_title") or site_name
    tpl = config.get("title_template") or "{title} | {site_name}"
    if raw_title and raw_title != site_name and "{title}" in tpl:
        full_title = tpl.replace("{title}", raw_title).replace("{site_name}", site_name)
    else:
        full_title = raw_title

    description = _clean_str(meta.get("description"), 320) or config.get("default_description") or ""
    keywords = _clean_str(meta.get("keywords"), 320) or config.get("default_keywords") or ""
    author = _clean_str(meta.get("author"), 160) or config.get("default_author") or ""
    robots = _clean_str(meta.get("robots"), 120) or config.get("robots_meta") or "index, follow"
    canonical = _clean_str(meta.get("canonical"), 500)
    if not canonical and meta.get("path"):
        canonical = absolute_url(base_url, meta["path"])
    elif not canonical and base_url:
        canonical = base_url + "/"

    og_type = _clean_str(meta.get("og_type"), 40) or "website"
    og_image = _clean_str(meta.get("og_image"), 500)
    if not og_image:
        if config.get("og_card_enabled", True):
            og_image = build_og_card_url(
                config,
                base_url,
                title=raw_title,
                subtitle=description,
                badge=_clean_str(meta.get("badge"), 40) or config.get("og_badge_text") or site_name,
            )
        elif config.get("og_default_image"):
            og_image = absolute_url(base_url, config["og_default_image"])
    else:
        og_image = absolute_url(base_url, og_image)

    lines: List[str] = [SEO_HEAD_MARKER]
    if include_title_tag:
        lines.append(f"<title>{_html.escape(full_title)}</title>")
    if description:
        lines.append(f'<meta name="description" content="{_html.escape(description, quote=True)}">')
    if keywords:
        lines.append(f'<meta name="keywords" content="{_html.escape(keywords, quote=True)}">')
    if author:
        lines.append(f'<meta name="author" content="{_html.escape(author, quote=True)}">')
    if robots:
        lines.append(f'<meta name="robots" content="{_html.escape(robots, quote=True)}">')
    if canonical:
        lines.append(f'<link rel="canonical" href="{_html.escape(canonical, quote=True)}">')

    # Search Console & Bing Webmaster verification
    g_ver = _clean_str(config.get("google_site_verification"), 200)
    if g_ver:
        lines.append(f'<meta name="google-site-verification" content="{_html.escape(g_ver, quote=True)}">')
    b_ver = _clean_str(config.get("bing_site_verification"), 200)
    if b_ver:
        lines.append(f'<meta name="msvalidate.01" content="{_html.escape(b_ver, quote=True)}">')

    # RSS Feed discovery
    if config.get("rss_enabled", True):
        rss_url = absolute_url(base_url, "/rss.xml")
        rss_title = config.get("rss_title") or f"{site_name} RSS Feed"
        lines.append(
            f'<link rel="alternate" type="application/rss+xml" '
            f'title="{_html.escape(rss_title, quote=True)}" href="{_html.escape(rss_url, quote=True)}">'
        )

    # Open Graph & Twitter Card
    if config.get("og_enabled", True):
        lines.append(f'<meta property="og:site_name" content="{_html.escape(site_name, quote=True)}">')
        lines.append(f'<meta property="og:type" content="{_html.escape(og_type, quote=True)}">')
        lines.append(f'<meta property="og:title" content="{_html.escape(full_title, quote=True)}">')
        if description:
            lines.append(f'<meta property="og:description" content="{_html.escape(description, quote=True)}">')
        if canonical:
            lines.append(f'<meta property="og:url" content="{_html.escape(canonical, quote=True)}">')
        if og_image:
            og_low = og_image.lower().split("?", 1)[0]
            og_mime = "image/jpeg" if og_low.endswith((".jpg", ".jpeg")) else ("image/webp" if og_low.endswith(".webp") else "image/png")
            lines.append(f'<meta property="og:image" content="{_html.escape(og_image, quote=True)}">')
            lines.append(f'<meta property="og:image:secure_url" content="{_html.escape(og_image, quote=True)}">')
            lines.append(f'<meta property="og:image:type" content="{og_mime}">')
            lines.append('<meta property="og:image:width" content="1200">')
            lines.append('<meta property="og:image:height" content="630">')
        lines.append('<meta name="twitter:card" content="summary_large_image">')
        lines.append(f'<meta name="twitter:title" content="{_html.escape(full_title, quote=True)}">')
        if description:
            lines.append(f'<meta name="twitter:description" content="{_html.escape(description, quote=True)}">')
        if og_image:
            lines.append(f'<meta name="twitter:image" content="{_html.escape(og_image, quote=True)}">')

    # JSON-LD Structured Data
    if config.get("jsonld_enabled", True):
        blocks = list(jsonld_items or [])
        if not blocks:
            blocks = [build_jsonld_website(config, base_url)]
        for obj in blocks:
            if not isinstance(obj, dict):
                continue
            payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
            lines.append(f'<script type="application/ld+json">{payload}</script>')

    return "\n".join(lines)


def render_related_links_html(config: Dict[str, Any], current_base_url: str = "") -> str:
    if not config.get("enabled", True) or not config.get("universe_footer_enabled", False):
        return ""
    links = config.get("hub_links") or []
    if not links:
        return ""
    title = _html.escape(config.get("related_links_title") or "Mehr aus dem SAL Universum")
    cur_host = urllib.parse.urlparse(current_base_url).netloc.lower() if current_base_url else ""
    cards = []
    for item in links[:8]:
        url = _clean_str(item.get("url"), 500)
        label = _clean_str(item.get("label"), 100)
        if not url or not label:
            continue
        if cur_host and urllib.parse.urlparse(url).netloc.lower() == cur_host:
            continue
        icon = _html.escape(_clean_str(item.get("icon"), 8) or "🔗")
        sub = _html.escape(_clean_str(item.get("subtitle"), 120))
        cards.append(
            f'<a href="{_html.escape(url, quote=True)}" class="sal-seo-rel-card" rel="noopener">'
            f'<span class="sal-seo-rel-ico">{icon}</span>'
            f'<span class="sal-seo-rel-txt"><strong>{_html.escape(label)}</strong>'
            + (f"<small>{sub}</small>" if sub else "")
            + "</span></a>"
        )
    if not cards:
        return ""
    hub_link = (
        '<a href="/hub" class="sal-seo-rel-hub">Alle Links im Hub →</a>'
        if config.get("hub_enabled", True)
        else ""
    )
    return (
        f"\n{SEO_RELATED_MARKER}\n"
        '<style>.sal-seo-rel-bar{margin:28px auto 12px;max-width:1200px;padding:16px 18px;'
        'border-radius:14px;background:rgba(15,23,42,.68);border:1px solid rgba(148,163,184,.2);'
        'color:#e2e8f0;font-family:system-ui,-apple-system,sans-serif}'
        '.sal-seo-rel-head{display:flex;justify-content:space-between;align-items:center;'
        'gap:12px;margin-bottom:12px;font-size:14px;font-weight:700}'
        '.sal-seo-rel-hub{color:#818cf8;text-decoration:none;font-size:13px}'
        '.sal-seo-rel-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px}'
        '.sal-seo-rel-card{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:10px;'
        'background:rgba(30,41,59,.75);border:1px solid rgba(148,163,184,.16);color:#f8fafc;'
        'text-decoration:none;transition:transform .15s,border-color .15s}'
        '.sal-seo-rel-card:hover{transform:translateY(-1px);border-color:#6366f1}'
        '.sal-seo-rel-ico{font-size:20px;line-height:1}'
        '.sal-seo-rel-txt{display:flex;flex-direction:column;min-width:0}'
        '.sal-seo-rel-txt strong{font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}'
        '.sal-seo-rel-txt small{font-size:11px;color:#94a3b8;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}'
        "</style>"
        f'<nav class="sal-seo-rel-bar" aria-label="{title}">'
        f'<div class="sal-seo-rel-head"><span>{title}</span>{hub_link}</div>'
        f'<div class="sal-seo-rel-grid">{"".join(cards)}</div>'
        "</nav>\n"
    )


def inject_into_html(
    html_text: str,
    head_snippet: str = "",
    footer_snippet: str = "",
) -> str:
    out = html_text
    if head_snippet and SEO_HEAD_MARKER not in out:
        idx = out.lower().find("</head>")
        if idx != -1:
            out = out[:idx] + "\n" + head_snippet + "\n" + out[idx:]
    if footer_snippet and SEO_RELATED_MARKER not in out:
        idx = out.lower().rfind("</body>")
        if idx != -1:
            out = out[:idx] + "\n" + footer_snippet + "\n" + out[idx:]
    return out


# ---------------------------------------------------------------------------
# Sitemap, Robots.txt, RSS 2.0 & IndexNow
# ---------------------------------------------------------------------------

def render_sitemap_xml(urls: Iterable[Dict[str, Any]]) -> str:
    seen = set()
    entries: List[str] = []
    for item in urls:
        loc = _clean_str(item.get("loc"), 1000)
        if not loc or loc in seen:
            continue
        seen.add(loc)
        parts = [f"  <url>\n    <loc>{_xml_escape(loc)}</loc>"]
        lastmod = _iso_date(item.get("lastmod"))
        if lastmod:
            parts.append(f"    <lastmod>{_xml_escape(lastmod)}</lastmod>")
        changefreq = _clean_str(item.get("changefreq"), 20)
        if changefreq:
            parts.append(f"    <changefreq>{_xml_escape(changefreq)}</changefreq>")
        priority = item.get("priority")
        if priority is not None and str(priority).strip():
            parts.append(f"    <priority>{_xml_escape(str(priority).strip())}</priority>")
        parts.append("  </url>")
        entries.append("\n".join(parts))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(entries)
        + ("\n" if entries else "")
        + "</urlset>\n"
    )


def render_robots_txt(config: Dict[str, Any], base_url: str) -> str:
    lines = ["User-agent: *"]
    if not config.get("enabled", True):
        lines.append("Allow: /")
    else:
        for p in config.get("disallow_paths") or []:
            p_clean = _clean_str(p, 200)
            if p_clean:
                lines.append(f"Disallow: {p_clean}")
        lines.append("Allow: /")
        extra = _clean_str(config.get("robots_txt_extra"), 4000)
        if extra:
            lines.append("")
            lines.append(extra)
        if config.get("sitemap_enabled", True) and base_url:
            lines.append("")
            lines.append(f"Sitemap: {absolute_url(base_url, '/sitemap.xml')}")
    return "\n".join(lines) + "\n"


def render_rss_xml(
    config: Dict[str, Any],
    base_url: str,
    items: Iterable[Dict[str, Any]],
) -> str:
    site_name = config.get("site_name") or "SAL Plattform"
    title = config.get("rss_title") or f"{site_name} – Aktuelle Inhalte"
    description = config.get("rss_description") or config.get("default_description") or site_name
    limit = _clean_int(config.get("rss_limit"), 30, 5, 200)
    self_url = absolute_url(base_url, "/rss.xml")
    home_url = base_url or "/"

    item_xml: List[str] = []
    for idx, it in enumerate(items):
        if idx >= limit:
            break
        it_title = _clean_str(it.get("title"), 240)
        it_link = absolute_url(base_url, _clean_str(it.get("link"), 1000))
        if not it_title or not it_link:
            continue
        it_desc = _clean_str(it.get("description"), 2000)
        it_guid = _clean_str(it.get("guid"), 1000) or it_link
        it_pub = _rfc2822_date(it.get("pub_date"))
        it_cat = _clean_str(it.get("category"), 80)
        enclosure_url = _clean_str(it.get("enclosure_url"), 1000)
        enclosure_type = _clean_str(it.get("enclosure_type"), 80) or "image/webp"

        block = [
            "    <item>",
            f"      <title>{_xml_escape(it_title)}</title>",
            f"      <link>{_xml_escape(it_link)}</link>",
            f'      <guid isPermaLink="true">{_xml_escape(it_guid)}</guid>',
            f"      <pubDate>{_xml_escape(it_pub)}</pubDate>",
            f"      <description>{_xml_escape(it_desc)}</description>",
        ]
        if it_cat:
            block.append(f"      <category>{_xml_escape(it_cat)}</category>")
        if enclosure_url:
            enc_abs = absolute_url(base_url, enclosure_url)
            block.append(
                f'      <enclosure url="{_xml_escape(enc_abs)}" length="0" type="{_xml_escape(enclosure_type)}" />'
            )
        block.append("    </item>")
        item_xml.append("\n".join(block))

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
        "  <channel>\n"
        f"    <title>{_xml_escape(title)}</title>\n"
        f"    <link>{_xml_escape(home_url)}</link>\n"
        f"    <description>{_xml_escape(description)}</description>\n"
        "    <language>de-de</language>\n"
        f'    <atom:link href="{_xml_escape(self_url)}" rel="self" type="application/rss+xml" />\n'
        f"    <lastBuildDate>{_xml_escape(_rfc2822_date(None))}</lastBuildDate>\n"
        + "\n".join(item_xml)
        + ("\n" if item_xml else "")
        + "  </channel>\n"
        "</rss>\n"
    )


def ping_indexnow(
    config: Dict[str, Any],
    base_url: str,
    urls: List[str],
    timeout: float = 8.0,
) -> Dict[str, Any]:
    now_iso = _dt.datetime.now(tz=_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    if not config.get("indexnow_enabled", False):
        return {"ok": False, "status": "IndexNow ist im Admin-Panel deaktiviert.", "count": 0, "at": now_iso}
    key = _clean_str(config.get("indexnow_key"), 128)
    if len(key) < 8:
        return {"ok": False, "status": "Ungültiger IndexNow-Key.", "count": 0, "at": now_iso}
    parsed = urllib.parse.urlparse(base_url)
    host = parsed.netloc
    if not host:
        return {"ok": False, "status": "Keine gültige Canonical Base URL gesetzt.", "count": 0, "at": now_iso}

    clean_urls = []
    seen = set()
    for u in urls[:10000]:
        full = absolute_url(base_url, u)
        if full.startswith(("http://", "https://")) and full not in seen:
            seen.add(full)
            clean_urls.append(full)
    if not clean_urls:
        clean_urls = [base_url + "/"]

    payload = {
        "host": host,
        "key": key,
        "keyLocation": f"{base_url.rstrip('/')}/{key}.txt",
        "urlList": clean_urls,
    }
    endpoint = _clean_str(config.get("indexnow_endpoint"), 300) or "https://api.indexnow.org/indexnow"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "SAL-SEO-Suite/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            ok = 200 <= int(code) < 300
            status_msg = f"HTTP {code} OK ({len(clean_urls)} URLs übermittelt)"
            return {"ok": ok, "status": status_msg, "count": len(clean_urls), "at": now_iso}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore").strip()[:160]
        except Exception:
            pass
        msg = f"HTTP {e.code}: {detail or e.reason}"
        return {"ok": False, "status": msg, "count": len(clean_urls), "at": now_iso}
    except Exception as e:
        return {"ok": False, "status": f"Fehler: {str(e)[:160]}", "count": len(clean_urls), "at": now_iso}


# ---------------------------------------------------------------------------
# 1200x630 Open Graph Share-Card Renderer (PNG / WebP via Pillow, SVG fallback)
# ---------------------------------------------------------------------------

def _hex_to_rgb(h: str) -> Tuple[int, int, int]:
    h = h.lstrip("#")
    if len(h) != 6:
        return (15, 23, 42)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _load_font(size: int, bold: bool = False):
    if not HAS_PILLOW:
        return None
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def _wrap_text(text: str, max_chars: int, max_lines: int) -> List[str]:
    words = _clean_str(text, 400).split()
    if not words:
        return []
    lines: List[str] = []
    cur = ""
    for w in words:
        cand = (cur + " " + w).strip()
        if len(cand) <= max_chars:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w[:max_chars]
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and len(" ".join(words)) > len(" ".join(lines)):
        if len(lines[-1]) > 3:
            lines[-1] = lines[-1][:-1].rstrip() + "…"
    return lines


def render_og_card_image(
    config: Dict[str, Any],
    *,
    title: str = "",
    subtitle: str = "",
    badge: str = "",
    domain: str = "",
    fmt: str = "",
) -> Tuple[bytes, str]:
    """Return (image_bytes, content_type) for a 1200x630 Open Graph preview card."""
    w, h = 1200, 630
    use_title = _clean_str(title, 120) or config.get("default_title") or config.get("site_name") or "SAL"
    use_sub = _clean_str(subtitle, 220) or config.get("default_description") or ""
    use_badge = _clean_str(badge, 40) or config.get("og_badge_text") or config.get("site_name") or "SAL"
    use_domain = _clean_str(domain, 120) or urllib.parse.urlparse(config.get("canonical_base_url") or "").netloc or "example.local"
    accent = _clean_hex_color(config.get("og_accent_color"), "#6366f1")
    bg_start = _clean_hex_color(config.get("og_bg_start"), "#0f172a")
    bg_end = _clean_hex_color(config.get("og_bg_end"), "#1e1b4b")
    text_col = _clean_hex_color(config.get("og_text_color"), "#f8fafc")
    out_fmt = (fmt or config.get("og_format") or "png").lower()
    if out_fmt not in ("png", "webp"):
        out_fmt = "png"

    title_lines = _wrap_text(use_title, max_chars=28, max_lines=3)
    sub_lines = _wrap_text(use_sub, max_chars=52, max_lines=3)

    if not HAS_PILLOW:
        t_svg = "".join(
            f'<text x="84" y="{245 + i * 68}" fill="{text_col}" font-family="system-ui,Segoe UI,Arial,sans-serif" '
            f'font-size="56" font-weight="700">{_html.escape(line)}</text>'
            for i, line in enumerate(title_lines)
        )
        s_y0 = 245 + len(title_lines) * 68 + 18
        s_svg = "".join(
            f'<text x="84" y="{s_y0 + i * 38}" fill="#cbd5e1" font-family="system-ui,Segoe UI,Arial,sans-serif" '
            f'font-size="28">{_html.escape(line)}</text>'
            for i, line in enumerate(sub_lines)
        )
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
            f'<stop offset="0%" stop-color="{bg_start}"/><stop offset="100%" stop-color="{bg_end}"/>'
            f"</linearGradient></defs>"
            f'<rect width="{w}" height="{h}" fill="url(#g)"/>'
            f'<rect x="0" y="0" width="18" height="{h}" fill="{accent}"/>'
            f'<rect x="84" y="72" width="{max(160, len(use_badge) * 16 + 44)}" height="48" rx="24" fill="{accent}" fill-opacity="0.22" stroke="{accent}" stroke-width="2"/>'
            f'<text x="108" y="104" fill="{text_col}" font-family="system-ui,Arial,sans-serif" font-size="24" font-weight="700">{_html.escape(use_badge)}</text>'
            f"{t_svg}{s_svg}"
            f'<text x="84" y="566" fill="#94a3b8" font-family="system-ui,Arial,sans-serif" font-size="24">{_html.escape(use_domain)}</text>'
            "</svg>"
        )
        return svg.encode("utf-8"), "image/svg+xml"

    # Pillow 1200x630 gradient + modern card
    img = Image.new("RGB", (w, h), _hex_to_rgb(bg_start))
    draw = ImageDraw.Draw(img)
    r1, g1, b1 = _hex_to_rgb(bg_start)
    r2, g2, b2 = _hex_to_rgb(bg_end)
    for y in range(h):
        t = y / float(h - 1)
        col = (int(r1 + (r2 - r1) * t), int(g1 + (g2 - g1) * t), int(b1 + (b2 - b1) * t))
        draw.line([(0, y), (w, y)], fill=col)

    acc_rgb = _hex_to_rgb(accent)
    txt_rgb = _hex_to_rgb(text_col)

    # Subtle decorative accent glow circles & left accent bar
    draw.rectangle([0, 0, 18, h], fill=acc_rgb)
    draw.ellipse([w - 340, -120, w + 140, 360], outline=acc_rgb, width=3)
    draw.ellipse([w - 260, -60, w + 60, 260], outline=acc_rgb, width=2)

    # Inner card frame
    draw.rounded_rectangle([54, 48, w - 54, h - 48], radius=28, outline=(148, 163, 184), width=2)

    f_badge = _load_font(24, bold=True)
    f_title = _load_font(54, bold=True)
    f_sub = _load_font(28, bold=False)
    f_foot = _load_font(24, bold=False)

    # Badge pill
    badge_w = min(560, max(160, len(use_badge) * 16 + 48))
    draw.rounded_rectangle([92, 86, 92 + badge_w, 138], radius=26, fill=acc_rgb)
    draw.text((116, 98), use_badge, fill=(255, 255, 255), font=f_badge)

    # Title
    y = 182
    for line in title_lines:
        draw.text((92, y), line, fill=txt_rgb, font=f_title)
        y += 68

    # Subtitle
    y += 16
    for line in sub_lines:
        draw.text((92, y), line, fill=(203, 213, 225), font=f_sub)
        y += 40

    # Footer separator & domain
    draw.line([(92, h - 116), (w - 92, h - 116)], fill=(71, 85, 105), width=2)
    draw.text((92, h - 98), use_domain, fill=(148, 163, 184), font=f_foot)
    draw.text((w - 280, h - 98), "SAL SEO Suite", fill=acc_rgb, font=f_foot)

    buf = io.BytesIO()
    if out_fmt == "webp":
        q = _clean_int(config.get("webp_quality"), 82, 40, 98)
        img.save(buf, format="WEBP", quality=q)
        return buf.getvalue(), "image/webp"
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "image/png"


# ---------------------------------------------------------------------------
# Central Link-Hub Page (/hub) for TikTok / YouTube Bio
# ---------------------------------------------------------------------------

def render_hub_page_html(config: Dict[str, Any], base_url: str) -> str:
    site_name = config.get("site_name") or "SAL Plattform"
    title = config.get("hub_title") or f"{site_name} – Links & Hub"
    subtitle = config.get("hub_subtitle") or config.get("default_description") or ""
    avatar = _clean_str(config.get("hub_avatar_url"), 500) or _clean_str(config.get("org_logo_url"), 500)
    accent = _clean_hex_color(config.get("og_accent_color"), "#6366f1")
    bg_start = _clean_hex_color(config.get("og_bg_start"), "#0f172a")
    bg_end = _clean_hex_color(config.get("og_bg_end"), "#1e1b4b")
    links = config.get("hub_links") or DEFAULT_HUB_LINKS

    same_as = [
        _clean_str(it.get("url"), 500)
        for it in links
        if _clean_str(it.get("url"), 500).startswith(("http://", "https://"))
    ]
    jsonld = [
        build_jsonld_person(
            name=title,
            url=absolute_url(base_url, "/hub"),
            description=subtitle,
            image_url=absolute_url(base_url, avatar) if avatar else "",
            same_as=same_as,
        )
    ]
    head_html = build_seo_head_html(
        config,
        base_url,
        page_meta={
            "title": title,
            "description": subtitle,
            "path": "/hub",
            "og_type": "profile",
            "badge": "Link-Hub",
        },
        jsonld_items=jsonld,
        include_title_tag=True,
    )

    avatar_html = (
        f'<img src="{_html.escape(avatar, quote=True)}" alt="{_html.escape(title, quote=True)}" '
        'class="hub-avatar" loading="eager" decoding="async">'
        if avatar
        else f'<div class="hub-avatar hub-avatar-fb">{_html.escape(site_name[:2].upper())}</div>'
    )

    cards_html = []
    for item in links:
        u = _clean_str(item.get("url"), 500)
        lbl = _clean_str(item.get("label"), 100)
        if not u or not lbl:
            continue
        ico = _html.escape(_clean_str(item.get("icon"), 8) or "🔗")
        sub = _html.escape(_clean_str(item.get("subtitle"), 160))
        badge = _html.escape(_clean_str(item.get("badge"), 32))
        cards_html.append(
            f'<a class="hub-card" href="{_html.escape(u, quote=True)}" rel="noopener">'
            f'<span class="hub-ico">{ico}</span>'
            f'<span class="hub-txt"><strong>{_html.escape(lbl)}</strong>'
            + (f"<small>{sub}</small>" if sub else "")
            + "</span>"
            + (f'<span class="hub-badge">{badge}</span>' if badge else "")
            + "</a>"
        )

    rss_btn = (
        '<a class="hub-mini" href="/rss.xml">RSS-Feed</a>'
        if config.get("rss_enabled", True)
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{head_html}
<style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
background:linear-gradient(145deg,{bg_start},{bg_end});color:#f8fafc;display:flex;justify-content:center;padding:32px 16px}}
.hub-wrap{{width:100%;max-width:540px;text-align:center}}
.hub-avatar{{width:96px;height:96px;border-radius:50%;object-fit:cover;border:3px solid {accent};
margin:0 auto 16px;box-shadow:0 12px 32px rgba(0,0,0,.35)}}
.hub-avatar-fb{{display:flex;align-items:center;justify-content:center;font-size:32px;font-weight:800;
background:{accent};color:#fff}}
h1{{margin:0 0 8px;font-size:26px;line-height:1.2}}
.hub-sub{{margin:0 0 26px;color:#cbd5e1;font-size:15px;line-height:1.5}}
.hub-list{{display:flex;flex-direction:column;gap:12px}}
.hub-card{{display:flex;align-items:center;gap:14px;padding:15px 18px;border-radius:16px;
background:rgba(15,23,42,.72);border:1px solid rgba(148,163,184,.22);color:#f8fafc;
text-decoration:none;text-align:left;transition:transform .16s ease,border-color .16s ease,background .16s ease;
backdrop-filter:blur(10px)}}
.hub-card:hover{{transform:translateY(-2px);border-color:{accent};background:rgba(30,41,59,.88)}}
.hub-ico{{font-size:24px;flex-shrink:0}}
.hub-txt{{display:flex;flex-direction:column;flex:1;min-width:0}}
.hub-txt strong{{font-size:16px;font-weight:700}}
.hub-txt small{{font-size:13px;color:#94a3b8;margin-top:2px}}
.hub-badge{{font-size:11px;font-weight:700;padding:4px 10px;border-radius:999px;
background:rgba(99,102,241,.22);color:#c7d2fe;border:1px solid rgba(99,102,241,.4);white-space:nowrap}}
.hub-foot{{margin-top:28px;display:flex;justify-content:center;gap:16px;flex-wrap:wrap;font-size:13px}}
.hub-mini{{color:#94a3b8;text-decoration:none}}
.hub-mini:hover{{color:#fff}}
</style>
</head>
<body>
<main class="hub-wrap">
  {avatar_html}
  <h1>{_html.escape(title)}</h1>
  <p class="hub-sub">{_html.escape(subtitle)}</p>
  <div class="hub-list">{"".join(cards_html)}</div>
  <footer class="hub-foot">
    <a class="hub-mini" href="/">Zur Startseite</a>
    {rss_btn}
    <a class="hub-mini" href="/sitemap.xml">Sitemap</a>
  </footer>
</main>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Nginx Performance & Caching Snippet Generator
# ---------------------------------------------------------------------------

def generate_nginx_performance_snippet(domain: str = "example.de") -> str:
    d = _clean_str(domain, 120) or "example.de"
    return f"""# SAL SEO & Performance Nginx Caching Snippet ({d})
gzip on;
gzip_vary on;
gzip_min_length 1024;
gzip_comp_level 5;
gzip_types text/plain text/css application/json application/javascript text/xml application/xml application/rss+xml image/svg+xml;

# Statische Medien, WebP & OG-Vorschaukarten aggressiv cachen
location ~* \\.(webp|png|jpg|jpeg|gif|ico|svg|woff2|css|js)$ {{
    expires 30d;
    add_header Cache-Control "public, max-age=2592000, immutable";
    proxy_pass http://127.0.0.1:8000;
}}

# SEO-Endpunkte (Sitemap, Robots, RSS, OG-Cards) kurz cachen
location ~ ^/(sitemap\\.xml|robots\\.txt|rss\\.xml|feed\\.xml|seo/og-card\\.(png|webp))$ {{
    add_header Cache-Control "public, max-age=300";
    proxy_pass http://127.0.0.1:8000;
}}"""


# ---------------------------------------------------------------------------
# Unified Self-Contained Admin Panel UI (works in FastAPI, Flask & SPAs)
# ---------------------------------------------------------------------------

def render_seo_admin_panel_html(
    config: Dict[str, Any],
    base_url: str,
    *,
    platform_name: str = "SAL Plattform",
    save_url: str = "/api/admin/seo",
    ping_url: str = "/api/admin/seo/indexnow-ping",
    path_prefix: str = "",
    stats: Optional[Dict[str, Any]] = None,
    csrf_token: str = "",
    standalone: bool = False,
) -> str:
    st = stats or {}
    sitemap_count = st.get("sitemap_count", "–")
    rss_count = st.get("rss_count", "–")
    cfg_json = json.dumps(config, ensure_ascii=False).replace("</", "<\\/")
    domain = urllib.parse.urlparse(base_url).netloc or "deine-domain.de"
    nginx_snippet = generate_nginx_performance_snippet(domain)
    pfx = _clean_str(path_prefix, 80).rstrip("/")
    og_preview_url = pfx + build_og_card_url(
        config,
        "",
        title=config.get("default_title") or platform_name,
        subtitle=config.get("default_description") or "",
        badge=config.get("og_badge_text") or platform_name,
    )

    body = f"""
<div id="salSeoAdminRoot" class="sal-seo-admin">
<style>
.sal-seo-admin{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#e2e8f0;max-width:1180px;margin:0 auto}}
.sal-seo-admin *{{box-sizing:border-box}}
.sal-seo-top{{display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:14px;margin-bottom:18px}}
.sal-seo-top h2{{margin:0;font-size:22px;color:#f8fafc}}
.sal-seo-top p{{margin:4px 0 0;color:#94a3b8;font-size:13px}}
.sal-seo-kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-bottom:20px}}
.sal-seo-kpi{{background:#0f172a;border:1px solid rgba(148,163,184,.2);border-radius:12px;padding:14px}}
.sal-seo-kpi small{{display:block;color:#94a3b8;font-size:12px;margin-bottom:4px}}
.sal-seo-kpi strong{{font-size:18px;color:#f8fafc}}
.sal-seo-kpi a{{display:inline-block;margin-top:6px;font-size:12px;color:#818cf8;text-decoration:none}}
.sal-seo-card{{background:#0f172a;border:1px solid rgba(148,163,184,.2);border-radius:14px;padding:18px;margin-bottom:16px}}
.sal-seo-card h3{{margin:0 0 12px;font-size:16px;color:#f8fafc;display:flex;align-items:center;gap:8px}}
.sal-seo-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}}
.sal-seo-field{{display:flex;flex-direction:column;gap:5px}}
.sal-seo-field label{{font-size:12px;font-weight:600;color:#cbd5e1}}
.sal-seo-field input[type=text],.sal-seo-field input[type=url],.sal-seo-field input[type=number],
.sal-seo-field select,.sal-seo-field textarea{{width:100%;padding:9px 11px;border-radius:9px;
border:1px solid rgba(148,163,184,.28);background:#1e293b;color:#f8fafc;font-size:13px}}
.sal-seo-field textarea{{min-height:80px;resize:vertical;font-family:ui-monospace,Consolas,monospace}}
.sal-seo-check{{display:flex;align-items:center;gap:8px;font-size:13px;color:#e2e8f0;cursor:pointer;margin:6px 0}}
.sal-seo-btn{{display:inline-flex;align-items:center;gap:6px;padding:9px 16px;border-radius:9px;border:none;
font-size:13px;font-weight:600;cursor:pointer;text-decoration:none}}
.sal-seo-btn-primary{{background:#6366f1;color:#fff}}
.sal-seo-btn-primary:hover{{background:#4f46e5}}
.sal-seo-btn-sec{{background:#1e293b;color:#e2e8f0;border:1px solid rgba(148,163,184,.3)}}
.sal-seo-btn-sec:hover{{border-color:#6366f1}}
.sal-seo-btn-danger{{background:rgba(239,68,68,.18);color:#fca5a5;border:1px solid rgba(239,68,68,.35)}}
.sal-seo-toast{{position:sticky;top:12px;z-index:20;display:none;padding:11px 15px;border-radius:10px;
margin-bottom:14px;font-size:13px;font-weight:600}}
.sal-seo-toast.ok{{display:block;background:rgba(16,185,129,.18);border:1px solid #10b981;color:#a7f3d0}}
.sal-seo-toast.err{{display:block;background:rgba(239,68,68,.18);border:1px solid #ef4444;color:#fecaca}}
.sal-seo-og-prev{{width:100%;max-width:560px;border-radius:12px;border:1px solid rgba(148,163,184,.25);display:block;margin-top:10px}}
.sal-seo-hub-row{{display:grid;grid-template-columns:56px 1fr 1.2fr 1.2fr 100px 40px;gap:8px;margin-bottom:8px;align-items:center}}
@media(max-width:780px){{.sal-seo-hub-row{{grid-template-columns:1fr 1fr}}}}
.sal-seo-code{{background:#020617;border:1px solid rgba(148,163,184,.2);border-radius:10px;padding:12px;
font-family:ui-monospace,Consolas,monospace;font-size:12px;color:#cbd5e1;overflow-x:auto;white-space:pre}}
</style>

<div id="salSeoToast" class="sal-seo-toast"></div>

<div class="sal-seo-top">
  <div>
    <h2>SEO, Open Graph &amp; Wachstum – {_html.escape(platform_name)}</h2>
    <p>Zentrale Automatisierung für JSON-LD, Sitemap, Robots.txt, IndexNow, 1200×630 Share-Karten, RSS-Feed, Bio-Hub &amp; Performance.</p>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button type="button" class="sal-seo-btn sal-seo-btn-sec" id="salSeoPingBtn">⚡ IndexNow jetzt pingen</button>
    <button type="button" class="sal-seo-btn sal-seo-btn-primary" id="salSeoSaveTop">💾 Alle SEO-Einstellungen speichern</button>
  </div>
</div>

<div class="sal-seo-kpis">
  <div class="sal-seo-kpi">
    <small>Sitemap URLs</small>
    <strong>{_html.escape(str(sitemap_count))}</strong>
    <a data-sal-seo-link="/sitemap.xml" href="{_html.escape(pfx + '/sitemap.xml', quote=True)}" target="_blank" rel="noopener">/sitemap.xml öffnen ↗</a>
  </div>
  <div class="sal-seo-kpi">
    <small>RSS-Feed Einträge</small>
    <strong>{_html.escape(str(rss_count))}</strong>
    <a data-sal-seo-link="/rss.xml" href="{_html.escape(pfx + '/rss.xml', quote=True)}" target="_blank" rel="noopener">/rss.xml öffnen ↗</a>
  </div>
  <div class="sal-seo-kpi">
    <small>IndexNow Status</small>
    <strong id="salSeoIndexNowStat">{_html.escape(config.get("indexnow_last_status") or ("Bereit" if config.get("indexnow_enabled") else "Deaktiviert"))}</strong>
    <a data-sal-seo-link="/robots.txt" href="{_html.escape(pfx + '/robots.txt', quote=True)}" target="_blank" rel="noopener">/robots.txt prüfen ↗</a>
  </div>
  <div class="sal-seo-kpi">
    <small>Zentrale Hub-Seite (Bio)</small>
    <strong>{"Aktiv" if config.get("hub_enabled") else "Inaktiv"}</strong>
    <a data-sal-seo-link="/hub" href="{_html.escape(pfx + '/hub', quote=True)}" target="_blank" rel="noopener">/hub öffnen ↗</a>
  </div>
</div>

<form id="salSeoForm" onsubmit="return false;">
  <!-- 1. Classic SEO & Webmaster Tools -->
  <div class="sal-seo-card">
    <h3>1. Klassisches SEO, Meta-Tags &amp; Webmaster Tools</h3>
    <label class="sal-seo-check"><input type="checkbox" name="enabled"> SEO-Automatisierung für diese Plattform aktivieren</label>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>Plattform-/Seitenname</label><input type="text" name="site_name"></div>
      <div class="sal-seo-field"><label>Titel-Vorlage</label><input type="text" name="title_template" placeholder="{{title}} | {{site_name}}"></div>
      <div class="sal-seo-field"><label>Standard-Seitentitel</label><input type="text" name="default_title"></div>
      <div class="sal-seo-field"><label>Canonical Basis-URL (z. B. https://example.local)</label><input type="url" name="canonical_base_url"></div>
      <div class="sal-seo-field"><label>Standard-Autor / Herausgeber</label><input type="text" name="default_author"></div>
      <div class="sal-seo-field"><label>Robots Meta-Tag</label><input type="text" name="robots_meta" placeholder="index, follow, max-image-preview:large"></div>
    </div>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>Standard Meta-Description</label><textarea name="default_description"></textarea></div>
      <div class="sal-seo-field"><label>Standard Keywords (kommagetrennt)</label><textarea name="default_keywords"></textarea></div>
    </div>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field">
        <label>Google Search Console Verification-Code (meta content)</label>
        <input type="text" name="google_site_verification" placeholder="z. B. abc123XYZ...">
      </div>
      <div class="sal-seo-field">
        <label>Bing Webmaster Tools Verification-Code (msvalidate.01)</label>
        <input type="text" name="bing_site_verification" placeholder="z. B. 1234567890ABCDEF...">
      </div>
    </div>
    <div style="margin-top:10px;display:flex;gap:12px;flex-wrap:wrap;font-size:12px">
      <a href="https://search.google.com/search-console" target="_blank" rel="noopener" style="color:#818cf8">Google Search Console öffnen ↗</a>
      <a href="https://www.bing.com/webmasters" target="_blank" rel="noopener" style="color:#818cf8">Bing Webmaster Tools öffnen ↗</a>
      <a href="https://search.google.com/test/rich-results" target="_blank" rel="noopener" style="color:#818cf8">Google Rich-Results Test ↗</a>
    </div>
  </div>

  <!-- 2. JSON-LD Structured Data -->
  <div class="sal-seo-card">
    <h3>2. Strukturierte Daten (JSON-LD / Schema.org)</h3>
    <label class="sal-seo-check"><input type="checkbox" name="jsonld_enabled"> JSON-LD automatisch in Seiten einbetten (MusicRecording, VideoObject, PodcastEpisode, Article, Person, WebSite)</label>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>Organisation / Label / Publisher Name</label><input type="text" name="org_name"></div>
      <div class="sal-seo-field"><label>Organisations-Logo URL</label><input type="url" name="org_logo_url"></div>
    </div>
    <div class="sal-seo-field" style="margin-top:10px">
      <label>Offizielle Social-Profile der SAL Unternehmensgruppe (sameAs, eine URL pro Zeile – YouTube, TikTok, Instagram, Spotify ...)</label>
      <textarea name="same_as_urls" placeholder="https://www.youtube.com/@...&#10;https://www.tiktok.com/@..."></textarea>
    </div>
    <label class="sal-seo-check" style="margin-top:8px"><input type="checkbox" name="sync_brand_links_all_platforms"> Änderungen an SAL Unternehmensgruppe Social-Media-Links, Hub-Links, Name &amp; Logo automatisch auf alle SAL-Plattformen synchronisieren</label>
  </div>

  <!-- 3. Sitemap, Robots.txt & IndexNow -->
  <div class="sal-seo-card">
    <h3>3. Sitemap.xml, Robots.txt &amp; IndexNow</h3>
    <div style="display:flex;gap:18px;flex-wrap:wrap">
      <label class="sal-seo-check"><input type="checkbox" name="sitemap_enabled"> /sitemap.xml aktivieren</label>
      <label class="sal-seo-check"><input type="checkbox" name="indexnow_enabled"> IndexNow aktivieren (Bing / Yandex Sofort-Ping)</label>
      <label class="sal-seo-check"><input type="checkbox" name="indexnow_auto_ping"> Neue Inhalte automatisch per IndexNow melden</label>
    </div>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field">
        <label>IndexNow API-Key (wird automatisch unter /&lt;key&gt;.txt bereitgestellt)</label>
        <div style="display:flex;gap:8px">
          <input type="text" name="indexnow_key">
          <button type="button" class="sal-seo-btn sal-seo-btn-sec" id="salSeoGenKey">Neu</button>
        </div>
      </div>
      <div class="sal-seo-field"><label>IndexNow Endpoint</label><input type="url" name="indexnow_endpoint"></div>
      <div class="sal-seo-field"><label>Sitemap Cache-Dauer (Sekunden)</label><input type="number" name="sitemap_cache_seconds" min="30" max="86400"></div>
    </div>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>Disallow-Pfade in robots.txt (eine Zeile pro Pfad)</label><textarea name="disallow_paths"></textarea></div>
      <div class="sal-seo-field"><label>Zusätzliche robots.txt Regeln</label><textarea name="robots_txt_extra"></textarea></div>
      <div class="sal-seo-field"><label>Zusätzliche URLs für sitemap.xml (eine URL pro Zeile)</label><textarea name="sitemap_extra_urls"></textarea></div>
    </div>
  </div>

  <!-- 4. Open Graph & 1200x630 Share Cards -->
  <div class="sal-seo-card">
    <h3>4. Open Graph &amp; 1200×630 Share-Vorschaukarten</h3>
    <div style="display:flex;gap:18px;flex-wrap:wrap">
      <label class="sal-seo-check"><input type="checkbox" name="og_enabled"> Open Graph &amp; Twitter Cards ausgeben</label>
      <label class="sal-seo-check"><input type="checkbox" name="og_card_enabled"> Automatische 1200×630 Vorschaukarte generieren (/seo/og-card)</label>
    </div>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>Karten-Badge Text</label><input type="text" name="og_badge_text"></div>
      <div class="sal-seo-field"><label>Bildformat</label><select name="og_format"><option value="png">PNG (maximale Kompatibilität)</option><option value="webp">WebP (kleinere Dateigröße)</option></select></div>
      <div class="sal-seo-field"><label>Fallback OG-Bild URL (optional)</label><input type="url" name="og_default_image"></div>
      <div class="sal-seo-field"><label>Akzentfarbe</label><input type="text" name="og_accent_color" placeholder="#6366f1"></div>
      <div class="sal-seo-field"><label>Hintergrund Startfarbe</label><input type="text" name="og_bg_start" placeholder="#0f172a"></div>
      <div class="sal-seo-field"><label>Hintergrund Endfarbe</label><input type="text" name="og_bg_end" placeholder="#1e1b4b"></div>
    </div>
    <div style="margin-top:12px">
      <small style="color:#94a3b8">Live-Vorschau der 1200×630 Share-Karte (nach Speichern aktualisiert):</small>
      <img id="salSeoOgPreview" class="sal-seo-og-prev" src="{_html.escape(og_preview_url, quote=True)}" alt="OG Share-Card Vorschau">
    </div>
  </div>

  <!-- 5. Internal Linking & Bio Hub -->
  <div class="sal-seo-card">
    <h3>5. Interne Verlinkung &amp; Zentrale Hub-Seite (/hub für TikTok &amp; YouTube Bio)</h3>
    <div style="display:flex;gap:18px;flex-wrap:wrap">
      <label class="sal-seo-check"><input type="checkbox" name="hub_enabled"> Zentrale Hub-Seite unter /hub aktivieren</label>
      <label class="sal-seo-check"><input type="checkbox" name="universe_footer_enabled"> Plattform-übergreifende Verlinkungs-Leiste anzeigen</label>
    </div>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>Hub-Titel</label><input type="text" name="hub_title"></div>
      <div class="sal-seo-field"><label>Hub-Untertitel / Bio</label><input type="text" name="hub_subtitle"></div>
      <div class="sal-seo-field"><label>Hub-Avatar / Logo URL</label><input type="url" name="hub_avatar_url"></div>
      <div class="sal-seo-field"><label>Überschrift Interne Verlinkung</label><input type="text" name="related_links_title"></div>
    </div>
    <div style="margin-top:12px">
      <label style="font-size:12px;font-weight:600;color:#cbd5e1;display:block;margin-bottom:8px">Hub- &amp; Plattform-Links (Icon | Titel | URL | Beschreibung | Badge)</label>
      <div id="salSeoHubLinks"></div>
      <button type="button" class="sal-seo-btn sal-seo-btn-sec" id="salSeoAddLink" style="margin-top:6px">+ Link hinzufügen</button>
    </div>
  </div>

  <!-- 6. RSS Feed -->
  <div class="sal-seo-card">
    <h3>6. Automatisierte Verteilung (RSS 2.0 Feed)</h3>
    <label class="sal-seo-check"><input type="checkbox" name="rss_enabled"> RSS-Feed unter /rss.xml und /feed.xml aktivieren</label>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>RSS-Feed Titel</label><input type="text" name="rss_title"></div>
      <div class="sal-seo-field"><label>RSS-Feed Beschreibung</label><input type="text" name="rss_description"></div>
      <div class="sal-seo-field"><label>Anzahl Einträge im Feed</label><input type="number" name="rss_limit" min="5" max="200"></div>
    </div>
  </div>

  <!-- 7. Performance, WebP & Nginx -->
  <div class="sal-seo-card">
    <h3>7. Performance, WebP &amp; Nginx-Caching</h3>
    <label class="sal-seo-check"><input type="checkbox" name="webp_enabled"> WebP-Auslieferung &amp; Optimierung bevorzugen</label>
    <div class="sal-seo-grid" style="margin-top:10px">
      <div class="sal-seo-field"><label>WebP-Qualität (40–98)</label><input type="number" name="webp_quality" min="40" max="98"></div>
      <div class="sal-seo-field"><label>Cache-Control Static Assets (Sek.)</label><input type="number" name="cache_max_age_static" min="0" max="31536000"></div>
      <div class="sal-seo-field"><label>Cache-Control SEO/RSS/Sitemap (Sek.)</label><input type="number" name="cache_max_age_seo" min="0" max="86400"></div>
    </div>
    <div style="margin-top:12px">
      <label style="font-size:12px;font-weight:600;color:#cbd5e1;display:block;margin-bottom:6px">Nginx Performance &amp; Caching Vorlage</label>
      <pre class="sal-seo-code">{_html.escape(nginx_snippet)}</pre>
    </div>
  </div>

  <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:10px">
    <button type="button" class="sal-seo-btn sal-seo-btn-primary" id="salSeoSaveBottom">💾 Alle SEO-Einstellungen speichern</button>
  </div>
</form>

<script>
(function(){{
  const initialCfg = {cfg_json};
  const serverPrefix = {json.dumps(pfx)};
  const pathMatch = window.location.pathname.match(/^(\\/SAL(?:Music|MUSIC|Videos|Social|Cloud|Pictures|Photos|Chat))(?=\\/|$)/);
  const autoPrefix = serverPrefix || (pathMatch ? pathMatch[1] : '');
  function withPrefix(u){{
    if(!u || u.startsWith('http://') || u.startsWith('https://')) return u;
    if(autoPrefix && !u.startsWith(autoPrefix + '/')) return autoPrefix + u;
    return u;
  }}
  const saveUrl = withPrefix({json.dumps(save_url)});
  const pingUrl = withPrefix({json.dumps(ping_url)});
  const csrfToken = {json.dumps(csrf_token)};
  const form = document.getElementById('salSeoForm');
  const toast = document.getElementById('salSeoToast');
  const hubBox = document.getElementById('salSeoHubLinks');

  document.querySelectorAll('[data-sal-seo-link]').forEach(a => {{
    a.href = withPrefix(a.getAttribute('data-sal-seo-link'));
  }});
  const initPrev = document.getElementById('salSeoOgPreview');
  if(initPrev && autoPrefix && initPrev.getAttribute('src').startsWith('/seo/')){{
    initPrev.src = withPrefix(initPrev.getAttribute('src'));
  }}

  function showToast(msg, ok){{
    toast.textContent = msg;
    toast.className = 'sal-seo-toast ' + (ok ? 'ok' : 'err');
  }}

  function addHubRow(item){{
    const row = document.createElement('div');
    row.className = 'sal-seo-hub-row';
    const d = item || {{icon:'🔗', label:'', url:'', subtitle:'', badge:''}};
    row.innerHTML =
      '<input type="text" data-k="icon" placeholder="🔗">' +
      '<input type="text" data-k="label" placeholder="Titel">' +
      '<input type="url" data-k="url" placeholder="https://...">' +
      '<input type="text" data-k="subtitle" placeholder="Kurzbeschreibung">' +
      '<input type="text" data-k="badge" placeholder="Badge">' +
      '<button type="button" class="sal-seo-btn sal-seo-btn-danger" style="padding:7px 10px" title="Entfernen">✕</button>';
    row.querySelectorAll('input').forEach(inp => {{ inp.value = d[inp.dataset.k] || ''; }});
    row.querySelector('button').onclick = () => row.remove();
    hubBox.appendChild(row);
  }}

  function populate(cfg){{
    Array.from(form.elements).forEach(el => {{
      if(!el.name || !(el.name in cfg)) return;
      if(el.type === 'checkbox') el.checked = !!cfg[el.name];
      else if(el.name === 'disallow_paths' && Array.isArray(cfg[el.name])) el.value = cfg[el.name].join('\\n');
      else el.value = cfg[el.name] == null ? '' : String(cfg[el.name]);
    }});
    hubBox.innerHTML = '';
    (cfg.hub_links || []).forEach(addHubRow);
  }}

  function collect(){{
    const out = {{}};
    Array.from(form.elements).forEach(el => {{
      if(!el.name) return;
      if(el.type === 'checkbox') out[el.name] = !!el.checked;
      else if(el.type === 'number') out[el.name] = Number(el.value || 0);
      else if(el.name === 'disallow_paths') out[el.name] = el.value.split(/\\r?\\n/).map(s=>s.trim()).filter(Boolean);
      else out[el.name] = el.value;
    }});
    const links = [];
    hubBox.querySelectorAll('.sal-seo-hub-row').forEach(row => {{
      const obj = {{}};
      row.querySelectorAll('input').forEach(inp => obj[inp.dataset.k] = inp.value.trim());
      if(obj.label && obj.url) links.push(obj);
    }});
    out.hub_links = links;
    return out;
  }}

  async function saveAll(silent){{
    const headers = {{'Content-Type': 'application/json'}};
    if(csrfToken) headers['X-CSRF-Token'] = csrfToken;
    try{{
      const res = await fetch(saveUrl, {{method:'POST', headers, body: JSON.stringify(collect()), credentials:'same-origin'}});
      const data = await res.json().catch(()=>({{}}));
      if(!res.ok || data.ok === false) throw new Error(data.error || data.detail || ('HTTP ' + res.status));
      if(data.config) populate(data.config);
      const prev = document.getElementById('salSeoOgPreview');
      if(prev){{
        const ext = (data.config && data.config.og_format === 'webp') ? 'webp' : 'png';
        prev.src = withPrefix('/seo/og-card.' + ext + '?t=' + Date.now());
      }}
      if(!silent){{
        const syncMsg = data.brand_sync_summary ? (' · ' + data.brand_sync_summary) : '';
        showToast('SEO-Einstellungen erfolgreich gespeichert.' + syncMsg, true);
      }}
      return true;
    }}catch(err){{
      showToast('Fehler beim Speichern: ' + err.message, false);
      return false;
    }}
  }}

  async function pingNow(){{
    const saved = await saveAll(true);
    if(!saved) return;
    const headers = {{'Content-Type': 'application/json'}};
    if(csrfToken) headers['X-CSRF-Token'] = csrfToken;
    try{{
      const res = await fetch(pingUrl, {{method:'POST', headers, body: '{{}}', credentials:'same-origin'}});
      const data = await res.json().catch(()=>({{}}));
      const msg = data.status || data.detail || data.error || (res.ok ? 'IndexNow Ping gesendet.' : ('Ping fehlgeschlagen (HTTP ' + res.status + ')'));
      const stat = document.getElementById('salSeoIndexNowStat');
      if(stat) stat.textContent = msg;
      showToast(msg, !!data.ok);
    }}catch(err){{
      showToast('IndexNow Ping Fehler: ' + err.message, false);
    }}
  }}

  document.getElementById('salSeoAddLink').onclick = () => addHubRow();
  document.getElementById('salSeoSaveTop').onclick = () => saveAll(false);
  document.getElementById('salSeoSaveBottom').onclick = () => saveAll(false);
  document.getElementById('salSeoPingBtn').onclick = pingNow;
  document.getElementById('salSeoGenKey').onclick = () => {{
    const arr = new Uint8Array(16);
    crypto.getRandomValues(arr);
    form.elements['indexnow_key'].value = Array.from(arr, b => b.toString(16).padStart(2,'0')).join('');
  }};
  populate(initialCfg);
}})();
</script>
</div>
"""
    if not standalone:
        return body
    return (
        "<!DOCTYPE html><html lang='de'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>SEO & Wachstum – {_html.escape(platform_name)}</title>"
        "<style>body{margin:0;padding:24px 16px;background:#020617;color:#e2e8f0}</style>"
        f"</head><body>{body}</body></html>"
    )


# ---------------------------------------------------------------------------
# Cross-Platform SAL Unternehmensgruppe Brand & Social-Links Sync
# ---------------------------------------------------------------------------

BRAND_SYNC_FIELDS = ("org_name", "org_logo_url", "same_as_urls", "hub_links")


def _seo_sync_secrets() -> List[str]:
    keys = []
    for env_name in (
        "SAL_SESSION_SECRET",
        "SECRET_SALT",
        "SAL_VIDEO_SSO_SECRET",
        "SAL_MUSIC_API_KEY",
        "SAL_CLOUD_SSO_SECRET",
        "SAL_PICTURES_SSO_SECRET",
        "SAL_SUITE_SSO_SECRET",
    ):
        val = (os.environ.get(env_name) or "").strip()
        if val and val not in keys:
            keys.append(val)
    return keys


def _verify_seo_sync_bearer(auth_header: str) -> bool:
    token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
    if not token:
        return False
    return any(hmac.compare_digest(token, s) for s in _seo_sync_secrets())


def _peer_brand_sync_urls(self_platform_name: str) -> List[Tuple[str, str]]:
    peers = [
        ("SAL Agency", (os.environ.get("SAL_OFFICE_CONNECTOR_URL") or "http://suite:8081").rstrip("/") + "/internal/seo/brand-sync"),
        ("SAL Music", (os.environ.get("SAL_MUSIC_API_URL") or "http://sal-music:8000").rstrip("/") + "/internal/seo/brand-sync"),
        ("SAL Video", (os.environ.get("SAL_VIDEO_API_URL") or "http://sal-videos:8000").rstrip("/") + "/internal/seo/brand-sync"),
        ("SAL Social", (os.environ.get("SAL_SOCIAL_API_URL") or "http://sal-social:5000").rstrip("/") + "/internal/seo/brand-sync"),
        ("SAL Cloud", (os.environ.get("SAL_CLOUD_INTERNAL_URL") or "http://sal-cloud:8000").rstrip("/") + "/internal/seo/brand-sync"),
        ("SAL Pictures", (os.environ.get("SAL_PICTURES_API_URL") or "http://sal-pictures:8000").rstrip("/") + "/internal/seo/brand-sync"),
        ("SAL Chat", (os.environ.get("SAL_CHAT_INTERNAL_URL") or "http://sal-chat:8000").rstrip("/") + "/internal/seo/brand-sync"),
    ]
    self_low = (self_platform_name or "").lower()
    return [(name, url) for name, url in peers if name.lower() not in self_low]


def broadcast_brand_sync(cfg: Dict[str, Any], self_platform_name: str) -> str:
    if not cfg.get("sync_brand_links_all_platforms", True):
        return ""
    secrets_list = _seo_sync_secrets()
    if not secrets_list:
        return ""
    token = secrets_list[0]
    payload_bytes = json.dumps(
        {k: cfg.get(k) for k in BRAND_SYNC_FIELDS}, ensure_ascii=False
    ).encode("utf-8")
    peers = _peer_brand_sync_urls(self_platform_name)

    def _push(item: Tuple[str, str]) -> Tuple[str, bool]:
        name, url = item
        req = urllib.request.Request(
            url,
            data=payload_bytes,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": f"Bearer {token}",
                "User-Agent": "SAL-SEO-BrandSync/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                return name, 200 <= getattr(resp, "status", 200) < 300
        except Exception:
            return name, False

    ok_names: List[str] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for name, ok in pool.map(_push, peers):
            if ok:
                ok_names.append(name)
    if ok_names:
        return f"Social-Links synchronisiert mit: {', '.join(ok_names)}"
    return ""


# ---------------------------------------------------------------------------
# FastAPI Route Installer
# ---------------------------------------------------------------------------

def install_fastapi_seo_routes(
    app: Any,
    *,
    platform_name: str,
    platform_defaults: Dict[str, Any],
    load_config: Callable[[], Dict[str, Any]],
    save_config: Callable[[Dict[str, Any]], None],
    require_admin: Callable[[Any], Any],
    sitemap_provider: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
    rss_provider: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
    save_path: str = "/api/admin/seo",
    ping_path: str = "/api/admin/seo/indexnow-ping",
    admin_page_path: str = "/admin/seo",
) -> Dict[str, Any]:
    """Register /robots.txt, /sitemap.xml, /rss.xml, /feed.xml, /hub, /seo/og-card.*,
    IndexNow key route, and Admin API/UI routes on a FastAPI app."""
    from fastapi import Request
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

    _sitemap_cache: Dict[str, Any] = {"ts": 0.0, "xml": "", "count": 0, "urls": []}

    def get_cfg() -> Dict[str, Any]:
        try:
            raw = load_config()
        except Exception:
            raw = {}
        return merge_seo_config(raw, platform_defaults)

    def req_prefix(request: Request) -> str:
        return (request.headers.get("x-forwarded-prefix") or request.scope.get("root_path") or "").strip().rstrip("/")

    def req_base(request: Request) -> str:
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
        return f"{proto}://{host}".rstrip("/") if host else str(request.base_url).rstrip("/")

    def build_urls(request: Request, cfg: Dict[str, Any], force: bool = False) -> Tuple[str, List[str]]:
        base = resolve_base_url(cfg, req_base(request))
        ttl = _clean_int(cfg.get("sitemap_cache_seconds"), 300, 30, 86400)
        now = time.time()
        if not force and _sitemap_cache["xml"] and (now - _sitemap_cache["ts"]) < ttl:
            return _sitemap_cache["xml"], list(_sitemap_cache["urls"])
        items: List[Dict[str, Any]] = [
            {"loc": absolute_url(base, "/"), "changefreq": "daily", "priority": "1.0"}
        ]
        if cfg.get("hub_enabled", True):
            items.append({"loc": absolute_url(base, "/hub"), "changefreq": "weekly", "priority": "0.8"})
        if sitemap_provider:
            try:
                extra = sitemap_provider(base, cfg) or []
                items.extend(extra)
            except Exception:
                pass
        for line in _clean_str(cfg.get("sitemap_extra_urls"), 8000).splitlines():
            u = line.strip()
            if u:
                items.append({"loc": absolute_url(base, u), "changefreq": "weekly", "priority": "0.6"})
        xml_str = render_sitemap_xml(items)
        url_list = [it["loc"] for it in items if it.get("loc")]
        _sitemap_cache.update({"ts": now, "xml": xml_str, "count": len(url_list), "urls": url_list})
        return xml_str, url_list

    @app.get("/robots.txt", include_in_schema=False)
    async def _sal_seo_robots(request: Request):
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base(request))
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return PlainTextResponse(
            render_robots_txt(cfg, base),
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.get("/sitemap.xml", include_in_schema=False)
    async def _sal_seo_sitemap(request: Request):
        cfg = get_cfg()
        if not cfg.get("sitemap_enabled", True):
            return PlainTextResponse("Sitemap disabled", status_code=404)
        xml_str, _ = build_urls(request, cfg)
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return Response(
            content=xml_str,
            media_type="application/xml; charset=utf-8",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.get("/rss.xml", include_in_schema=False)
    @app.get("/feed.xml", include_in_schema=False)
    async def _sal_seo_rss(request: Request):
        cfg = get_cfg()
        if not cfg.get("rss_enabled", True):
            return PlainTextResponse("RSS disabled", status_code=404)
        base = resolve_base_url(cfg, req_base(request))
        items = []
        if rss_provider:
            try:
                items = rss_provider(base, cfg) or []
            except Exception:
                items = []
        xml_str = render_rss_xml(cfg, base, items)
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return Response(
            content=xml_str,
            media_type="application/rss+xml; charset=utf-8",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.get("/hub", include_in_schema=False)
    async def _sal_seo_hub(request: Request):
        cfg = get_cfg()
        if not cfg.get("hub_enabled", True):
            return PlainTextResponse("Hub disabled", status_code=404)
        base = resolve_base_url(cfg, req_base(request))
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return HTMLResponse(
            render_hub_page_html(cfg, base),
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.get("/seo/og-card.{ext}", include_in_schema=False)
    async def _sal_seo_og_card(
        request: Request,
        ext: str,
        title: str = "",
        subtitle: str = "",
        badge: str = "",
    ):
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base(request))
        domain = urllib.parse.urlparse(base).netloc
        data, ctype = render_og_card_image(
            cfg,
            title=title,
            subtitle=subtitle,
            badge=badge,
            domain=domain,
            fmt=ext.lower(),
        )
        max_age = _clean_int(cfg.get("cache_max_age_static"), 86400, 0, 31536000)
        return Response(
            content=data,
            media_type=ctype,
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.get("/{indexnow_candidate}.txt", include_in_schema=False)
    async def _sal_seo_indexnow_key_file(indexnow_candidate: str):
        cfg = get_cfg()
        key = _clean_str(cfg.get("indexnow_key"), 128)
        if cfg.get("indexnow_enabled", False) and key and indexnow_candidate == key:
            return PlainTextResponse(key, headers={"Cache-Control": "public, max-age=3600"})
        return PlainTextResponse("Not found", status_code=404)

    @app.get(save_path, include_in_schema=False)
    async def _sal_seo_api_get(request: Request):
        require_admin(request)
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base(request))
        _, urls = build_urls(request, cfg)
        rss_items = []
        if rss_provider:
            try:
                rss_items = rss_provider(base, cfg) or []
            except Exception:
                rss_items = []
        return JSONResponse(
            {
                "ok": True,
                "config": cfg,
                "base_url": base,
                "stats": {"sitemap_count": len(urls), "rss_count": len(rss_items)},
            }
        )

    @app.post(save_path, include_in_schema=False)
    async def _sal_seo_api_save(request: Request):
        require_admin(request)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        cur = get_cfg()
        merged = merge_seo_config({**cur, **(payload if isinstance(payload, dict) else {})}, platform_defaults)
        save_config(merged)
        _sitemap_cache["ts"] = 0.0
        sync_summary = broadcast_brand_sync(merged, platform_name)
        return JSONResponse({"ok": True, "config": merged, "brand_sync_summary": sync_summary})

    @app.post("/internal/seo/brand-sync", include_in_schema=False)
    async def _sal_seo_internal_brand_sync(request: Request):
        if not _verify_seo_sync_bearer(request.headers.get("authorization") or ""):
            return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            return JSONResponse({"ok": False, "error": "Invalid payload"}, status_code=422)
        cur = get_cfg()
        for k in BRAND_SYNC_FIELDS:
            if k in payload:
                cur[k] = payload[k]
        merged = merge_seo_config(cur, platform_defaults)
        save_config(merged)
        _sitemap_cache["ts"] = 0.0
        return JSONResponse({"ok": True})

    @app.post(ping_path, include_in_schema=False)
    async def _sal_seo_api_ping(request: Request):
        require_admin(request)
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base(request))
        _, urls = build_urls(request, cfg, force=True)
        result = ping_indexnow(cfg, base, urls)
        cfg["indexnow_last_ping_at"] = result.get("at", "")
        cfg["indexnow_last_status"] = result.get("status", "")
        cfg["indexnow_last_count"] = result.get("count", 0)
        save_config(cfg)
        return JSONResponse(result)

    @app.get(admin_page_path, include_in_schema=False)
    async def _sal_seo_admin_page(request: Request):
        require_admin(request)
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base(request))
        _, urls = build_urls(request, cfg)
        rss_items = []
        if rss_provider:
            try:
                rss_items = rss_provider(base, cfg) or []
            except Exception:
                rss_items = []
        html_out = render_seo_admin_panel_html(
            cfg,
            base,
            platform_name=platform_name,
            save_url=save_path,
            ping_url=ping_path,
            path_prefix=req_prefix(request),
            stats={"sitemap_count": len(urls), "rss_count": len(rss_items)},
            standalone=True,
        )
        return HTMLResponse(html_out, headers={"Cache-Control": "no-store"})

    def render_embedded_admin(request: Request, csrf_token: str = "") -> str:
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base(request))
        _, urls = build_urls(request, cfg)
        rss_items = []
        if rss_provider:
            try:
                rss_items = rss_provider(base, cfg) or []
            except Exception:
                rss_items = []
        return render_seo_admin_panel_html(
            cfg,
            base,
            platform_name=platform_name,
            save_url=save_path,
            ping_url=ping_path,
            path_prefix=req_prefix(request),
            stats={"sitemap_count": len(urls), "rss_count": len(rss_items)},
            csrf_token=csrf_token,
            standalone=False,
        )

    return {
        "get_config": get_cfg,
        "req_base": req_base,
        "render_embedded_admin": render_embedded_admin,
        "build_urls": build_urls,
        "invalidate_cache": lambda: _sitemap_cache.update({"ts": 0.0}),
    }


# ---------------------------------------------------------------------------
# Flask Route Installer (for SAL Social)
# ---------------------------------------------------------------------------

def install_flask_seo_routes(
    app: Any,
    *,
    platform_name: str,
    platform_defaults: Dict[str, Any],
    load_config: Callable[[], Dict[str, Any]],
    save_config: Callable[[Dict[str, Any]], None],
    is_admin_fn: Callable[[], bool],
    sitemap_provider: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
    rss_provider: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
    save_path: str = "/api/admin/seo",
    ping_path: str = "/api/admin/seo/indexnow-ping",
) -> Dict[str, Any]:
    from flask import Response, abort, jsonify, request

    _sitemap_cache: Dict[str, Any] = {"ts": 0.0, "xml": "", "count": 0, "urls": []}

    def get_cfg() -> Dict[str, Any]:
        try:
            raw = load_config()
        except Exception:
            raw = {}
        return merge_seo_config(raw, platform_defaults)

    def req_base() -> str:
        proto = request.headers.get("X-Forwarded-Proto") or request.scheme or "https"
        host = request.headers.get("X-Forwarded-Host") or request.host
        return f"{proto}://{host}".rstrip("/") if host else request.url_root.rstrip("/")

    def build_urls(cfg: Dict[str, Any], force: bool = False) -> Tuple[str, List[str]]:
        base = resolve_base_url(cfg, req_base())
        ttl = _clean_int(cfg.get("sitemap_cache_seconds"), 300, 30, 86400)
        now = time.time()
        if not force and _sitemap_cache["xml"] and (now - _sitemap_cache["ts"]) < ttl:
            return _sitemap_cache["xml"], list(_sitemap_cache["urls"])
        items: List[Dict[str, Any]] = [
            {"loc": absolute_url(base, "/"), "changefreq": "daily", "priority": "1.0"}
        ]
        if cfg.get("hub_enabled", True):
            items.append({"loc": absolute_url(base, "/hub"), "changefreq": "weekly", "priority": "0.8"})
        if sitemap_provider:
            try:
                items.extend(sitemap_provider(base, cfg) or [])
            except Exception:
                pass
        for line in _clean_str(cfg.get("sitemap_extra_urls"), 8000).splitlines():
            u = line.strip()
            if u:
                items.append({"loc": absolute_url(base, u), "changefreq": "weekly", "priority": "0.6"})
        xml_str = render_sitemap_xml(items)
        url_list = [it["loc"] for it in items if it.get("loc")]
        _sitemap_cache.update({"ts": now, "xml": xml_str, "count": len(url_list), "urls": url_list})
        return xml_str, url_list

    @app.route("/robots.txt")
    def _sal_seo_flask_robots():
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base())
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return Response(
            render_robots_txt(cfg, base),
            mimetype="text/plain; charset=utf-8",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.route("/sitemap.xml")
    def _sal_seo_flask_sitemap():
        cfg = get_cfg()
        if not cfg.get("sitemap_enabled", True):
            abort(404)
        xml_str, _ = build_urls(cfg)
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return Response(
            xml_str,
            mimetype="application/xml; charset=utf-8",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.route("/rss.xml")
    @app.route("/feed.xml")
    def _sal_seo_flask_rss():
        cfg = get_cfg()
        if not cfg.get("rss_enabled", True):
            abort(404)
        base = resolve_base_url(cfg, req_base())
        items = []
        if rss_provider:
            try:
                items = rss_provider(base, cfg) or []
            except Exception:
                items = []
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return Response(
            render_rss_xml(cfg, base, items),
            mimetype="application/rss+xml; charset=utf-8",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.route("/hub")
    def _sal_seo_flask_hub():
        cfg = get_cfg()
        if not cfg.get("hub_enabled", True):
            abort(404)
        base = resolve_base_url(cfg, req_base())
        max_age = _clean_int(cfg.get("cache_max_age_seo"), 300, 0, 86400)
        return Response(
            render_hub_page_html(cfg, base),
            mimetype="text/html; charset=utf-8",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.route("/seo/og-card.<ext>")
    def _sal_seo_flask_og(ext: str):
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base())
        domain = urllib.parse.urlparse(base).netloc
        data, ctype = render_og_card_image(
            cfg,
            title=request.args.get("title", ""),
            subtitle=request.args.get("subtitle", ""),
            badge=request.args.get("badge", ""),
            domain=domain,
            fmt=ext.lower(),
        )
        max_age = _clean_int(cfg.get("cache_max_age_static"), 86400, 0, 31536000)
        return Response(
            data,
            mimetype=ctype,
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    @app.route("/<indexnow_candidate>.txt")
    def _sal_seo_flask_indexnow_key(indexnow_candidate: str):
        cfg = get_cfg()
        key = _clean_str(cfg.get("indexnow_key"), 128)
        if cfg.get("indexnow_enabled", False) and key and indexnow_candidate == key:
            return Response(key, mimetype="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})
        abort(404)

    @app.route(save_path, methods=["GET", "POST"])
    def _sal_seo_flask_api():
        if not is_admin_fn():
            return jsonify({"ok": False, "error": "Admin erforderlich"}), 403
        if request.method == "GET":
            cfg = get_cfg()
            base = resolve_base_url(cfg, req_base())
            _, urls = build_urls(cfg)
            rss_items = rss_provider(base, cfg) if rss_provider else []
            return jsonify({"ok": True, "config": cfg, "base_url": base, "stats": {"sitemap_count": len(urls), "rss_count": len(rss_items)}})
        payload = request.get_json(silent=True) or {}
        cur = get_cfg()
        merged = merge_seo_config({**cur, **(payload if isinstance(payload, dict) else {})}, platform_defaults)
        save_config(merged)
        _sitemap_cache["ts"] = 0.0
        sync_summary = broadcast_brand_sync(merged, platform_name)
        return jsonify({"ok": True, "config": merged, "brand_sync_summary": sync_summary})

    @app.route("/internal/seo/brand-sync", methods=["POST"])
    def _sal_seo_flask_internal_brand_sync():
        if not _verify_seo_sync_bearer(request.headers.get("Authorization") or ""):
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": "Invalid payload"}), 422
        cur = get_cfg()
        for k in BRAND_SYNC_FIELDS:
            if k in payload:
                cur[k] = payload[k]
        merged = merge_seo_config(cur, platform_defaults)
        save_config(merged)
        _sitemap_cache["ts"] = 0.0
        return jsonify({"ok": True})

    @app.route(ping_path, methods=["POST"])
    def _sal_seo_flask_ping():
        if not is_admin_fn():
            return jsonify({"ok": False, "error": "Admin erforderlich"}), 403
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base())
        _, urls = build_urls(cfg, force=True)
        result = ping_indexnow(cfg, base, urls)
        cfg["indexnow_last_ping_at"] = result.get("at", "")
        cfg["indexnow_last_status"] = result.get("status", "")
        cfg["indexnow_last_count"] = result.get("count", 0)
        save_config(cfg)
        return jsonify(result)

    def render_embedded_admin() -> str:
        cfg = get_cfg()
        base = resolve_base_url(cfg, req_base())
        _, urls = build_urls(cfg)
        rss_items = []
        if rss_provider:
            try:
                rss_items = rss_provider(base, cfg) or []
            except Exception:
                rss_items = []
        return render_seo_admin_panel_html(
            cfg,
            base,
            platform_name=platform_name,
            save_url=save_path,
            ping_url=ping_path,
            path_prefix=(request.headers.get("X-Forwarded-Prefix") or request.script_root or "").strip().rstrip("/"),
            stats={"sitemap_count": len(urls), "rss_count": len(rss_items)},
            standalone=False,
        )

    return {
        "get_config": get_cfg,
        "req_base": req_base,
        "render_embedded_admin": render_embedded_admin,
        "build_urls": build_urls,
        "invalidate_cache": lambda: _sitemap_cache.update({"ts": 0.0}),
    }
