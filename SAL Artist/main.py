# ==============================================================================
# SAL Artist – Eigenständiges Künstler- & Label-Portal der SAL Suite
# ==============================================================================
# Zweck dieser Datei:
#   Übersichtliches Studio-Portal speziell für Künstler und Labels
#   (eigenständiger Docker-Container, erreichbar per Subdomain `artist.<domain>`
#   oder Pfad `/SALArtist/`):
#     1. SAL SSO Login (/sso/start & /sso/callback) + Profil-Wechsler oben rechts
#     2. Künstler-Auswahlfeld oben links im Menü (zeigt nur Künstler, für die
#        der eingeloggte Benutzer zuständig ist) + deduplizierte Künstlertabelle
#        (ein Künstler mit Music + Video + Fanpage erscheint nur EINMAL!)
#     3. Vollständige Künstler-Website-Verwaltung mit eigenem Menü
#        (Domains & Design, Startseite, Meine Geschichte, Website-Menü,
#        Social & Kontakt, Impressum & Rechtliches)
#     4. Künstlerprofil, Label & Video-Channels per API verwalten
#     5. Musik-Releases (Album-Grid mit Filter) & Video-Releases direkt per API
#        auf SAL Music bzw. SAL Videos (keine lokale Doppel-Speicherung)
# ==============================================================================

from __future__ import annotations
from modules.website_themes import options as theme_options

import hmac
import html
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

def _read_central_version(fallback: str = "2.0.0") -> str:
    for cand in ("/workspace/VERSION", "/app/VERSION"):
        try:
            p = Path(cand)
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip().lstrip("vV")
                if val:
                    return val[:32]
        except Exception:
            continue
    return fallback


APP_VERSION = _read_central_version()

DATA_DIR = Path(os.getenv("SAL_ARTIST_DATA_DIR", "/app/data")).resolve()
WEBSITE_STATE_FILE = DATA_DIR / "artist_websites.json"
DATA_DIR.mkdir(parents=True, exist_ok=True)

ADMIN_USERNAME = (os.getenv("SAL_ADMIN_USERNAME", "admin") or "admin").strip()
ADMIN_PASSWORD = (os.getenv("SAL_INITIAL_ADMIN_PASSWORD", "") or "").strip()
SESSION_SECRET = (
    os.getenv("SAL_SESSION_SECRET")
    or os.getenv("SAL_SUITE_SSO_SECRET")
    or os.getenv("SECRET_SALT")
    or secrets.token_hex(32)
).strip()
SSO_SHARED_SECRET = (
    os.getenv("SAL_SUITE_SSO_SECRET")
    or os.getenv("SAL_SESSION_SECRET")
    or os.getenv("SECRET_SALT")
    or SESSION_SECRET
).strip()
VIDEO_SSO_SECRET = (os.getenv("SAL_VIDEO_SSO_SECRET") or SSO_SHARED_SECRET).strip()
SOCIAL_SSO_SECRET = SSO_SHARED_SECRET
MUSIC_API_KEY = (os.getenv("SAL_MUSIC_API_KEY", "") or "").strip()

AGENCY_INTERNAL_URL = os.getenv("SAL_AGENCY_INTERNAL_URL", "http://suite:8081").rstrip("/")
MUSIC_INTERNAL_CANDIDATES = [
    u.rstrip("/") for u in [
        os.getenv("SAL_MUSIC_INTERNAL_URL", ""),
        "http://sal-music:8000",
        "http://sal-agency-sal-music-1:8000",
    ] if u.strip()
]
VIDEO_INTERNAL_CANDIDATES = [
    u.rstrip("/") for u in [
        os.getenv("SAL_VIDEO_INTERNAL_URL", ""),
        "http://sal-videos:8000",
        "http://sal-video:8000",
        "http://sal-agency-sal-videos-1:8000",
        "http://sal-suite-sal-videos-1:8000",
    ] if u.strip()
]
SOCIAL_INTERNAL_CANDIDATES = [
    u.rstrip("/") for u in [
        os.getenv("SAL_SOCIAL_INTERNAL_URL", ""),
        "http://sal-social:5000",
        "http://sal-agency-sal-social-1:5000",
    ] if u.strip()
]
MUSIC_INTERNAL_URL = MUSIC_INTERNAL_CANDIDATES[0]
VIDEO_INTERNAL_URL = VIDEO_INTERNAL_CANDIDATES[0]

PUBLIC_BASE_URL = (os.getenv("SAL_PUBLIC_URL", "https://sal-suite") or "https://sal-suite").rstrip("/")
SSO_PUBLIC_URL = (os.getenv("SAL_SSO_URL", f"{PUBLIC_BASE_URL}/sso") or f"{PUBLIC_BASE_URL}/sso").rstrip("/")
BACKEND_PUBLIC_URL = (os.getenv("SAL_BACKEND_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALBackend") or f"{PUBLIC_BASE_URL}/SALBackend").rstrip("/")
MUSIC_PUBLIC_URL = (os.getenv("SAL_MUSIC_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALMUSIC") or f"{PUBLIC_BASE_URL}/SALMUSIC").rstrip("/")
VIDEO_PUBLIC_URL = (os.getenv("SAL_VIDEO_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALVideos") or f"{PUBLIC_BASE_URL}/SALVideos").rstrip("/")
SOCIAL_PUBLIC_URL = (os.getenv("SAL_SOCIAL_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALSocial") or f"{PUBLIC_BASE_URL}/SALSocial").rstrip("/")
CHAT_PUBLIC_URL = (os.getenv("CHAT_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALChat") or f"{PUBLIC_BASE_URL}/SALChat").rstrip("/")
CLOUD_PUBLIC_URL = (os.getenv("SAL_CLOUD_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALCloud") or f"{PUBLIC_BASE_URL}/SALCloud").rstrip("/")
PHOTOS_PUBLIC_URL = (os.getenv("SAL_PHOTOS_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALPhotos") or f"{PUBLIC_BASE_URL}/SALPhotos").rstrip("/")

DEFAULT_GITHUB_URL = "https://github.com/xXSandro1994Xx/SAL-SUITE/"
DEFAULT_DONATE_URL = "https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY"

WEBSITE_MENU_ITEMS: list[tuple[str, str]] = [
    ("startseite", "🏠 Startseite"),
    ("geschichte", "📖 Meine Geschichte"),
    ("musik", "🎵 Musik"),
    ("videos", "🎬 Videos"),
    ("fotos", "🖼️ Fotos"),
    ("news", "📰 News"),
    ("kontakt", "✉️ Kontakt & Booking"),
    ("shop", "🛍️ Shop"),
    ("impressum", "⚖️ Impressum"),
]

app = FastAPI(title="SAL Artist", version=APP_VERSION)


def _base(request: Request) -> str:
    prefix = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    return prefix if prefix.startswith("/") else ""


def _url(request: Request, path: str) -> str:
    return f"{_base(request)}{path}"


def _norm_key(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (val or "").strip().lower())


def _default_website_entry(name: str = "Meine Künstler-Website") -> dict[str, Any]:
    return {
        "site_title": name or "Meine Künstler-Website",
        "tagline": "Offizielle Releases, Musikvideos & News",
        "slug": re.sub(r"[^a-z0-9-]+", "-", (name or "artist").lower()).strip("-") or "artist",
        "primary_domain": "",
        "alias_domains": "",
        "theme": "midnight-studio",
        "hero_headline": f"Willkommen bei {name}" if name else "Willkommen",
        "hero_intro": "",
        "story": "",
        "booking_email": "",
        "instagram_url": "",
        "youtube_url": "",
        "tiktok_url": "",
        "spotify_url": "",
        "soundcloud_url": "",
        "fanpage_url": "",
        "imprint_text": "",
        "privacy_url": "",
        "menu_pages": ["startseite", "geschichte", "musik", "videos", "news", "shop", "kontakt", "impressum"],
        "custom_links": [],
        "banner_enabled": False,
        "banner_image_url": "",
        "banner_logo_url": "",
        "banner_subtitle": "",
        "banner_height": 280,
        "banner_focal": "center",
        "banner_logo_shape": "round",
        "banner_subpages": True,
        "live_embed_enabled": True,
        "live_channel_handle": "",
        "music_show_all": True,
        "music_show_technical": False,
        "music_featured_album_id": "",
        "music_selected_album_ids": [],
        "video_categories": [
            {"id": "cat-musicvideos", "name": "Musik Videos", "cover_url": "", "video_ids": []},
            {"id": "cat-general", "name": "Ohne Kategorie / Allgemein", "cover_url": "", "video_ids": []},
        ],
        "news_pro_enabled": True,
        "news_posts": [],
        "pro_shop_enabled": False,
        "pro_shop_provider": "shirtee",
        "pro_shop_url": "",
        "pro_shop_intro": "",
        "pro_shop_items": [],
        "kummerkasten_enabled": False,
        "kummerkasten_intro": "Schreibe mir anonym deine Gedanken, Wünsche oder Feedback.",
        "forum_enabled": False,
        "forum_categories": "Allgemein, Musik & Releases, Konzerte & Events",
        "mail_enabled": False,
        "mail_domain": "",
        "mail_mailboxes": [],
        "mail_signature": "",
        "gallery_enabled": True,
        "gallery_photos": [],
        "shop_categories": [
            {"id": "cat-apparel", "name": "Bekleidung & Hoodies", "slug": "bekleidung"},
            {"id": "cat-music", "name": "CDs, Vinyl & Bundles", "slug": "musik"},
        ],
        "shop_orders": [],
        "published": True,
    }


def load_website_state() -> dict[str, Any]:
    default = {
        "label_name": "",
        "label_email": "",
        "label_website": "",
        "websites": {},
    }
    if WEBSITE_STATE_FILE.exists():
        try:
            saved = json.loads(WEBSITE_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                default.update(saved)
        except Exception:
            pass
    return default


def save_website_state(state: dict[str, Any]) -> None:
    tmp = WEBSITE_STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(WEBSITE_STATE_FILE)


def get_artist_website_cfg(state: dict[str, Any], artist_key: str, artist_name: str) -> dict[str, Any]:
    cfg = _default_website_entry(artist_name)
    saved = (state.get("websites") or {}).get(artist_key) or (state.get("websites") or {}).get("default")
    if isinstance(saved, dict):
        cfg.update(saved)
    return cfg


# ==============================================================================
# Session, SSO & Aktiver Künstler
# ==============================================================================
COOKIE_NAME = "sal_artist_session"
SSO_STATE_COOKIE = "sal_artist_sso_state"
ACTIVE_ARTIST_COOKIE = "sal_artist_active"


def _sign_session(username: str, role: str = "artist") -> str:
    return jwt.encode(
        {"sub": username, "role": role, "iss": "sal-artist", "iat": int(time.time()), "exp": int(time.time()) + 43200},
        SESSION_SECRET,
        algorithm="HS256",
    )


def get_current_user(request: Request) -> dict[str, str] | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = jwt.decode(token, SESSION_SECRET, algorithms=["HS256"])
        if data.get("sub"):
            return {"username": str(data["sub"]), "role": str(data.get("role", "artist"))}
    except Exception:
        return None
    return None


def _require_user(request: Request) -> dict[str, str] | RedirectResponse:
    user = get_current_user(request)
    if not user:
        return RedirectResponse(_url(request, "/login"), status_code=303)
    return user


# ==============================================================================
# Plattform-API-Clients + Deduplizierte Künstler-Zusammenführung
# ==============================================================================
def _music_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {MUSIC_API_KEY}"} if MUSIC_API_KEY else {}


def _video_headers() -> dict[str, str]:
    token = jwt.encode(
        {"sub": "1", "role": "admin", "iss": "sal-agency", "aud": "sal-videos-admin", "exp": int(time.time()) + 120},
        VIDEO_SSO_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _social_headers() -> dict[str, str]:
    token = jwt.encode(
        {"sub": "1", "role": "admin", "iss": "sal-agency", "aud": "sal-social-admin", "exp": int(time.time()) + 120},
        SOCIAL_SSO_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


_API_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_API_CACHE_TTL = 15.0


def fetch_music_data() -> dict[str, Any]:
    now = time.time()
    hit = _API_CACHE.get("music")
    if hit and (now - hit[0]) < _API_CACHE_TTL and hit[1].get("ok"):
        return hit[1]
    data: dict[str, Any] = {"ok": False, "artists": [], "albums": [], "tracks": [], "error": ""}
    with httpx.Client(timeout=4.0) as client:
        for base in MUSIC_INTERNAL_CANDIDATES:
            try:
                r = client.get(f"{base}/api/agency/v1/admin/overview", headers=_music_headers())
                if r.status_code == 200:
                    p = r.json()
                    res = {"ok": True, "artists": p.get("artists", []), "albums": p.get("albums", []), "tracks": p.get("tracks", []), "error": ""}
                    _API_CACHE["music"] = (now, res)
                    return res
                data["error"] = f"HTTP {r.status_code}"
            except Exception as exc:
                data["error"] = str(exc)
    return hit[1] if hit and hit[1].get("ok") else data


def fetch_video_data() -> dict[str, Any]:
    now = time.time()
    hit = _API_CACHE.get("video")
    if hit and (now - hit[0]) < _API_CACHE_TTL and hit[1].get("ok"):
        return hit[1]
    data: dict[str, Any] = {"ok": False, "channels": [], "videos": [], "error": ""}
    with httpx.Client(timeout=4.0) as client:
        for base in VIDEO_INTERNAL_CANDIDATES:
            try:
                r = client.get(f"{base}/internal/agency/overview", headers=_video_headers())
                if r.status_code == 200:
                    p = r.json()
                    res = {"ok": True, "channels": p.get("channels", []), "videos": p.get("videos", []), "error": ""}
                    _API_CACHE["video"] = (now, res)
                    return res
                data["error"] = f"HTTP {r.status_code}"
            except Exception as exc:
                data["error"] = str(exc)
    return hit[1] if hit and hit[1].get("ok") else data


def fetch_social_data() -> dict[str, Any]:
    now = time.time()
    hit = _API_CACHE.get("social")
    if hit and (now - hit[0]) < _API_CACHE_TTL and hit[1].get("ok"):
        return hit[1]
    data: dict[str, Any] = {"ok": False, "fanpages": [], "error": ""}
    with httpx.Client(timeout=3.5) as client:
        for base in SOCIAL_INTERNAL_CANDIDATES:
            try:
                r = client.get(f"{base}/internal/agency/overview", headers=_social_headers())
                if r.status_code == 200:
                    p = r.json()
                    res = {"ok": True, "fanpages": p.get("fanpages", []), "error": ""}
                    _API_CACHE["social"] = (now, res)
                    return res
                data["error"] = f"HTTP {r.status_code}"
            except Exception as exc:
                data["error"] = str(exc)
    return hit[1] if hit and hit[1].get("ok") else data


def build_unified_artists(
    user: dict[str, str],
    music: dict[str, Any],
    videos: dict[str, Any],
    social: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Führt Künstlerprofile aus SAL Music, Video-Channels aus SAL Videos und
    Fanpages aus SAL Social dedupliziert zusammen:
      -> Ist ein Künstler mit Music + Video + Fanpage verknüpft, erscheint er
         nur EINMAL in der Liste und im Auswahlfeld!
      -> Nicht-Admins sehen nur Künstler, für die sie zuständig sind.
    """
    by_key: dict[str, dict[str, Any]] = {}
    by_music_id: dict[int, str] = {}
    by_norm_name: dict[str, str] = {}

    # 1. SAL Music Artists als primäre Identität
    for a in music.get("artists", []):
        mid = int(a.get("id") or 0)
        key = f"music:{mid}"
        name = str(a.get("name") or f"Künstler #{mid}").strip()
        entry = {
            "key": key,
            "name": name,
            "handle": str(a.get("handle") or "").strip(),
            "linked_username": str(a.get("linked_username") or "").strip(),
            "music_artist": a,
            "video_channel": None,
            "social_fanpage": None,
            "album_count": int(a.get("album_count") or 0),
            "track_count": int(a.get("track_count") or 0),
            "video_count": 0,
        }
        by_key[key] = entry
        if mid:
            by_music_id[mid] = key
        nk = _norm_key(name)
        if nk:
            by_norm_name[nk] = key
        hk = _norm_key(entry["handle"])
        if hk:
            by_norm_name[hk] = key

    # Video-Anzahl pro Channel vorberechnen
    vid_count_by_chan: dict[int, int] = {}
    for v in videos.get("videos", []):
        cid = int(v.get("channel_id") or 0)
        if cid:
            vid_count_by_chan[cid] = vid_count_by_chan.get(cid, 0) + 1

    # 2. SAL Videos Channels zuordnen (nicht duplizieren!)
    for c in videos.get("channels", []):
        cid = int(c.get("id") or 0)
        cname = str(c.get("name") or c.get("handle") or f"Channel #{cid}").strip()
        chandle = str(c.get("handle") or "").strip()
        linked_mid = int(c.get("music_artist_id") or c.get("linked_music_artist_id") or 0)

        target_key = None
        if linked_mid and linked_mid in by_music_id:
            target_key = by_music_id[linked_mid]
        elif _norm_key(cname) in by_norm_name:
            target_key = by_norm_name[_norm_key(cname)]
        elif _norm_key(chandle) in by_norm_name:
            target_key = by_norm_name[_norm_key(chandle)]

        if target_key and target_key in by_key:
            if not by_key[target_key]["video_channel"]:
                by_key[target_key]["video_channel"] = c
            by_key[target_key]["video_count"] += vid_count_by_chan.get(cid, 0)

    # 3. SAL Social Fanpages nur an bestehende SAL-Music-Artists koppeln (keine losen Fanpages!)
    for fp in social.get("fanpages", []):
        fid = int(fp.get("id") or 0)
        fname = str(fp.get("display_name") or fp.get("nickname") or fp.get("username") or f"Fanpage #{fid}").strip()
        linked_mid = int(fp.get("music_artist_id") or fp.get("linked_music_artist_id") or 0)

        target_key = None
        if linked_mid and linked_mid in by_music_id:
            target_key = by_music_id[linked_mid]
        elif _norm_key(fname) in by_norm_name:
            target_key = by_norm_name[_norm_key(fname)]
        elif _norm_key(str(fp.get("username") or "")) in by_norm_name:
            target_key = by_norm_name[_norm_key(str(fp.get("username") or ""))]

        if target_key and target_key in by_key:
            if not by_key[target_key]["social_fanpage"]:
                by_key[target_key]["social_fanpage"] = fp

    # Nur echte Artists mit verknüpftem SAL-Music-Profil anzeigen!
    all_items = sorted([v for v in by_key.values() if v.get("music_artist")], key=lambda x: x["name"].lower())
    if STANDALONE_DB_ACTIVE:
        for artist in artist_directory.visible(user):
            entry = next((v for v in all_items if not v.get("agency_id") and
                          v["name"].casefold() == artist["name"].casefold()), None)
            if entry is None:
                entry = dict(key=f"agency:{artist['id']}",name=artist["name"],handle=artist.get("slug",""),
                             music_artist=None,video_channel=None,social_fanpage=None,linked_username="",
                             album_count=0,track_count=0,video_count=0)
                all_items.append(entry)
            entry["agency_id"] = artist["id"]
        all_items.sort(key=lambda item:item["name"].casefold())

    # Zuständigkeits-Filter: Admins sehen alle; Künstler/Manager nur ihre eigenen
    if (user.get("role") or "").lower() == "admin":
        return all_items
    uname_low = (user.get("username") or "").strip().lower()
    scoped = [
        it for it in all_items
        if it.get("agency_id") or (it.get("linked_username") or "").strip().lower() == uname_low
        or _norm_key(it.get("name") or "") == _norm_key(uname_low)
    ]
    return scoped


def resolve_active_artist(request: Request, managed_artists: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not managed_artists:
        return None
    wanted = (request.query_params.get("artist") or request.cookies.get(ACTIVE_ARTIST_COOKIE) or "").strip()
    for a in managed_artists:
        if a["key"] == wanted:
            return a
    return managed_artists[0]


def fetch_agency_artists() -> list[dict[str, Any]]:
    """Lädt alle Künstler direkt aus PostgreSQL (artist_engine) mit Fallback auf SAL Agency."""
    try:
        from artist_engine import list_db_artists
        db_rows = list_db_artists()
        if db_rows:
            return db_rows
    except Exception:
        pass
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/internal/artist-portal/artists")
            if r.status_code == 200:
                d = r.json()
                if d.get("ok") and isinstance(d.get("artists"), list):
                    return d["artists"]
    except Exception:
        pass
    return []


def resolve_agency_artist_id(active_artist: dict[str, Any] | None) -> int | None:
    """Ordnet den aktiven Künstler seiner echten SAL-Agency-Datenbank-ID zu."""
    if not active_artist:
        return None
    if active_artist.get("agency_id"):
        return int(active_artist["agency_id"])
    agency_artists = fetch_agency_artists()
    if not agency_artists:
        return None
    target_norm = _norm_key(active_artist.get("name") or "")
    target_handle = _norm_key(active_artist.get("handle") or "")
    for a in agency_artists:
        anorm = _norm_key(a.get("name") or "")
        aslug = _norm_key(a.get("slug") or "")
        if target_norm and (anorm == target_norm or aslug == target_norm):
            return int(a["id"])
        if target_handle and (anorm == target_handle or aslug == target_handle):
            return int(a["id"])
    return int(agency_artists[0]["id"]) if len(agency_artists) == 1 else None


def _agency_proxy_headers(user: dict[str, str]) -> dict[str, str]:
    tok = jwt.encode(
        {
            "sub": user.get("username") or ADMIN_USERNAME,
            "role": user.get("role") or "artist",
            "iss": "sal-artist",
            "aud": "sal-artist-proxy",
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        SSO_SHARED_SECRET,
        algorithm="HS256",
    )
    return {"X-SAL-Artist-Proxy-Token": tok}


@app.api_route("/agency-proxy/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def agency_live_proxy(request: Request, path: str):
    """
    Authentifizierter Same-Origin-Proxy für die echten SAL-Agency-Module
    (Kummerkasten, Forum, Shop, Header-Banner, Video-Kategorien, Musik-Auswahl,
    Fotos, Mail-Server, Module, News Pro, Releases). Greift direkt auf die
    PostgreSQL-Datenbank von SAL Agency zu – ohne doppelte Datenhaltung!
    """
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    b = _base(request)
    prefix = f"{b}/agency-proxy"
    clean_path = "/" + path.lstrip("/")
    qs = request.url.query
    upstream_url = f"{AGENCY_INTERNAL_URL}{clean_path}" + (f"?{qs}" if qs else "")

    fwd_headers = _agency_proxy_headers(user)
    for h in ("content-type", "accept", "x-requested-with"):
        if request.headers.get(h):
            fwd_headers[h] = request.headers[h]

    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            resp = await client.request(
                request.method,
                upstream_url,
                headers=fwd_headers,
                content=body if body else None,
            )
    except Exception as exc:
        return HTMLResponse(f"<div style='padding:20px;font-family:sans-serif;color:#991b1b;'>Verbindung zu SAL Agency fehlgeschlagen: {html.escape(str(exc))}</div>", status_code=502)

    if resp.status_code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("location") or ""
        if loc.startswith("/") and not loc.startswith(prefix):
            loc = f"{prefix}{loc}"
        return RedirectResponse(loc or f"{prefix}/agency", status_code=resp.status_code)

    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/html" in ctype:
        text_html = resp.text
        # Rewrite absolute internal paths so links, forms, images, and scripts stay inside /agency-proxy
        text_html = re.sub(
            r'''((?:href|action|src|data-url|data-endpoint|data-fetch-url)=["'])(/(?:agency|api|artist-website|static|uploads)/)''',
            rf'\1{prefix}\2',
            text_html,
        )
        embed_shim = f"""
<style>
  body {{ background: #f8fafc !important; margin: 0 !important; padding: 12px 14px 28px !important; }}
  header, .portal-header, .portal-topbar, .topbar, .agency-topbar, .artist-workspace-navs,
  .admin-subnav, .sidebar, .agency-sidebar, nav.main-nav, footer, .sal-suite-footer,
  .mobile-topbar, .site-footer {{ display: none !important; }}
  .portal-shell, .portal-layout, .workspace-layout, .agency-layout, main, .portal-main, .content-wrap {{
    display: block !important; width: 100% !important; max-width: 100% !important;
    margin: 0 !important; padding: 0 !important; grid-template-columns: 1fr !important;
  }}
</style>
<script>
(() => {{
  const PFX = {json.dumps(prefix)};
  const RE_INT = /^\\/(?:agency|api|artist-website|static|uploads)\\//;
  const rewrite = (u) => {{
    if (typeof u === 'string' && RE_INT.test(u) && !u.startsWith(PFX + '/')) {{
      return PFX + u;
    }}
    return u;
  }};
  const origFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {{
    if (typeof input === 'string') input = rewrite(input);
    else if (input && input.url) {{
      try {{
        const parsed = new URL(input.url, location.origin);
        if (parsed.origin === location.origin) {{
          const rw = rewrite(parsed.pathname + parsed.search);
          if (rw !== parsed.pathname + parsed.search) input = new Request(rw, input);
        }}
      }} catch (_) {{}}
    }}
    return origFetch(input, init);
  }};
  const origOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {{
    return origOpen.call(this, method, rewrite(url), ...rest);
  }};
  const patchNode = (node) => {{
    if (!node || node.nodeType !== 1) return;
    for (const attr of ['src', 'href', 'action']) {{
      const v = node.getAttribute && node.getAttribute(attr);
      if (v && RE_INT.test(v) && !v.startsWith(PFX + '/')) node.setAttribute(attr, PFX + v);
    }}
    if (node.querySelectorAll) {{
      node.querySelectorAll('[src^="/"],[href^="/"],[action^="/"]').forEach(el => {{
        for (const attr of ['src', 'href', 'action']) {{
          const v = el.getAttribute(attr);
          if (v && RE_INT.test(v) && !v.startsWith(PFX + '/')) el.setAttribute(attr, PFX + v);
        }}
      }});
    }}
  }};
  document.addEventListener('click', (ev) => {{
    const a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
    if (a) {{
      const h = a.getAttribute('href');
      if (h && RE_INT.test(h) && !h.startsWith(PFX + '/')) a.setAttribute('href', PFX + h);
    }}
  }}, true);
  const notifyHeight = () => {{
    try {{
      const h = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, 720);
      window.parent.postMessage({{ type: 'sal-artist-height', h }}, '*');
    }} catch (_) {{}}
  }};
  window.addEventListener('load', () => {{ patchNode(document.body); notifyHeight(); }});
  new MutationObserver((muts) => {{
    for (const m of muts) {{
      m.addedNodes.forEach(patchNode);
      if (m.type === 'attributes') patchNode(m.target);
    }}
    notifyHeight();
  }}).observe(document.documentElement, {{ childList: true, subtree: true, attributes: true, attributeFilter: ['src', 'href', 'action'] }});
  setInterval(notifyHeight, 800);
}})();
</script>
"""
        if "</head>" in text_html:
            text_html = text_html.replace("</head>", embed_shim + "</head>", 1)
        else:
            text_html = embed_shim + text_html
        return HTMLResponse(text_html, status_code=resp.status_code)

    out_headers = {}
    for h in ("content-disposition", "cache-control"):
        if resp.headers.get(h):
            out_headers[h] = resp.headers[h]
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type"), headers=out_headers)


def fetch_agency_news_posts(artist_name: str) -> list[dict[str, Any]]:
    """Lädt bestehende News-Beiträge direkt aus der SAL-Agency-Datenbank (agency_newspro_posts)."""
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/internal/artist-portal/news", params={"artist_name": artist_name})
            if r.status_code == 200:
                d = r.json()
                if d.get("ok") and isinstance(d.get("posts"), list):
                    return d["posts"]
    except Exception:
        pass
    return []


@app.get("/cover/album/{album_id}")
def proxy_album_cover(album_id: int):
    """Proxyt Album-Cover zuverlässig direkt über das interne Docker-Netzwerk von SAL Music."""
    with httpx.Client(timeout=4.0) as client:
        for base in MUSIC_INTERNAL_CANDIDATES:
            try:
                r = client.get(f"{base}/api/albums/{album_id}/cover")
                if r.status_code == 200 and r.content:
                    ctype = r.headers.get("content-type", "image/webp")
                    return Response(content=r.content, media_type=ctype, headers={"Cache-Control": "public, max-age=3600"})
            except Exception:
                continue
    return Response(status_code=404)


def fetch_footer_html() -> str:
    fallback = (
        '<div style="margin-top:32px;padding:14px 18px;border-top:1px solid #e2e8f0;'
        'display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;'
        'gap:10px;font-size:13px;color:#475569;">'
        '<span>Powered by <strong>SAL Suite</strong> v' + html.escape(_read_central_version()) + ' (Open-Source Self-Hosted)</span>'
        '<span style="display:flex;gap:14px;flex-wrap:wrap;">'
        f'<a href="{DEFAULT_GITHUB_URL}" target="_blank" rel="noopener" style="color:#0f172a;font-weight:600;text-decoration:none;">GitHub Repository</a>'
        f'<a href="{DEFAULT_DONATE_URL}" target="_blank" rel="noopener" style="color:#2563eb;font-weight:600;text-decoration:none;">Projekt unterstützen (PayPal)</a>'
        "</span></div>"
    )
    try:
        with httpx.Client(timeout=1.5) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/internal/license/footer")
            if r.status_code == 200:
                p = r.json()
                if not p.get("show_footer", True):
                    return ""
                if p.get("html"):
                    return str(p["html"])
    except Exception:
        pass
    return fallback


# ==============================================================================
# Modernes Artist-Studio-Design + Künstler-Auswahlfeld oben links
# ==============================================================================
STUDIO_CSS = """
:root {
  --bg: #f1f5f9; --surface: #ffffff; --surface-alt: #f8fafc; --border: #e2e8f0;
  --text: #0f172a; --muted: #64748b; --accent: #7c3aed; --accent-hover: #6d28d9; --radius: 14px;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }
.layout { display: flex; min-height: 100vh; }
.sidebar { width: 270px; background: linear-gradient(180deg, #1e1b4b 0%, #0f172a 100%); color: #e2e8f0; padding: 20px 16px; display: flex; flex-direction: column; gap: 8px; flex-shrink: 0; }
.brand { font-size: 18px; font-weight: 800; color: #fff; padding: 4px 8px 12px; border-bottom: 1px solid rgba(255,255,255,0.12); margin-bottom: 6px; }
.brand small { display: block; font-size: 11px; font-weight: 500; color: #a5b4fc; margin-top: 2px; }
.artist-switcher-box { background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); border-radius: 11px; padding: 10px; margin-bottom: 8px; }
.artist-switcher-box label { color: #c7d2fe; font-size: 11px; text-transform: uppercase; letter-spacing: .05em; margin-bottom: 5px; }
.artist-switcher-box select { width: 100%; padding: 8px 10px; border-radius: 8px; border: 1px solid rgba(255,255,255,0.2); background: #0f172a; color: #fff; font-size: 13px; font-weight: 600; }
.nav-link { display: flex; align-items: center; gap: 10px; padding: 8px 12px; border-radius: 10px; color: #cbd5e1; text-decoration: none; font-size: 13.5px; font-weight: 500; }
.nav-link:hover, .nav-link.active { background: rgba(124, 58, 237, 0.34); color: #fff; font-weight: 600; }
.nav-group-label { font-size: 10.5px; font-weight: 800; letter-spacing: .08em; text-transform: uppercase; color: #818cf8; padding: 12px 10px 4px; margin-top: 4px; border-top: 1px solid rgba(255,255,255,0.08); }
.nav-group-label:first-child { border-top: 0; margin-top: 0; padding-top: 4px; }
.nav-accordion { margin-top: 4px; border-top: 1px solid rgba(255,255,255,0.08); padding-top: 4px; }
.nav-accordion summary { list-style: none; cursor: pointer; display: flex; justify-content: space-between; align-items: center; font-size: 11px; font-weight: 800; letter-spacing: .07em; text-transform: uppercase; color: #a5b4fc; padding: 8px 10px; border-radius: 8px; user-select: none; }
.nav-accordion summary::-webkit-details-marker { display: none; }
.nav-accordion summary:hover { background: rgba(255,255,255,0.06); color: #fff; }
.nav-accordion summary::after { content: "▸"; font-size: 11px; transition: transform .15s; }
.nav-accordion[open] summary::after { transform: rotate(90deg); }
.nav-accordion-items { display: flex; flex-direction: column; gap: 2px; padding: 2px 0 4px 4px; }
.sal-chat-fab { position: fixed; right: 0; top: 50%; transform: translateY(-50%); z-index: 9990; display: inline-flex; align-items: center; gap: 8px; padding: 14px 10px; border-radius: 12px 0 0 12px; border: 1px solid rgba(255,255,255,.16); border-right: 0; background: linear-gradient(180deg, #7c3aed, #2563eb); color: #fff; font-size: 13px; font-weight: 700; cursor: pointer; box-shadow: -6px 4px 24px rgba(37,99,235,.35); writing-mode: vertical-rl; text-orientation: mixed; letter-spacing: .03em; }
.sal-chat-drawer { position: fixed; top: 0; right: 0; bottom: 0; width: min(390px, 95vw); background: #0f172a; border-left: 1px solid #1e293b; box-shadow: -12px 0 36px rgba(15,23,42,.45); z-index: 9995; display: flex; flex-direction: column; transform: translateX(105%); transition: transform .22s ease; }
.sal-chat-drawer.open { transform: translateX(0); }
.sal-chat-drawer-head { display: flex; justify-content: space-between; align-items: center; padding: 12px 16px; background: #1e1b4b; color: #fff; font-weight: 700; font-size: 14px; }
.sal-chat-drawer iframe { flex: 1; width: 100%; border: 0; background: #0f172a; }
.stat-bar-track { height: 10px; background: #e2e8f0; border-radius: 999px; overflow: hidden; }
.stat-bar-fill { height: 100%; background: linear-gradient(90deg, #7c3aed, #2563eb); border-radius: 999px; }
.module-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(265px, 1fr)); gap: 14px; }
.module-card { border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; background: var(--surface-alt); display: flex; flex-direction: column; gap: 8px; }
.main { flex: 1; padding: 22px 28px; max-width: 1420px; width: 100%; margin: 0 auto; }
.topbar { display: flex; justify-content: space-between; align-items: flex-start; gap: 14px; flex-wrap: wrap; margin-bottom: 20px; }
.topbar h1 { margin: 0; font-size: 24px; font-weight: 800; }
.topbar p { margin: 4px 0 0; color: var(--muted); font-size: 14px; }
.profile-menu { position: relative; }
.profile-btn { display: inline-flex; align-items: center; gap: 8px; padding: 8px 14px; border-radius: 999px; border: 1px solid var(--border); background: #fff; color: var(--text); font-size: 13px; font-weight: 700; cursor: pointer; box-shadow: 0 1px 3px rgba(15,23,42,0.06); }
.profile-avatar { width: 26px; height: 26px; border-radius: 50%; background: linear-gradient(135deg, #7c3aed, #2563eb); color: #fff; display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 800; }
.profile-dropdown { display: none; position: absolute; right: 0; top: calc(100% + 8px); width: 320px; background: #0f172a; color: #f8fafc; border: 1px solid #1e293b; border-radius: 16px; box-shadow: 0 18px 42px rgba(2,6,23,.55); padding: 10px; z-index: 999; max-height: 82vh; overflow-y: auto; }
.profile-dropdown.open { display: block; }
.profile-head { padding: 8px 10px 10px; border-bottom: 1px solid #1e293b; margin-bottom: 6px; font-size: 13px; color: #f8fafc; }
.profile-sec-lbl { font-size: 10.5px; font-weight: 800; letter-spacing: .07em; text-transform: uppercase; color: #94a3b8; padding: 8px 10px 4px; margin-top: 4px; border-top: 1px solid #1e293b; }
.profile-item { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-radius: 10px; color: #e2e8f0; text-decoration: none; font-size: 13.5px; font-weight: 600; }
.profile-item:hover { background: #1e293b; color: #fff; }
.profile-switch-card { display: block; padding: 9px 11px; border-radius: 12px; background: rgba(30,41,59,.55); border: 1px solid rgba(51,65,85,.7); margin: 5px 2px; text-decoration: none; color: #f8fafc; }
.profile-switch-card.is-active { background: rgba(37,99,235,.22); border-color: rgba(96,165,250,.65); }
.profile-switch-card:hover { background: rgba(37,99,235,.18); border-color: rgba(96,165,250,.55); }
.profile-pill-row { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
.profile-mini-pill { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; border: 1px solid #334155; background: #0f172a; color: #cbd5e1; }
.profile-plat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 4px 2px; }
.grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 14px; margin-bottom: 20px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 18px 20px; box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05); margin-bottom: 18px; }
.kpi-val { font-size: 26px; font-weight: 800; }
.kpi-lbl { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; margin-top: 4px; }
.badge { display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.badge-ok { background: #dcfce7; color: #166534; }
.badge-err { background: #fee2e2; color: #991b1b; }
.badge-info { background: #ede9fe; color: #5b21b6; }
.badge-blue { background: #dbeafe; color: #1e40af; }
.btn { display: inline-flex; align-items: center; gap: 6px; padding: 8px 13px; border-radius: 9px; border: 1px solid var(--border); background: #fff; color: var(--text); font-size: 13px; font-weight: 600; cursor: pointer; text-decoration: none; }
.btn-primary { background: var(--accent); color: #fff; border-color: var(--accent); }
.btn-primary:hover { background: var(--accent-hover); }
.btn-sm { padding: 5px 9px; font-size: 12px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: middle; }
th { font-size: 12px; text-transform: uppercase; color: var(--muted); background: var(--surface-alt); }
input[type=text], input[type=password], input[type=url], input[type=email], select, textarea { width: 100%; padding: 9px 12px; border: 1px solid #cbd5e1; border-radius: 9px; font-size: 14px; background: #fff; }
textarea { min-height: 90px; resize: vertical; }
label { display: block; font-size: 13px; font-weight: 600; margin-bottom: 4px; color: #334155; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 14px; }
.alert { padding: 12px 15px; border-radius: 10px; margin-bottom: 16px; font-size: 14px; }
.alert-ok { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
.alert-err { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
.tabs-bar { display: flex; flex-wrap: wrap; gap: 8px; }
.mobile-nav-btn { display: none; }
.album-filter-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: end; margin-bottom: 16px; }
.album-filter-bar > div { flex: 1 1 180px; }
.pill-group { display: flex; flex-wrap: wrap; gap: 6px; }
.pill-btn { padding: 7px 13px; border-radius: 999px; border: 1px solid var(--border); background: #fff; color: var(--text); font-size: 13px; font-weight: 600; cursor: pointer; }
.pill-btn.active { background: var(--accent); color: #fff; border-color: var(--accent); }
.album-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(255px, 1fr)); gap: 16px; margin-bottom: 22px; }
.album-card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); overflow: hidden; display: flex; flex-direction: column; box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05); transition: transform .15s, box-shadow .15s; }
.album-card:hover { transform: translateY(-2px); box-shadow: 0 8px 20px rgba(15, 23, 42, 0.09); }
.album-cover { width: 100%; aspect-ratio: 1 / 1; background: linear-gradient(135deg, #312e81 0%, #7c3aed 55%, #2563eb 100%); display: flex; align-items: center; justify-content: center; position: relative; overflow: hidden; color: rgba(255,255,255,0.85); font-size: 52px; }
.album-cover img { width: 100%; height: 100%; object-fit: cover; display: block; }
.album-type-tag { position: absolute; top: 10px; left: 10px; background: rgba(15, 23, 42, 0.82); color: #fff; padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; backdrop-filter: blur(4px); }
.album-body { padding: 14px 16px; display: flex; flex-direction: column; gap: 6px; flex: 1; }
.album-title { font-size: 16px; font-weight: 800; color: var(--text); margin: 0; line-height: 1.3; }
.album-meta { font-size: 13px; color: var(--muted); }
.album-tracks-box { margin-top: 8px; border-top: 1px solid var(--border); padding-top: 8px; font-size: 13px; }
.album-tracks-box summary { cursor: pointer; font-weight: 600; color: var(--accent); user-select: none; }
.album-track-list { list-style: none; padding: 6px 0 0; margin: 0; display: flex; flex-direction: column; gap: 4px; }
.album-track-list li { display: flex; justify-content: space-between; gap: 8px; padding: 4px 6px; border-radius: 6px; background: var(--surface-alt); font-size: 12px; }
.news-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(270px, 1fr)); gap: 16px; margin-top: 14px; }
.news-card { background: #fff; border: 1px solid var(--border); border-radius: 14px; overflow: hidden; display: flex; flex-direction: column; box-shadow: 0 2px 6px rgba(15,23,42,0.05); }
.news-thumb { width: 100%; aspect-ratio: 16/9; background: linear-gradient(135deg, #1e1b4b, #4c1d95); display: flex; align-items: center; justify-content: center; color: rgba(255,255,255,0.7); font-size: 34px; overflow: hidden; }
.news-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.news-card-body { padding: 14px; display: flex; flex-direction: column; gap: 8px; flex: 1; }
.sel-music-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 12px; margin: 14px 0; }
.sel-music-item { display: flex; align-items: center; gap: 11px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 12px; background: #fff; cursor: pointer; }
.sel-music-item img { width: 52px; height: 52px; border-radius: 8px; object-fit: cover; flex-shrink: 0; background: #1e293b; }
.sal-modal-backdrop { display: none; position: fixed; inset: 0; background: rgba(15,23,42,0.68); z-index: 9999; align-items: center; justify-content: center; padding: 18px; backdrop-filter: blur(3px); }
.sal-modal-backdrop.open { display: flex; }
.sal-modal { background: #fff; border-radius: 16px; width: 100%; max-width: 920px; max-height: 92vh; overflow: auto; padding: 22px 24px; box-shadow: 0 25px 60px rgba(0,0,0,0.35); }
.rte-toolbar { display: flex; flex-wrap: wrap; gap: 6px; padding: 8px; background: #f8fafc; border: 1px solid #cbd5e1; border-bottom: 0; border-radius: 9px 9px 0 0; }
.rte-toolbar button { padding: 5px 10px; border: 1px solid #cbd5e1; background: #fff; border-radius: 6px; font-size: 12px; font-weight: 700; cursor: pointer; }
.rte-toolbar button:hover { background: #e2e8f0; }
.rte-editor { min-height: 240px; padding: 12px 14px; border: 1px solid #cbd5e1; border-radius: 0 0 9px 9px; background: #fff; outline: none; font-size: 14px; line-height: 1.6; }
.hb-preview { position: relative; border-radius: 16px; overflow: hidden; background: linear-gradient(135deg, #0f172a, #1e293b); min-height: 210px; margin-bottom: 16px; border: 1px solid #334155; }
.hb-preview-cover { width: 100%; height: 220px; object-fit: cover; display: block; opacity: 0.9; }
.hb-preview-overlay { position: absolute; left: 20px; bottom: 18px; display: flex; align-items: center; gap: 14px; color: #fff; text-shadow: 0 2px 8px rgba(0,0,0,0.65); }
.hb-preview-logo { width: 78px; height: 78px; background: #1e293b; border: 3px solid #fff; overflow: hidden; display: flex; align-items: center; justify-content: center; font-size: 28px; }
.hb-preview-logo img { width: 100%; height: 100%; object-fit: cover; }
@media (max-width: 900px) {
  .layout { flex-direction: column; }
  .sidebar { width: 100%; padding: 14px; }
  .sidebar-links { display: none; flex-direction: column; gap: 6px; margin-top: 8px; }
  .sidebar-links.open { display: flex; }
  .mobile-nav-btn { display: inline-flex; }
  .main { padding: 16px; }
}
"""


def _artist_profile_switcher(request: Request, managed_artists: list[dict[str, Any]] | None = None, active_artist: dict[str, Any] | None = None) -> str:
    b = _base(request)
    u = get_current_user(request) or {"username": ADMIN_USERNAME, "role": "artist"}
    uname = u.get("username") or "artist"
    role = u.get("role") or "artist"
    cur_label = (active_artist.get("name") if active_artist else "") or uname
    initial = (cur_label[:1] or "A").upper()
    be_item = f'<a class="profile-item" href="{html.escape(BACKEND_PUBLIC_URL)}/sso/start"><span>⚙️</span><span>SAL Backend</span></a>' if role == "admin" else ""

    switch_cards = ""
    if managed_artists:
        cur_path = request.url.path or "/"
        parts = []
        for a in managed_artists:
            is_act = bool(active_artist and a["key"] == active_artist["key"])
            pills = []
            if a.get("music_artist"):
                pills.append(f'<span class="profile-mini-pill">Artist{" ✓" if is_act else ""}</span>')
            if a.get("social_fanpage"):
                pills.append(f'<span class="profile-mini-pill">Fanpage{" ✓" if is_act else ""}</span>')
            if a.get("video_channel"):
                pills.append(f'<span class="profile-mini-pill">Channel{" ✓" if is_act else ""}</span>')
            parts.append(
                f'<a class="profile-switch-card {"is-active" if is_act else ""}" href="{b}/select-artist?artist={quote(a["key"])}&next={quote(cur_path)}">'
                f'<div style="display:flex;align-items:center;gap:9px;"><span class="profile-avatar" style="width:28px;height:28px;font-size:12px;">🎵</span>'
                f'<strong style="font-size:13.5px;">{html.escape(a["name"])}</strong></div>'
                f'<div class="profile-pill-row">{"".join(pills)}</div></a>'
            )
        switch_cards = f'<div class="profile-sec-lbl">Profil / Seite wechseln</div>{"".join(parts)}'

    return f"""
    <div class="profile-menu">
      <button type="button" class="profile-btn" onclick="document.getElementById('artistProfileDrop').classList.toggle('open')">
        <span class="profile-avatar">{html.escape(initial)}</span>
        <span>{html.escape(cur_label)}</span>
        <span style="font-size:11px;color:#64748b;">▾</span>
      </button>
      <div id="artistProfileDrop" class="profile-dropdown">
        <div class="profile-head">
          <strong style="font-size:15px;">{html.escape(cur_label)}</strong><br>
          <span style="color:#94a3b8;font-size:12px;">🎵 SAL Artist Studio · {html.escape(uname)}</span>
        </div>
        <a class="profile-item" href="{b}/profile"><span>✏️</span><span>Künstlerprofil bearbeiten</span></a>
        <a class="profile-item" href="{html.escape(SSO_PUBLIC_URL)}"><span>👤</span><span>Benutzer- &amp; Kontoeinstellungen</span></a>
        <a class="profile-item" href="{html.escape(SSO_PUBLIC_URL)}#security"><span>🔐</span><span>Passwort &amp; Sicherheit</span></a>
        {be_item}
        {switch_cards}
        <div class="profile-sec-lbl">Plattformen</div>
        <div class="profile-plat-grid">
          <a class="profile-item" href="{html.escape(VIDEO_PUBLIC_URL)}/"><span>🎬</span><span>Videos</span></a>
          <a class="profile-item" href="{html.escape(MUSIC_PUBLIC_URL)}/"><span>🎵</span><span>Music</span></a>
          <a class="profile-item" href="{html.escape(SOCIAL_PUBLIC_URL)}/"><span>🌐</span><span>Social</span></a>
          <a class="profile-item" href="{html.escape(CHAT_PUBLIC_URL)}/"><span>💬</span><span>Chat</span></a>
          <a class="profile-item" href="{html.escape(CLOUD_PUBLIC_URL)}/"><span>☁️</span><span>Cloud</span></a>
          <a class="profile-item" href="{html.escape(PHOTOS_PUBLIC_URL)}/"><span>🖼️</span><span>Photos</span></a>
        </div>
        <div class="profile-sec-lbl" style="padding-top:6px;">
          <a class="profile-item" href="{b}/logout" style="color:#f87171;padding:6px 4px;"><span>⏻</span><span>Abmelden</span></a>
        </div>
      </div>
    </div>
    <script>
      document.addEventListener('click', function(e) {{
        const m = document.querySelector('.profile-menu');
        const d = document.getElementById('artistProfileDrop');
        if (m && d && !m.contains(e.target)) d.classList.remove('open');
      }});
    </script>
    """


def render_page(
    request: Request,
    active: str,
    title: str,
    subtitle: str,
    body: str,
    managed_artists: list[dict[str, Any]],
    active_artist: dict[str, Any] | None,
    flash: str = "",
    error: str = "",
) -> HTMLResponse:
    b = _base(request)
    cur_path = request.url.path or "/"
    switcher_html = ""
    if managed_artists:
        opts = "".join(
            f'<option value="{html.escape(a["key"])}" {"selected" if active_artist and a["key"] == active_artist["key"] else ""}>'
            f'{html.escape(a["name"])}</option>'
            for a in managed_artists
        )
        switcher_html = f"""
        <div class="artist-switcher-box">
          <form method="get" action="{b}/select-artist">
            <input type="hidden" name="next" value="{html.escape(cur_path)}">
            <label for="sidebarArtistSelect">🎤 Aktiver Künstler ({len(managed_artists)})</label>
            <select id="sidebarArtistSelect" name="artist" onchange="this.form.submit()">
              {opts}
            </select>
          </form>
        </div>
        """

    cur_sec = (request.query_params.get("sec") or "").strip().lower()
    active_key = f"web:{cur_sec}" if active == "website" and cur_sec else ("web:domains" if active == "website" else active)

    top_groups = [
        ("STUDIO", [
            ("home", f"{b}/", "🎛️", "Studio-Übersicht"),
            ("stats", f"{b}/stats", "📊", "Statistiken"),
            ("profile", f"{b}/profile", "🎤", "Profil, Label & Kanäle"),
        ]),
        ("MUSIK & VIDEOS", [
            ("music", f"{b}/music", "💿", "Musik-Verwaltung"),
            ("videos", f"{b}/videos", "📹", "Video-Verwaltung"),
            ("web:link_lists", f"{b}/website?sec=link_lists", "🔗", "Linklisten"),
        ]),
    ]
    accordion_groups = [
        ("KÜNSTLER-WEBSITE", [
            ("web:domains", f"{b}/website?sec=domains", "🌐", "Website & Kontakt"),
            ("web:banner", f"{b}/website?sec=banner", "🎨", "Header-Banner"),
            ("web:menu", f"{b}/website?sec=menu", "🧭", "Menü verwalten"),
            ("web:modules", f"{b}/website?sec=modules", "🧩", "Module"),
            ("web:mail", f"{b}/website?sec=mail", "📧", "Mail-Server"),
        ]),
        ("WEBSITE-SEITEN & COMMUNITY", [
            ("web:startseite", f"{b}/website?sec=startseite", "🏠", "Startseite"),
            ("web:geschichte", f"{b}/website?sec=geschichte", "📖", "Meine Geschichte"),
            ("web:musik", f"{b}/website?sec=musik", "🎵", "Musik-Seite"),
            ("web:videos", f"{b}/website?sec=videos", "🎬", "Video-Seite"),
            ("web:fotos", f"{b}/website?sec=fotos", "🖼️", "Fotos / Galerie"),
            ("web:live", f"{b}/website?sec=live", "🔴", "Live-Stream"),
            ("web:news", f"{b}/website?sec=news", "📰", "News & Blog Pro"),
            ("web:website_news", f"{b}/website?sec=website_news", "🗞️", "Website-News"),
            ("web:kummerkasten", f"{b}/website?sec=kummerkasten", "💌", "Kummerkasten"),
            ("web:forum", f"{b}/website?sec=forum", "💬", "Forum"),
        ]),
        ("KÜNSTLER-SHOP", [
            ("web:shop", f"{b}/website?sec=shop", "⚙️", "Shop-Einstellungen"),
            ("web:shop_items", f"{b}/website?sec=shop_items", "🛍️", "Artikel"),
            ("web:shop_categories", f"{b}/website?sec=shop_categories", "🏷️", "Kategorien"),
            ("web:shop_orders", f"{b}/website?sec=shop_orders", "📦", "Bestellungen"),
        ]),
    ]
    nav_parts: list[str] = []
    for grp_title, items in top_groups:
        nav_parts.append(f'<div class="nav-group-label">{html.escape(grp_title)}</div>')
        for key, href, icon, label in items:
            nav_parts.append(
                f'<a class="nav-link {"active" if active_key == key else ""}" href="{href}"><span>{icon}</span><span>{label}</span></a>'
            )
    for grp_title, items in accordion_groups:
        is_open = any(active_key == key for key, _, _, _ in items)
        links = "".join(
            f'<a class="nav-link {"active" if active_key == key else ""}" href="{href}"><span>{icon}</span><span>{label}</span></a>'
            for key, href, icon, label in items
        )
        nav_parts.append(
            f'<details class="nav-accordion" {"open" if is_open else ""}>'
            f'<summary>{html.escape(grp_title)}</summary>'
            f'<div class="nav-accordion-items">{links}</div></details>'
        )
    nav_html = "".join(nav_parts)
    flash_html = f'<div class="alert alert-ok">{html.escape(flash)}</div>' if flash else ""
    error_html = f'<div class="alert alert-err">{html.escape(error)}</div>' if error else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="de">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)} – SAL Artist</title><style>{STUDIO_CSS}</style></head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <div class="brand">🎤 SAL Artist<small>Künstler- &amp; Label-Studio v{APP_VERSION}</small></div>
      <button type="button" class="btn btn-sm mobile-nav-btn" onclick="document.getElementById('artistNav').classList.toggle('open')">☰ Menü</button>
    </div>
    {switcher_html}
    <nav id="artistNav" class="sidebar-links">
      {nav_html}
    </nav>
  </aside>
  <main class="main">
    <div class="topbar">
      <div><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></div>
      {_artist_profile_switcher(request, managed_artists, active_artist)}
    </div>
    {flash_html}{error_html}{body}{fetch_footer_html()}
  </main>
</div>
<button type="button" class="sal-chat-fab" onclick="toggleSalChatDrawer()" title="SAL Chat öffnen">💬 SAL Chat</button>
<aside id="salChatDrawer" class="sal-chat-drawer" aria-label="SAL Chat">
  <div class="sal-chat-drawer-head">
    <span>💬 SAL Chat</span>
    <div style="display:flex;gap:8px;align-items:center;">
      <a href="{html.escape(CHAT_PUBLIC_URL)}/" target="_blank" rel="noopener" style="color:#a5b4fc;font-size:12px;text-decoration:none;">↗ Vollbild</a>
      <button type="button" onclick="toggleSalChatDrawer()" style="background:transparent;border:0;color:#fff;font-size:18px;cursor:pointer;line-height:1;">✕</button>
    </div>
  </div>
  <iframe id="salChatFrame" data-src="{html.escape(CHAT_PUBLIC_URL)}/" title="SAL Chat"></iframe>
</aside>
<script>
  function toggleSalChatDrawer() {{
    const d = document.getElementById('salChatDrawer');
    const f = document.getElementById('salChatFrame');
    if (!d) return;
    d.classList.toggle('open');
    if (d.classList.contains('open') && f && !f.src) {{
      f.src = f.dataset.src || '';
    }}
  }}
</script>
</body>
</html>""")


# ==============================================================================
# Künstler-Wechsler & Auth (SSO + Fallback)
# ==============================================================================
@app.get("/select-artist")
def select_artist(request: Request, artist: str = "", next: str = "/"):
    safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
    resp = RedirectResponse(_url(request, safe_next), status_code=303)
    if artist.strip():
        resp.set_cookie(ACTIVE_ARTIST_COOKIE, artist.strip(), httponly=True, samesite="lax", max_age=86400 * 30)
    return resp


@app.get("/sso/start")
def sso_start(request: Request):
    state = secrets.token_urlsafe(24)
    host = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
    login_origin = PUBLIC_BASE_URL if SSO_PUBLIC_URL.endswith("/sso") else SSO_PUBLIC_URL
    target = f"{login_origin}/agency/artist-login?{urlencode({'state': state, 'alias': host})}"
    resp = RedirectResponse(target, status_code=303)
    resp.set_cookie(SSO_STATE_COOKIE, state, httponly=True, samesite="lax", max_age=300)
    return resp


@app.get("/sso/callback")
def sso_callback(request: Request, token: str = ""):
    expected_state = request.cookies.get(SSO_STATE_COOKIE, "")
    try:
        claims = jwt.decode(token, SSO_SHARED_SECRET, algorithms=["HS256"], issuer="sal-agency", audience="sal-artist")
        if expected_state and claims.get("state") != expected_state:
            raise ValueError("State mismatch")
        username = str(claims.get("name") or ADMIN_USERNAME)
        role = str(claims.get("role") or "artist")
        resp = RedirectResponse(_url(request, "/"), status_code=303)
        resp.set_cookie(COOKIE_NAME, _sign_session(username, role), httponly=True, samesite="lax")
        resp.delete_cookie(SSO_STATE_COOKIE)
        return resp
    except Exception:
        return RedirectResponse(_url(request, "/login?error=" + quote("SAL SSO Anmeldung fehlgeschlagen oder abgelaufen.")), status_code=303)


_SAL_SSO_POLICY_CACHE: dict = {"ts": 0.0, "enforced": False, "allow_fallback": True}


def _get_sso_policy() -> tuple[bool, bool]:
    now = time.time()
    if now - float(_SAL_SSO_POLICY_CACHE["ts"]) < 5.0:
        return bool(_SAL_SSO_POLICY_CACHE["enforced"]), bool(_SAL_SSO_POLICY_CACHE["allow_fallback"])
    base = (os.environ.get("SAL_BACKEND_INTERNAL_URL") or "http://sal-backend:8000").strip().rstrip("/")
    enforced, allow_fallback = False, True
    try:
        import urllib.request as _ureq
        with _ureq.urlopen(f"{base}/internal/backend/policy", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        pol = (data or {}).get("sso_policy") or {}
        enforced = bool(pol.get("enforce_all")) or bool((pol.get("platforms") or {}).get("artist"))
        allow_fallback = bool(pol.get("allow_local_admin_fallback", True))
    except Exception:
        pass
    _SAL_SSO_POLICY_CACHE.update({"ts": now, "enforced": enforced, "allow_fallback": allow_fallback})
    return enforced, allow_fallback


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not error and (not allow_fallback or request.query_params.get("local_admin") != "1"):
        return RedirectResponse(_url(request, "/sso/start"), status_code=303)
    b = _base(request)
    err_box = f'<div class="alert alert-err">{html.escape(error)}</div>' if error else ""
    local_box = ""
    if not sso_enforced or allow_fallback:
        local_box = f"""
    <details>
      <summary style="cursor:pointer;font-size:13px;color:#64748b;margin-bottom:10px;">Lokaler Login (Fallback)</summary>
      <form method="post" action="{b}/login" style="display:flex;flex-direction:column;gap:12px;margin-top:10px;">
        <div><label>Benutzername</label><input type="text" name="username" value="{html.escape(ADMIN_USERNAME)}" required></div>
        <div><label>Passwort</label><input type="password" name="password" required></div>
        <button type="submit" class="btn" style="justify-content:center;">Lokal einloggen</button>
      </form>
    </details>"""
    return HTMLResponse(f"""<!doctype html>
<html lang="de">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Anmelden – SAL Artist</title><style>{STUDIO_CSS}</style></head>
<body style="display:flex;align-items:center;justify-content:center;min-height:100vh;padding:18px;">
  <div class="card" style="max-width:420px;width:100%;">
    <h1 style="margin:0 0 6px;font-size:22px;">🎤 SAL Artist Studio</h1>
    <p style="margin:0 0 16px;color:#64748b;font-size:14px;">Verwalte Künstlerprofile, Label, Website, Video-Channels &amp; Releases zentral per API.</p>
    {err_box}
    <a href="{b}/sso/start" class="btn btn-primary" style="width:100%;justify-content:center;margin-bottom:14px;">🔐 Mit SAL Login (SSO) anmelden</a>{local_box}
  </div>
</body>
</html>""")


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not allow_fallback:
        return RedirectResponse(_url(request, "/login?error=" + quote("Anmeldung nur über SAL Login (SSO) erlaubt.")), status_code=303)
    if not ADMIN_PASSWORD:
        return RedirectResponse(_url(request, "/login?error=" + quote("Zugangsdaten nicht konfiguriert.")), status_code=303)
    if hmac.compare_digest(username.strip(), ADMIN_USERNAME) and hmac.compare_digest(password, ADMIN_PASSWORD):
        resp = RedirectResponse(_url(request, "/"), status_code=303)
        resp.set_cookie(COOKIE_NAME, _sign_session(username.strip(), "admin"), httponly=True, samesite="lax")
        return resp
    return RedirectResponse(_url(request, "/login?error=" + quote("Ungültiger Benutzername oder Passwort.")), status_code=303)


@app.get("/logout")
def logout(request: Request):
    resp = RedirectResponse(_url(request, "/login"), status_code=303)
    resp.delete_cookie(COOKIE_NAME)
    resp.delete_cookie(ACTIVE_ARTIST_COOKIE)
    return resp


# ==============================================================================
# 1. Studio-Übersicht (inkl. deduplizierter Tabelle aller verwalteten Künstler)
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
def studio_home(request: Request, flash: str = "", error: str = ""):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    b = _base(request)
    music = fetch_music_data()
    videos = fetch_video_data()
    social = fetch_social_data()
    managed = build_unified_artists(user, music, videos, social)
    active_artist = resolve_active_artist(request, managed)
    state = load_website_state()

    m_badge = '<span class="badge badge-ok">API verbunden</span>' if music["ok"] else f'<span class="badge badge-err">Offline ({html.escape(music["error"])})</span>'
    v_badge = '<span class="badge badge-ok">API verbunden</span>' if videos["ok"] else f'<span class="badge badge-err">Offline ({html.escape(videos["error"])})</span>'
    s_badge = '<span class="badge badge-ok">API verbunden</span>' if social["ok"] else f'<span class="badge badge-err">Offline ({html.escape(social["error"])})</span>'

    artist_rows = []
    for a in managed:
        is_sel = active_artist and a["key"] == active_artist["key"]
        badges = []
        if a["music_artist"]:
            badges.append('<span class="badge badge-info">🎵 SAL Music</span>')
        if a["video_channel"]:
            badges.append('<span class="badge badge-blue">🎬 SAL Videos</span>')
        if a["social_fanpage"]:
            badges.append('<span class="badge badge-ok">🌐 SAL Social</span>')
        if a.get("agency_id"):
            badges.append('<span class="badge badge-ok">SAL Agency</span>')
        wcfg = get_artist_website_cfg(state, a["key"], a["name"])
        dom = wcfg.get("primary_domain") or "–"
        artist_rows.append(f"""
        <tr style="{'background:#f5f3ff;' if is_sel else ''}">
          <td><strong>{html.escape(a['name'])}</strong> {'<span class="badge badge-ok">Aktiv</span>' if is_sel else ''}<br><small style="color:#64748b;">{html.escape(a['handle'] or '')}</small></td>
          <td>{' '.join(badges)}</td>
          <td>{a['album_count']} Alben · {a['track_count']} Tracks · {a['video_count']} Videos</td>
          <td><code>{html.escape(dom)}</code></td>
          <td>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <a class="btn btn-sm btn-primary" href="{b}/select-artist?artist={quote(a['key'])}&next=/website">🌍 Website</a>
              <a class="btn btn-sm" href="{b}/select-artist?artist={quote(a['key'])}&next=/music">🎵 Musik</a>
              <a class="btn btn-sm" href="{b}/select-artist?artist={quote(a['key'])}&next=/profile">🎤 Profil</a>
            </div>
          </td>
        </tr>
        """)

    active_name = active_artist["name"] if active_artist else "Kein Künstler zugeordnet"
    w_active = get_artist_website_cfg(state, active_artist["key"], active_artist["name"]) if active_artist else _default_website_entry()

    body = f"""
    <div class="grid-kpi">
      <div class="card"><div class="kpi-val">{len(managed)}</div><div class="kpi-lbl">Verwaltete Künstler (eindeutig)</div></div>
      <div class="card"><div class="kpi-val">{active_artist['album_count'] if active_artist else 0} / {active_artist['track_count'] if active_artist else 0}</div><div class="kpi-lbl">Alben / Tracks ({html.escape(active_name)})</div></div>
      <div class="card"><div class="kpi-val">{active_artist['video_count'] if active_artist else 0}</div><div class="kpi-lbl">Videos ({html.escape(active_name)})</div></div>
      <div class="card"><div class="kpi-val" style="font-size:18px;">{html.escape(w_active.get('primary_domain') or '–')}</div><div class="kpi-lbl">Website-Domain</div></div>
    </div>

    <div class="card">
      {artist_directory.panel(b) if STANDALONE_DB_ACTIVE and user.get("role")=="admin" else ""}
      <h2 style="margin-top:0;">🎤 Deine verwalteten Künstler (Verknüpfungen gebündelt)</h2>
      <p style="color:#64748b;margin-top:0;">Jeder Künstler wird genau <strong>einmal</strong> angezeigt – auch wenn er mit SAL Music, SAL Videos und SAL Social verknüpft ist. Über das Auswahlfeld oben links kannst du jederzeit wechseln.</p>
      <div class="table-wrap"><table>
        <thead><tr><th>Künstler</th><th>Verknüpfte Plattformen</th><th>Inhalte</th><th>Website-Domain</th><th>Verwalten</th></tr></thead>
        <tbody>{''.join(artist_rows) or '<tr><td colspan="5" style="color:#64748b;">Dir sind aktuell noch keine Künstler zugeordnet.</td></tr>'}</tbody>
      </table></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">Plattform-API-Status</h2>
      <div class="table-wrap"><table>
        <tbody>
          <tr><td><strong>🎵 SAL Music</strong></td><td>{m_badge}</td></tr>
          <tr><td><strong>🎬 SAL Videos</strong></td><td>{v_badge}</td></tr>
          <tr><td><strong>🌐 SAL Social</strong></td><td>{s_badge}</td></tr>
        </tbody>
      </table></div>
    </div>
    """
    return render_page(request, "home", f"Studio · {active_name}", "Zentrale Übersicht für deine Künstlerprofile, Website, Channels und Releases.", body, managed, active_artist, flash=flash, error=error)


# ==============================================================================
# 2. Künstler-Website mit komplettem Bearbeitungs-Menü (pro aktivem Künstler!)
# ==============================================================================
@app.get("/website", response_class=HTMLResponse)
def website_page(request: Request, sec: str = "domains", flash: str = "", error: str = ""):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    b = _base(request)
    music = fetch_music_data()
    videos = fetch_video_data()
    social = fetch_social_data()
    managed = build_unified_artists(user, music, videos, social)
    active_artist = resolve_active_artist(request, managed)
    if not active_artist:
        return render_page(request, "website", "Künstler-Website", "Kein Künstler ausgewählt.", '<div class="card">Dir ist noch kein Künstler zugeordnet.</div>', managed, None)

    agency_aid = resolve_agency_artist_id(active_artist)
    agency_route_map = {
        "domains": (f"/agency/artists/{agency_aid}/website", "Website & Kontakt"),
        "mail": (f"/agency/artists/{agency_aid}/website/mail", "Mail-Server"),
        "modules": (f"/agency/artists/{agency_aid}/website/module", "Module"),
        "menu": (f"/agency/artists/{agency_aid}/website/menue", "Menü verwalten"),
        "startseite": (f"/agency/artists/{agency_aid}/website/seiten/startseite", "Startseite"),
        "geschichte": (f"/agency/artists/{agency_aid}/website/seiten/geschichte", "Meine Geschichte"),
        "musik": (f"/agency/artists/{agency_aid}/website/seiten/musik", "Musik (Website)"),
        "videos": (f"/agency/artists/{agency_aid}/website/seiten/videos", "Videos (Website)"),
        "fotos": (f"/agency/artists/{agency_aid}/website/fotos", "Fotos / Galerie"),
        "website_news": (f"/agency/website-news?artist_id={agency_aid}", "Website-News"),
        "banner": (f"/agency/artists/{agency_aid}/website/header-banner", "Header-Banner"),
        "banner_live": (f"/agency/artists/{agency_aid}/website/header-banner", "Header-Banner"),
        "live": (f"/agency/artists/{agency_aid}/website/live-embed", "Live-Stream"),
        "news": (f"/agency/artists/{agency_aid}/website/blog", "News & Blog Pro"),
        "kummerkasten": (f"/agency/artists/{agency_aid}/website/kummerkasten", "Kummerkasten"),
        "community": (f"/agency/artists/{agency_aid}/website/kummerkasten", "Kummerkasten"),
        "forum": (f"/agency/artists/{agency_aid}/website/forum", "Forum"),
        "shop": (f"/agency/artists/{agency_aid}/shop", "Shop-Einstellungen"),
        "shop_items": (f"/agency/artists/{agency_aid}/shop?section=products", "Shop-Artikel"),
        "shop_categories": (f"/agency/artists/{agency_aid}/shop?section=categories", "Shop-Kategorien"),
        "shop_orders": (f"/agency/artists/{agency_aid}/shop?section=orders", "Shop-Bestellungen"),
        "releases": (f"/agency/artists/{agency_aid}/releases", "Musik einreichen & Releases"),
        "video_manage": (f"/agency/artists/{agency_aid}/videos", "Videos verwalten"),
        "link_lists": (f"/agency/artists/{agency_aid}/link-lists", "Linklisten"),
    }
    if agency_aid and sec in agency_route_map:
        target_path, sec_title = agency_route_map[sec]
        # Direkte Ausführung im eigenen SAL-Artist-Container (wenn DATABASE_URL & lokale Module aktiv),
        # für Releases/Video-Platform-Content nahtloser Proxy-Fallback.
        use_local = bool(STANDALONE_DB_ACTIVE and sec not in {"releases", "video_manage"})
        iframe_src = f"{b}{target_path}" if use_local else f"{b}/agency-proxy{target_path}"
        body = f"""
        <div class="card" style="padding:0;overflow:hidden;border-radius:16px;">
          <iframe id="salAgencyLiveFrame" src="{html.escape(iframe_src)}" style="width:100%;min-height:760px;border:0;display:block;background:#f8fafc;"></iframe>
        </div>
        <script>
          window.addEventListener('message', function(ev) {{
            if (!ev || !ev.data) return;
            if (ev.data.type === 'sal-artist-height' && Number(ev.data.h) > 300) {{
              const fr = document.getElementById('salAgencyLiveFrame');
              if (fr) fr.style.height = (Number(ev.data.h) + 40) + 'px';
            }} else if (ev.data.type === 'sal-artist-scroll-top') {{
              window.scrollTo({{ top: 0, behavior: 'smooth' }});
            }}
          }});
        </script>
        """
        return render_page(
            request,
            "website",
            f"{sec_title} · {active_artist['name']}",
            "Direkt verbunden mit der zentralen Datenbank (alle bestehenden Inhalte, Medien, Shop- & Plattform-Verknüpfungen).",
            body,
            managed,
            active_artist,
            flash=flash,
            error=error,
        )

    state = load_website_state()
    w = get_artist_website_cfg(state, active_artist["key"], active_artist["name"])

    sec_tabs = [
        ("domains", "🌐 Website & Domains"),
        ("mail", "📧 Mail-Server"),
        ("modules", "🧩 Module"),
        ("menu", "🧭 Menü"),
        ("startseite", "🏠 Startseite"),
        ("geschichte", "📖 Geschichte"),
        ("musik", "🎵 Musik"),
        ("videos", "🎬 Videos"),
        ("fotos", "🖼️ Fotos / Galerie"),
        ("banner_live", "🎨 Banner & Live"),
        ("news", "📰 News Pro"),
        ("community", "💌 Kummerkasten & Forum"),
        ("kontakt", "🔗 Social & Kontakt"),
        ("impressum", "⚖️ Impressum"),
        ("shop", "⚙️ Shop"),
        ("shop_items", "🛍️ Artikel"),
        ("shop_categories", "🏷️ Kategorien"),
        ("shop_orders", "📦 Bestellungen"),
    ]
    if sec not in {k for k, _ in sec_tabs}:
        sec = "domains"

    tabs_html = "".join(
        f'<a class="{"btn btn-primary btn-sm" if sec == k else "btn btn-sm"}" href="{b}/website?sec={k}">{lbl}</a>'
        for k, lbl in sec_tabs
    )

    extra_below_form = ""
    if sec == "domains":
        form_inner = f"""
        <div class="form-grid">
          <div><label>Primäre Domain</label><input type="text" name="primary_domain" value="{html.escape(w.get('primary_domain', ''))}" placeholder="mein-kuenstlername.de"></div>
          <div><label>Alias-Domains (kommagetrennt)</label><input type="text" name="alias_domains" value="{html.escape(w.get('alias_domains', ''))}" placeholder="www.mein-kuenstlername.de"></div>
          <div><label>URL-Slug (für Unterpfad)</label><input type="text" name="slug" value="{html.escape(w.get('slug', ''))}"></div>
        </div>
        <div class="form-grid">
          <div><label>Website-Titel</label><input type="text" name="site_title" value="{html.escape(w.get('site_title', ''))}" required></div>
          <div><label>Untertitel / Slogan</label><input type="text" name="tagline" value="{html.escape(w.get('tagline', ''))}"></div>
          <div><label>Design-Theme</label><select name="theme">
            <option value="midnight-studio" {"selected" if w.get("theme") == "midnight-studio" else ""}>Midnight Studio (Dunkel &amp; Modern)</option>
            <option value="minimal-light" {"selected" if w.get("theme") == "minimal-light" else ""}>Minimal Light (Hell &amp; Klar)</option>
            <option value="stage-neon" {"selected" if w.get("theme") == "stage-neon" else ""}>Stage Neon (Kontrastreich)</option>
            {theme_options(w.get("theme"))}
          </select></div>
        </div>
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="published" value="1" {"checked" if w.get("published", True) else ""}>Künstler-Website öffentlich aktivieren</label>
        """
    elif sec == "mail":
        mboxes = list(w.get("mail_mailboxes") or [])
        mb_rows = "".join(
            f'<tr><td><strong>{html.escape(str(m.get("address") or ""))}</strong></td>'
            f'<td>{html.escape(str(m.get("forward_to") or "Postfach lokal"))}</td>'
            f'<td><span class="badge badge-ok">{html.escape(str(m.get("role") or "Booking / Kontakt"))}</span></td>'
            f'<td><form method="post" action="{b}/website/mail/delete" style="display:inline;"><input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="box_id" value="{html.escape(str(m.get("id") or ""))}"><button class="btn btn-sm" type="submit">🗑</button></form></td></tr>'
            for m in mboxes
        )
        form_inner = f"""
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="mail_enabled" value="1" {"checked" if w.get("mail_enabled") else ""}><strong>📧 Eigenen Künstler-Mail-Server / Domain-Postfächer aktivieren</strong></label>
        <div class="form-grid">
          <div><label>Mail-Domain</label><input type="text" name="mail_domain" value="{html.escape(w.get('mail_domain') or w.get('primary_domain') or '')}" placeholder="mein-kuenstlername.de"></div>
          <div><label>Standard-Antwort / Booking-E-Mail</label><input type="email" name="booking_email" value="{html.escape(w.get('booking_email', ''))}" placeholder="booking@mein-kuenstlername.de"></div>
        </div>
        <div><label>E-Mail-Signatur</label><textarea name="mail_signature" placeholder="Viele Grüße, {html.escape(active_artist['name'])}">{html.escape(w.get('mail_signature', ''))}</textarea></div>
        """
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">➕ Neues Postfach / Weiterleitung anlegen</h3>
          <form method="post" action="{b}/website/mail/add" class="form-grid" style="align-items:end;">
            <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
            <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
            <div><label>E-Mail-Adresse</label><input type="email" name="address" required placeholder="booking@deine-domain.de"></div>
            <div><label>Weiterleiten an (optional)</label><input type="email" name="forward_to" placeholder="privat@example.de"></div>
            <div><label>Zweck / Beschreibung</label><input type="text" name="role" value="Booking &amp; Presse"></div>
            <div><button class="btn btn-primary" type="submit">➕ Postfach anlegen</button></div>
          </form>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">Aktive Postfächer ({len(mboxes)})</h3>
          <div class="table-wrap"><table><thead><tr><th>Adresse</th><th>Weiterleitung</th><th>Zweck</th><th>Aktion</th></tr></thead>
          <tbody>{mb_rows or '<tr><td colspan="4" style="color:#64748b;">Noch keine Postfächer angelegt.</td></tr>'}</tbody></table></div>
        </div>
        """
    elif sec == "modules":
        mod_defs = [
            ("news_pro_enabled", "📰 News & Blog Pro", "Beiträge mit Titelbildern, Kategorien und großem Rich-Text-Editor."),
            ("banner_enabled", "🎨 Header-Banner", "Individuelles Kopfbild mit Logo & Slogan über dem Website-Menü."),
            ("live_embed_enabled", "🔴 Live-Stage & LIVE-Ring", "Automatische Livestream-Einbindung aus SAL Videos."),
            ("gallery_enabled", "🖼️ Fotos / Galerie", "Foto-Alben und Pressebilder direkt auf der Künstler-Website."),
            ("pro_shop_enabled", "🛍️ Künstler-Shop (Pro Shop)", "Merchandise, Artikel, Kategorien & Bestellungen."),
            ("kummerkasten_enabled", "💌 Kummerkasten", "Anonyme Fan-Nachrichten und Feedback-Box."),
            ("forum_enabled", "💬 Fan-Forum", "Community-Diskussionsbereiche für Fans."),
            ("mail_enabled", "📧 Mail-Server", "Eigene Künstler-E-Mail-Postfächer & Weiterleitungen."),
        ]
        mod_cards = "".join(
            f'<label class="module-card" style="cursor:pointer;">'
            f'<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;"><strong>{title}</strong>'
            f'<input type="checkbox" name="{field}" value="1" {"checked" if w.get(field) else ""} style="width:18px;height:18px;"></div>'
            f'<span style="font-size:12.5px;color:#64748b;font-weight:400;">{desc}</span></label>'
            for field, title, desc in mod_defs
        )
        form_inner = f"""
        <p style="color:#475569;margin-top:0;">Aktiviere oder deaktiviere alle Module für <strong>{html.escape(active_artist['name'])}</strong> zentral an einem Ort:</p>
        <div class="module-grid">{mod_cards}</div>
        """
    elif sec == "fotos":
        photos = list(w.get("gallery_photos") or [])
        photo_cards = "".join(
            f'<article class="news-card"><div class="news-thumb">{f"<img src={chr(34)}{html.escape(str(ph.get(chr(117)+chr(114)+chr(108))))}{chr(34)} loading={chr(34)}lazy{chr(34)}>" if ph.get("url") else "🖼️"}</div>'
            f'<div class="news-card-body"><div><span class="badge badge-info">{html.escape(str(ph.get("album") or "Galerie"))}</span></div>'
            f'<strong>{html.escape(str(ph.get("title") or "Foto"))}</strong>'
            f'<div style="margin-top:auto;padding-top:6px;"><form method="post" action="{b}/website/fotos/delete" style="display:inline;"><input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="photo_id" value="{html.escape(str(ph.get("id") or ""))}"><button class="btn btn-sm" type="submit">🗑 Entfernen</button></form></div></div></article>'
            for ph in photos
        )
        form_inner = f"""
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="gallery_enabled" value="1" {"checked" if w.get("gallery_enabled", True) else ""}><strong>🖼️ Fotos / Galerie auf der Künstler-Website anzeigen</strong></label>
        """
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">➕ Foto zur Galerie hinzufügen</h3>
          <form method="post" action="{b}/website/fotos/add" class="form-grid" style="align-items:end;">
            <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
            <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
            <div><label>Foto-Titel</label><input type="text" name="title" required placeholder="z. B. Live-Auftritt 2026"></div>
            <div><label>Album / Kategorie</label><input type="text" name="album" value="Presse &amp; Live"></div>
            <div><label>Bild-URL (z. B. aus SAL Photos / Cloud)</label><input type="url" name="url" required placeholder="https://..."></div>
            <div><button class="btn btn-primary" type="submit">🖼️ Foto hinzufügen</button></div>
          </form>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">Galerie-Fotos ({len(photos)})</h3>
          <div class="news-grid">{photo_cards or '<p style="color:#64748b;">Noch keine Fotos in der Galerie.</p>'}</div>
        </div>
        """
    elif sec == "shop_items":
        items = list(w.get("pro_shop_items") or [])
        cats = list(w.get("shop_categories") or [])
        cat_opts = "".join(f'<option value="{html.escape(str(c.get("name") or ""))}">{html.escape(str(c.get("name") or ""))}</option>' for c in cats)
        item_cards = "".join(
            f'<article class="news-card"><div class="news-thumb">{f"<img src={chr(34)}{html.escape(str(it.get(chr(105)+chr(109)+chr(97)+chr(103)+chr(101)+chr(95)+chr(117)+chr(114)+chr(108))))}{chr(34)} loading={chr(34)}lazy{chr(34)}>" if it.get("image_url") else "🛍️"}</div>'
            f'<div class="news-card-body"><div><span class="badge badge-info">{html.escape(str(it.get("category") or "Merch"))}</span> <strong>{html.escape(str(it.get("price") or "-"))}</strong></div>'
            f'<strong>{html.escape(str(it.get("title") or ""))}</strong>'
            f'<div style="display:flex;gap:8px;margin-top:auto;padding-top:6px;">'
            f'{f"<a class={chr(34)}btn btn-sm{chr(34)} href={chr(34)}{html.escape(str(it.get(chr(117)+chr(114)+chr(108))))}{chr(34)} target={chr(34)}_blank{chr(34)}>Link ↗</a>" if it.get("url") else ""}'
            f'<form method="post" action="{b}/website/shop/delete" style="display:inline;"><input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="item_id" value="{html.escape(str(it.get("id") or ""))}"><input type="hidden" name="ret" value="shop_items"><button class="btn btn-sm" type="submit">🗑</button></form></div></div></article>'
            for it in items
        )
        form_inner = f"""
        <p style="color:#475569;margin-top:0;">Verwalte alle Shop-Artikel von <strong>{html.escape(active_artist['name'])}</strong>. Neue Produkte erscheinen direkt im Künstler-Shop.</p>
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="pro_shop_enabled" value="1" {"checked" if w.get("pro_shop_enabled") else ""}><strong>Künstler-Shop aktivieren</strong></label>
        """
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">➕ Neuen Shop-Artikel anlegen</h3>
          <form method="post" action="{b}/website/shop/add" class="form-grid" style="align-items:end;">
            <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
            <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
            <input type="hidden" name="ret" value="shop_items">
            <div><label>Artikelname</label><input type="text" name="title" required placeholder="z. B. Signature Hoodie"></div>
            <div><label>Kategorie</label><select name="category">{cat_opts or '<option value="Merch">Merch</option>'}</select></div>
            <div><label>Preis</label><input type="text" name="price" placeholder="39,90 €"></div>
            <div><label>Produkt-URL</label><input type="url" name="url" placeholder="https://..."></div>
            <div><label>Produktbild URL</label><input type="url" name="image_url" placeholder="https://..."></div>
            <div><button class="btn btn-primary" type="submit">🛍️ Artikel anlegen</button></div>
          </form>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">Shop-Artikel ({len(items)})</h3>
          <div class="news-grid">{item_cards or '<p style="color:#64748b;">Noch keine Artikel angelegt.</p>'}</div>
        </div>
        """
    elif sec == "shop_categories":
        cats = list(w.get("shop_categories") or [])
        cat_rows = "".join(
            f'<tr><td><strong>{html.escape(str(c.get("name") or ""))}</strong></td><td><code>{html.escape(str(c.get("slug") or ""))}</code></td>'
            f'<td><form method="post" action="{b}/website/shop/category/delete" style="display:inline;"><input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="cat_id" value="{html.escape(str(c.get("id") or ""))}"><button class="btn btn-sm" type="submit">🗑</button></form></td></tr>'
            for c in cats
        )
        form_inner = f'<p style="color:#475569;margin:0;">Ordne deine Merch-Artikel in übersichtliche Kategorien für den Künstler-Shop ein.</p>'
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">➕ Neue Shop-Kategorie</h3>
          <form method="post" action="{b}/website/shop/category/add" class="form-grid" style="align-items:end;">
            <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
            <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
            <div><label>Kategorie-Name</label><input type="text" name="name" required placeholder="z. B. T-Shirts, Accessoires"></div>
            <div><button class="btn btn-primary" type="submit">➕ Kategorie erstellen</button></div>
          </form>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">Shop-Kategorien ({len(cats)})</h3>
          <div class="table-wrap"><table><thead><tr><th>Name</th><th>Slug</th><th>Aktion</th></tr></thead>
          <tbody>{cat_rows or '<tr><td colspan="3" style="color:#64748b;">Noch keine Kategorien angelegt.</td></tr>'}</tbody></table></div>
        </div>
        """
    elif sec == "shop_orders":
        orders = list(w.get("shop_orders") or [])
        ord_rows = "".join(
            f'<tr><td><code>#{html.escape(str(o.get("id") or ""))}</code></td>'
            f'<td><strong>{html.escape(str(o.get("customer") or "-"))}</strong></td>'
            f'<td>{html.escape(str(o.get("items") or "-"))}</td>'
            f'<td><strong>{html.escape(str(o.get("total") or "-"))}</strong></td>'
            f'<td><span class="badge badge-info">{html.escape(str(o.get("status") or "Neu"))}</span></td>'
            f'<td><form method="post" action="{b}/website/shop/order/status" style="display:flex;gap:6px;align-items:center;">'
            f'<input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="order_id" value="{html.escape(str(o.get("id") or ""))}">'
            f'<select name="status" style="width:auto;padding:4px 8px;font-size:12px;"><option value="Neu" {"selected" if o.get("status")=="Neu" else ""}>Neu</option><option value="Bezahlt" {"selected" if o.get("status")=="Bezahlt" else ""}>Bezahlt</option><option value="Versendet" {"selected" if o.get("status")=="Versendet" else ""}>Versendet</option><option value="Storniert" {"selected" if o.get("status")=="Storniert" else ""}>Storniert</option></select>'
            f'<button class="btn btn-sm" type="submit">✓</button></form></td></tr>'
            for o in orders
        )
        form_inner = f'<p style="color:#475569;margin:0;">Übersicht aller eingegangenen Bestellungen im Künstler-Shop von <strong>{html.escape(active_artist["name"])}</strong>.</p>'
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">📦 Bestellungen ({len(orders)})</h3>
          <div class="table-wrap"><table><thead><tr><th>Bestell-Nr.</th><th>Kunde</th><th>Artikel</th><th>Betrag</th><th>Status</th><th>Ändern</th></tr></thead>
          <tbody>{ord_rows or '<tr><td colspan="6" style="color:#64748b;">Noch keine Bestellungen eingegangen.</td></tr>'}</tbody></table></div>
        </div>
        """
    elif sec == "banner_live":
        logo_rad = "999px" if w.get("banner_logo_shape", "round") == "round" else ("14px" if w.get("banner_logo_shape") == "rounded" else "4px")
        cover_tag = f'<img class="hb-preview-cover" src="{html.escape(w.get("banner_image_url", ""))}" style="object-position:center {html.escape(str(w.get("banner_focal", "center")))};">' if w.get("banner_image_url") else '<div class="hb-preview-cover"></div>'
        logo_tag = f'<img src="{html.escape(w.get("banner_logo_url", ""))}">' if w.get("banner_logo_url") else "🎤"
        form_inner = f"""
        <div class="hb-preview">
          {cover_tag}
          <div class="hb-preview-overlay">
            <div class="hb-preview-logo" style="border-radius:{logo_rad};">{logo_tag}</div>
            <div><strong style="font-size:22px;display:block;">{html.escape(active_artist['name'])}</strong><span style="font-size:13px;opacity:.9;">{html.escape(w.get('banner_subtitle') or w.get('tagline') or '')}</span></div>
          </div>
        </div>
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="banner_enabled" value="1" {"checked" if w.get("banner_enabled") else ""}><strong>Header-Banner über dem Menü auf der Künstler-Website anzeigen</strong></label>
        <div class="form-grid">
          <div><label>Header-Banner Bild-URL</label><input type="url" name="banner_image_url" value="{html.escape(w.get('banner_image_url', ''))}" placeholder="https://..."></div>
          <div><label>Eigenes Logo für das Banner (optional)</label><input type="url" name="banner_logo_url" value="{html.escape(w.get('banner_logo_url', ''))}" placeholder="https://..."></div>
        </div>
        <div><label>Untertitel / Slogan neben dem Logo</label><input type="text" name="banner_subtitle" value="{html.escape(w.get('banner_subtitle', ''))}"></div>
        <div class="form-grid">
          <div><label>Banner-Höhe (px)</label><input type="text" name="banner_height" value="{html.escape(str(w.get('banner_height', 280)))}"></div>
          <div><label>Bild-Fokus</label><select name="banner_focal">
            <option value="top" {"selected" if w.get("banner_focal") == "top" else ""}>Oben</option>
            <option value="center" {"selected" if w.get("banner_focal", "center") == "center" else ""}>Mitte</option>
            <option value="bottom" {"selected" if w.get("banner_focal") == "bottom" else ""}>Unten</option>
          </select></div>
          <div><label>Logo-Form</label><select name="banner_logo_shape">
            <option value="round" {"selected" if w.get("banner_logo_shape", "round") == "round" else ""}>Rund (wie Facebook)</option>
            <option value="rounded" {"selected" if w.get("banner_logo_shape") == "rounded" else ""}>Abgerundet</option>
            <option value="square" {"selected" if w.get("banner_logo_shape") == "square" else ""}>Eckig</option>
          </select></div>
        </div>
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="banner_subpages" value="1" {"checked" if w.get("banner_subpages", True) else ""}>Banner auch auf Unterseiten (News, Forum, Musik usw.) anzeigen</label>
        <hr style="border:0;border-top:1px solid #e2e8f0;">
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="live_embed_enabled" value="1" {"checked" if w.get("live_embed_enabled", True) else ""}><strong>SAL Videos Live-Stage &amp; LIVE-Ring automatisch anzeigen</strong></label>
        <div><label>SAL Videos Channel-@Handle</label><input type="text" name="live_channel_handle" value="{html.escape(w.get('live_channel_handle', ''))}" placeholder="@meinchannel"></div>
        """
    elif sec == "musik":
        active_mid = int(active_artist["music_artist"]["id"]) if active_artist.get("music_artist") else 0
        art_albums = [al for al in music["albums"] if not active_mid or int(al.get("artist_id") or 0) == active_mid]
        sel_ids = {str(x) for x in (w.get("music_selected_album_ids") or [])}
        feat_opts = '<option value="">— Kein spezielles Album hervorheben —</option>' + "".join(
            f'<option value="{al.get("id")}" {"selected" if str(w.get("music_featured_album_id") or "") == str(al.get("id")) else ""}>{html.escape(str(al.get("title") or ""))}</option>'
            for al in art_albums
        )
        grid_items = "".join(
            f'<label class="sel-music-item"><input type="checkbox" name="music_selected_album_ids" value="{al.get("id")}" {"checked" if (w.get("music_show_all", True) or str(al.get("id")) in sel_ids) else ""} style="width:auto;">'
            f'<img src="{b}/cover/album/{al.get("id")}" alt="" onerror="this.style.opacity=0.2">'
            f'<div style="min-width:0;"><strong style="display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{html.escape(str(al.get("title") or ""))}</strong>'
            f'<small style="color:#64748b;">{html.escape(str(al.get("release_type") or "ALBUM").upper())} · {int(al.get("track_count") or 0)} Tracks</small></div></label>'
            for al in art_albums
        )
        form_inner = f"""
        <p style="color:#475569;margin-top:0;">Wähle im Cover-Grid aus, welche Alben, EPs &amp; Singles auf der Musik-Seite der Künstler-Website erscheinen sollen:</p>
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="music_show_all" value="1" {"checked" if w.get("music_show_all", True) else ""}><strong>Alle freigegebenen Veröffentlichungen automatisch anzeigen</strong></label>
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="music_show_technical" value="1" {"checked" if w.get("music_show_technical") else ""}>Technik-Versionen auf der Website anzeigen (Premium/VIP)</label>
        <div><label>Ausgewähltes / Hervorgehobenes Album (wird zuerst gezeigt)</label><select name="music_featured_album_id">{feat_opts}</select></div>
        <div class="sel-music-grid">{grid_items or '<div style="color:#64748b;">Keine Alben für diesen Künstler gefunden.</div>'}</div>
        """
    elif sec == "videos":
        cats = list(w.get("video_categories") or [])
        active_cid = int(active_artist["video_channel"]["id"]) if active_artist.get("video_channel") else 0
        art_vids = [v for v in videos["videos"] if not active_cid or int(v.get("channel_id") or 0) == active_cid]
        cat_cards = "".join(
            f'<div class="news-card"><div class="news-thumb">{f"<img src={chr(34)}{html.escape(str(c.get(chr(99)+chr(111)+chr(118)+chr(101)+chr(114)+chr(95)+chr(117)+chr(114)+chr(108))) )}{chr(34)}>" if c.get("cover_url") else "📁"}</div>'
            f'<div class="news-card-body"><strong>{html.escape(str(c.get("name") or ""))}</strong>'
            f'<small style="color:#64748b;">{len(c.get("video_ids") or [])} Video(s) zugeordnet</small>'
            f'<div style="display:flex;gap:8px;margin-top:auto;"><button type="button" class="btn btn-primary btn-sm" style="flex:1;justify-content:center;" onclick="openVideoCatModal({html.escape(json.dumps(c))})">📂 Öffnen &amp; Videos wählen</button>'
            f'<form method="post" action="{b}/website/video-cat/delete" style="display:inline;"><input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="cat_id" value="{html.escape(str(c.get("id")))}"><button class="btn btn-sm" type="submit">🗑</button></form></div></div></div>'
            for c in cats
        )
        vid_chk_json = html.escape(json.dumps([{"id": str(v.get("id")), "title": str(v.get("title") or "")} for v in art_vids]))
        form_inner = f"""
        <p style="color:#475569;margin-top:0;">Klicke auf eine Kategorie, um sie im großen AJAX-Popup zu öffnen und Videos aus SAL Videos zuzuordnen.</p>
        <div class="news-grid">{cat_cards}</div>
        """
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">➕ Neue Video-Kategorie anlegen</h3>
          <form method="post" action="{b}/website/video-cat/add" class="form-grid" style="align-items:end;">
            <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
            <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
            <div><label>Kategorie-Name</label><input type="text" name="name" required placeholder="z. B. Musik Videos, Presse &amp; Features..."></div>
            <div><label>Vorschaubild URL (optional)</label><input type="url" name="cover_url" placeholder="https://..."></div>
            <div><button class="btn btn-primary" type="submit">➕ Kategorie erstellen</button></div>
          </form>
        </div>
        <div id="vidCatModal" class="sal-modal-backdrop" onclick="if(event.target===this)this.classList.remove('open')">
          <div class="sal-modal">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
              <h2 id="vidCatTitle" style="margin:0;">Video-Kategorie bearbeiten</h2>
              <button type="button" class="btn btn-sm" onclick="document.getElementById('vidCatModal').classList.remove('open')">✕ Schließen</button>
            </div>
            <form method="post" action="{b}/website/video-cat/assign" style="display:flex;flex-direction:column;gap:12px;">
              <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
              <input type="hidden" id="vidCatId" name="cat_id" value="">
              <div id="vidCatChecks" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:8px;max-height:55vh;overflow:auto;"></div>
              <div><button class="btn btn-primary" type="submit">💾 Video-Zuordnung speichern</button></div>
            </form>
          </div>
        </div>
        <script>
          const ALL_ARTIST_VIDS = JSON.parse("{vid_chk_json}");
          function openVideoCatModal(cat) {{
            document.getElementById('vidCatTitle').textContent = '📂 ' + (cat.name || 'Kategorie');
            document.getElementById('vidCatId').value = cat.id || '';
            const sel = new Set((cat.video_ids || []).map(String));
            const box = document.getElementById('vidCatChecks');
            box.innerHTML = ALL_ARTIST_VIDS.length ? ALL_ARTIST_VIDS.map(v =>
              '<label style="display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid #e2e8f0;border-radius:9px;">' +
              '<input type="checkbox" name="video_ids" value="' + v.id + '" ' + (sel.has(v.id) ? 'checked' : '') + ' style="width:auto;"><span>' + v.title.replace(/</g,'&lt;') + '</span></label>'
            ).join('') : '<p style="color:#64748b;">Noch keine Videos auf SAL Videos für diesen Künstler gefunden.</p>';
            document.getElementById('vidCatModal').classList.add('open');
          }}
        </script>
        """
    elif sec == "startseite":
        form_inner = f"""
        <div><label>Hero-Überschrift (Startseite)</label><input type="text" name="hero_headline" value="{html.escape(w.get('hero_headline', ''))}"></div>
        <div><label>Startseiten-Begrüßung / Intro-Text</label><textarea name="hero_intro">{html.escape(w.get('hero_intro', ''))}</textarea></div>
        """
    elif sec == "geschichte":
        form_inner = f"""
        <div><label>Meine Geschichte / Ausführliche Künstler-Biografie</label><textarea name="story" style="min-height:220px;">{html.escape(w.get('story', ''))}</textarea></div>
        """
    elif sec == "news":
        form_inner = f"""
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
          <label style="display:flex;align-items:center;gap:8px;margin:0;"><input type="checkbox" name="news_pro_enabled" value="1" {"checked" if w.get("news_pro_enabled", True) else ""}><strong>📰 News &amp; Blog Pro Modul aktivieren</strong></label>
          <button type="button" class="btn btn-primary" onclick="openNewsModal(null)">➕ Neuen Beitrag im Editor erstellen</button>
        </div>
        """
        db_posts = fetch_agency_news_posts(active_artist["name"])
        posts = db_posts if db_posts else (w.get("news_posts") or [])
        post_cards = []
        for p in posts:
            p_img = str(p.get("image_url") or "").strip()
            if p_img.startswith("/"):
                p_img = PUBLIC_BASE_URL + p_img
            thumb = f'<img src="{html.escape(p_img)}" alt="" loading="lazy" onerror="this.style.display=\'none\'">' if p_img else "📰"
            p_json = html.escape(json.dumps({
                "id": str(p.get("id") or ""),
                "title": str(p.get("title") or ""),
                "category": str(p.get("category") or "Allgemein"),
                "image_url": str(p.get("image_url") or ""),
                "content": str(p.get("content") or ""),
            }))
            post_cards.append(f"""
            <article class="news-card">
              <div class="news-thumb">{thumb}</div>
              <div class="news-card-body">
                <div><span class="badge badge-info">{html.escape(str(p.get('category') or 'News'))}</span> <small style="color:#64748b;">{html.escape(str(p.get('created_at') or '')[:10])}</small></div>
                <strong style="font-size:15px;">{html.escape(str(p.get('title') or ''))}</strong>
                <div style="display:flex;gap:8px;margin-top:auto;padding-top:8px;">
                  <button type="button" class="btn btn-primary btn-sm" style="flex:1;justify-content:center;" onclick="openNewsModal({p_json})">✏️ Bearbeiten</button>
                  <form method="post" action="{b}/website/news/delete" style="display:inline;" onsubmit="return confirm('Beitrag wirklich löschen?');"><input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}"><input type="hidden" name="post_id" value="{html.escape(str(p.get('id') or ''))}"><button class="btn btn-sm" type="submit">🗑</button></form>
                </div>
              </div>
            </article>""")
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">Beiträge mit Titelbild ({len(posts)})</h3>
          <div class="news-grid">{''.join(post_cards) or '<p style="color:#64748b;">Noch keine News-Beiträge vorhanden.</p>'}</div>
        </div>
        <div id="newsEditorModal" class="sal-modal-backdrop" onclick="if(event.target===this)this.classList.remove('open')">
          <div class="sal-modal">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;">
              <h2 id="newsModalHeading" style="margin:0;">📰 Beitrag bearbeiten</h2>
              <button type="button" class="btn btn-sm" onclick="document.getElementById('newsEditorModal').classList.remove('open')">✕ Schließen</button>
            </div>
            <form id="newsAjaxForm" onsubmit="return saveNewsAjax(event)" style="display:flex;flex-direction:column;gap:12px;">
              <input type="hidden" id="nfPostId" name="post_id" value="">
              <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
              <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
              <div class="form-grid">
                <div><label>Beitrags-Titel</label><input type="text" id="nfTitle" name="title" required></div>
                <div><label>Kategorie</label><input type="text" id="nfCategory" name="category" value="Allgemein"></div>
                <div><label>Beitragsbild URL</label><input type="text" id="nfImage" name="image_url" placeholder="https://... oder /uploads/..."></div>
              </div>
              <div>
                <label>Inhalt (Rich-Text-Formatierung)</label>
                <div class="rte-toolbar">
                  <button type="button" onclick="rteCmd('bold')"><b>Fett</b></button>
                  <button type="button" onclick="rteCmd('italic')"><i>Kursiv</i></button>
                  <button type="button" onclick="rteCmd('underline')"><u>Unterstrichen</u></button>
                  <button type="button" onclick="rteCmd('formatBlock','H2')">H2</button>
                  <button type="button" onclick="rteCmd('formatBlock','H3')">H3</button>
                  <button type="button" onclick="rteCmd('insertUnorderedList')">• Liste</button>
                  <button type="button" onclick="rteCmd('insertOrderedList')">1. Liste</button>
                  <button type="button" onclick="rteCmd('formatBlock','BLOCKQUOTE')">❝ Zitat</button>
                  <button type="button" onclick="rteLink()">🔗 Link</button>
                  <button type="button" onclick="rteImg()">🖼️ Bild</button>
                  <button type="button" onclick="rteCmd('justifyLeft')">Links</button>
                  <button type="button" onclick="rteCmd('justifyCenter')">Mitte</button>
                  <button type="button" onclick="rteCmd('removeFormat')">✕ Format</button>
                </div>
                <div id="nfEditor" class="rte-editor" contenteditable="true"></div>
              </div>
              <div style="display:flex;justify-content:flex-end;gap:10px;">
                <button type="button" class="btn" onclick="document.getElementById('newsEditorModal').classList.remove('open')">Abbrechen</button>
                <button type="submit" class="btn btn-primary" id="nfSaveBtn">💾 Speichern (AJAX)</button>
              </div>
            </form>
          </div>
        </div>
        <script>
          function rteCmd(cmd, val) {{ document.getElementById('nfEditor').focus(); document.execCommand(cmd, false, val || null); }}
          function rteLink() {{ const u = prompt('Link-URL eingeben (https://...):'); if (u) rteCmd('createLink', u); }}
          function rteImg() {{ const u = prompt('Bild-URL eingeben (https://...):'); if (u) rteCmd('insertImage', u); }}
          function openNewsModal(post) {{
            document.getElementById('newsModalHeading').textContent = post ? '✏️ Beitrag bearbeiten' : '➕ Neuen Beitrag erstellen';
            document.getElementById('nfPostId').value = post ? (post.id || '') : '';
            document.getElementById('nfTitle').value = post ? (post.title || '') : '';
            document.getElementById('nfCategory').value = post ? (post.category || 'Allgemein') : 'Allgemein';
            document.getElementById('nfImage').value = post ? (post.image_url || '') : '';
            document.getElementById('nfEditor').innerHTML = post ? (post.content || '') : '<p></p>';
            document.getElementById('newsEditorModal').classList.add('open');
          }}
          async function saveNewsAjax(ev) {{
            ev.preventDefault();
            const btn = document.getElementById('nfSaveBtn');
            btn.disabled = true; btn.textContent = 'Speichert...';
            const fd = new FormData(document.getElementById('newsAjaxForm'));
            fd.set('content', document.getElementById('nfEditor').innerHTML);
            const r = await fetch('{b}/website/news/ajax-save', {{ method: 'POST', body: fd }});
            if (r.ok) {{ window.location.href = '{b}/website?sec=news&flash=Beitrag+gespeichert'; }}
            else {{ alert('Speichern fehlgeschlagen'); btn.disabled = false; btn.textContent = '💾 Speichern (AJAX)'; }}
            return false;
          }}
        </script>
        """
    elif sec == "shop":
        form_inner = f"""
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="pro_shop_enabled" value="1" {"checked" if w.get("pro_shop_enabled") else ""}><strong>🛍️ Pro Shop / Merch-Modul auf der Künstler-Website aktivieren</strong></label>
        <div class="form-grid">
          <div><label>Shop-Anbieter / Modus</label><select name="pro_shop_provider">
            <option value="shirtee" {"selected" if w.get("pro_shop_provider") == "shirtee" else ""}>Shirtee Merch-Anbindung</option>
            <option value="custom" {"selected" if w.get("pro_shop_provider") == "custom" else ""}>Eigener Merch-Katalog</option>
            <option value="external" {"selected" if w.get("pro_shop_provider") == "external" else ""}>Externer Shop-Link</option>
          </select></div>
          <div><label>Shop-URL (z. B. Shirtee Store URL)</label><input type="url" name="pro_shop_url" value="{html.escape(w.get('pro_shop_url', ''))}" placeholder="https://www.shirtee.com/..."></div>
        </div>
        <div><label>Shop-Einleitungstext</label><textarea name="pro_shop_intro">{html.escape(w.get('pro_shop_intro', ''))}</textarea></div>
        """
        items = w.get("pro_shop_items") or []
        item_rows = "".join(
            f'<tr><td><strong>{html.escape(str(it.get("title") or ""))}</strong></td><td>{html.escape(str(it.get("price") or "-"))}</td>'
            f'<td><a href="{html.escape(str(it.get("url") or "#"))}" target="_blank" rel="noopener">Link ↗</a></td>'
            f'<td><form method="post" action="{b}/website/shop/delete" style="display:inline;"><input type="hidden" name="artist_key" value="{html.escape(active_artist["key"])}"><input type="hidden" name="item_id" value="{html.escape(str(it.get("id") or ""))}"><button class="btn btn-sm" type="submit">🗑</button></form></td></tr>'
            for it in items
        )
        extra_below_form = f"""
        <div class="card">
          <h3 style="margin-top:0;">➕ Merch-Artikel / Produkt hinzufügen</h3>
          <form method="post" action="{b}/website/shop/add" class="form-grid" style="align-items:end;">
            <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
            <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
            <div><label>Produktname</label><input type="text" name="title" required placeholder="z. B. Tour Hoodie"></div>
            <div><label>Preis</label><input type="text" name="price" placeholder="39,90 €"></div>
            <div><label>Produkt-URL</label><input type="url" name="url" placeholder="https://..."></div>
            <div><label>Bild-URL</label><input type="url" name="image_url" placeholder="https://..."></div>
            <div><button class="btn btn-primary" type="submit">🛍️ Hinzufügen</button></div>
          </form>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">Shop-Artikel ({len(items)})</h3>
          <div class="table-wrap"><table><thead><tr><th>Produkt</th><th>Preis</th><th>Link</th><th>Aktion</th></tr></thead>
          <tbody>{item_rows or '<tr><td colspan="4" style="color:#64748b;">Noch keine Artikel angelegt.</td></tr>'}</tbody></table></div>
        </div>
        """
    elif sec == "community":
        form_inner = f"""
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="kummerkasten_enabled" value="1" {"checked" if w.get("kummerkasten_enabled") else ""}><strong>💌 Kummerkasten aktivieren (anonyme Fan-Nachrichten)</strong></label>
        <div><label>Kummerkasten-Einleitung</label><textarea name="kummerkasten_intro">{html.escape(w.get('kummerkasten_intro', ''))}</textarea></div>
        <hr style="border:0;border-top:1px solid #e2e8f0;">
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="forum_enabled" value="1" {"checked" if w.get("forum_enabled") else ""}><strong>💬 Fan-Forum auf der Künstler-Website aktivieren</strong></label>
        <div><label>Forum-Kategorien (kommagetrennt)</label><input type="text" name="forum_categories" value="{html.escape(w.get('forum_categories', ''))}"></div>
        """
    elif sec == "menu":
        enabled_pages = set(w.get("menu_pages") or [])
        checks = "".join(
            f'<label style="display:flex;align-items:center;gap:8px;padding:9px 12px;border:1px solid #e2e8f0;border-radius:10px;font-weight:500;">'
            f'<input type="checkbox" name="menu_pages" value="{k}" {"checked" if k in enabled_pages else ""}><span>{lbl}</span></label>'
            for k, lbl in WEBSITE_MENU_ITEMS
        )
        form_inner = f"""
        <p style="color:#475569;margin-top:0;">Wähle aus, welche Menüpunkte auf der Website von <strong>{html.escape(active_artist['name'])}</strong> sichtbar sind:</p>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;">{checks}</div>
        """
    elif sec == "kontakt":
        form_inner = f"""
        <div class="form-grid">
          <div><label>Booking- &amp; Kontakt-E-Mail</label><input type="email" name="booking_email" value="{html.escape(w.get('booking_email', ''))}"></div>
          <div><label>Instagram URL</label><input type="url" name="instagram_url" value="{html.escape(w.get('instagram_url', ''))}"></div>
          <div><label>YouTube / SAL Videos URL</label><input type="url" name="youtube_url" value="{html.escape(w.get('youtube_url', ''))}"></div>
          <div><label>TikTok URL</label><input type="url" name="tiktok_url" value="{html.escape(w.get('tiktok_url', ''))}"></div>
          <div><label>Spotify / SAL Music URL</label><input type="url" name="spotify_url" value="{html.escape(w.get('spotify_url', ''))}"></div>
          <div><label>SoundCloud URL</label><input type="url" name="soundcloud_url" value="{html.escape(w.get('soundcloud_url', ''))}"></div>
          <div><label>SAL Social Fanpage URL</label><input type="url" name="fanpage_url" value="{html.escape(w.get('fanpage_url', ''))}"></div>
        </div>
        """
    else:
        form_inner = f"""
        <div><label>Impressum-Text (oder Hinweis auf zentrales Impressum)</label><textarea name="imprint_text" style="min-height:160px;">{html.escape(w.get('imprint_text', ''))}</textarea></div>
        <div><label>Datenschutz-URL (optional)</label><input type="url" name="privacy_url" value="{html.escape(w.get('privacy_url', ''))}" placeholder="https://..."></div>
        """

    body = f"""
    <div class="card">
      <div class="tabs-bar">{tabs_html}</div>
    </div>
    <div class="card">
      <h2 style="margin-top:0;">Website &amp; Module von {html.escape(active_artist['name'])}</h2>
      <form method="post" action="{b}/website/save?sec={sec}" style="display:flex;flex-direction:column;gap:14px;">
        <input type="hidden" name="artist_key" value="{html.escape(active_artist['key'])}">
        <input type="hidden" name="artist_name" value="{html.escape(active_artist['name'])}">
        {form_inner}
        <div><button class="btn btn-primary" type="submit">💾 Einstellungen speichern</button></div>
      </form>
    </div>
    {extra_below_form}
    """
    return render_page(request, "website", f"Künstler-Website · {active_artist['name']}", "Bearbeite Domains, Design, News Pro, Pro Shop, Kummerkasten, Forum, Menü & Rechtliches direkt im Artist Portal.", body, managed, active_artist, flash=flash, error=error)


@app.post("/website/save")
async def website_save(request: Request, sec: str = "domains"):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    form = await request.form()
    artist_key = str(form.get("artist_key") or "default").strip()
    artist_name = str(form.get("artist_name") or "").strip()
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)

    if sec == "domains":
        w["primary_domain"] = str(form.get("primary_domain") or "").strip().lower()
        w["alias_domains"] = str(form.get("alias_domains") or "").strip().lower()
        w["slug"] = str(form.get("slug") or w["slug"]).strip().lower()
        w["site_title"] = str(form.get("site_title") or w["site_title"]).strip()
        w["tagline"] = str(form.get("tagline") or "").strip()
        w["theme"] = str(form.get("theme") or "midnight-studio").strip()
        w["published"] = form.get("published") == "1"
    elif sec == "banner_live":
        w["banner_enabled"] = form.get("banner_enabled") == "1"
        w["banner_image_url"] = str(form.get("banner_image_url") or "").strip()
        w["banner_logo_url"] = str(form.get("banner_logo_url") or "").strip()
        w["banner_subtitle"] = str(form.get("banner_subtitle") or "").strip()
        w["banner_focal"] = str(form.get("banner_focal") or "center").strip()
        w["banner_logo_shape"] = str(form.get("banner_logo_shape") or "round").strip()
        w["banner_subpages"] = form.get("banner_subpages") == "1"
        try:
            w["banner_height"] = max(120, min(600, int(form.get("banner_height") or 280)))
        except Exception:
            w["banner_height"] = 280
        w["live_embed_enabled"] = form.get("live_embed_enabled") == "1"
        w["live_channel_handle"] = str(form.get("live_channel_handle") or "").strip()
    elif sec == "musik":
        w["music_show_all"] = form.get("music_show_all") == "1"
        w["music_show_technical"] = form.get("music_show_technical") == "1"
        w["music_featured_album_id"] = str(form.get("music_featured_album_id") or "").strip()
        w["music_selected_album_ids"] = [str(x) for x in form.getlist("music_selected_album_ids")]
    elif sec == "startseite":
        w["hero_headline"] = str(form.get("hero_headline") or "").strip()
        w["hero_intro"] = str(form.get("hero_intro") or "").strip()
    elif sec == "geschichte":
        w["story"] = str(form.get("story") or "").strip()
    elif sec == "news":
        w["news_pro_enabled"] = form.get("news_pro_enabled") == "1"
    elif sec == "shop":
        w["pro_shop_enabled"] = form.get("pro_shop_enabled") == "1"
        w["pro_shop_provider"] = str(form.get("pro_shop_provider") or "shirtee").strip()
        w["pro_shop_url"] = str(form.get("pro_shop_url") or "").strip()
        w["pro_shop_intro"] = str(form.get("pro_shop_intro") or "").strip()
    elif sec == "shop_items":
        w["pro_shop_enabled"] = form.get("pro_shop_enabled") == "1"
    elif sec == "mail":
        w["mail_enabled"] = form.get("mail_enabled") == "1"
        w["mail_domain"] = str(form.get("mail_domain") or "").strip().lower()
        w["booking_email"] = str(form.get("booking_email") or "").strip()
        w["mail_signature"] = str(form.get("mail_signature") or "").strip()
    elif sec == "modules":
        for field in ("news_pro_enabled", "banner_enabled", "live_embed_enabled", "gallery_enabled", "pro_shop_enabled", "kummerkasten_enabled", "forum_enabled", "mail_enabled"):
            w[field] = form.get(field) == "1"
    elif sec == "fotos":
        w["gallery_enabled"] = form.get("gallery_enabled") == "1"
    elif sec == "community":
        w["kummerkasten_enabled"] = form.get("kummerkasten_enabled") == "1"
        w["kummerkasten_intro"] = str(form.get("kummerkasten_intro") or "").strip()
        w["forum_enabled"] = form.get("forum_enabled") == "1"
        w["forum_categories"] = str(form.get("forum_categories") or "").strip()
    elif sec == "menu":
        w["menu_pages"] = [str(x) for x in form.getlist("menu_pages")]
    elif sec == "kontakt":
        for k in ("booking_email", "instagram_url", "youtube_url", "tiktok_url", "spotify_url", "soundcloud_url", "fanpage_url"):
            w[k] = str(form.get(k) or "").strip()
    elif sec == "impressum":
        w["imprint_text"] = str(form.get("imprint_text") or "").strip()
        w["privacy_url"] = str(form.get("privacy_url") or "").strip()

    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, f"/website?sec={quote(sec)}&flash=" + quote("Website-Einstellungen gespeichert.")), status_code=303)


@app.post("/website/news/ajax-save")
def website_news_ajax_save(
    request: Request,
    post_id: str = Form(""),
    artist_key: str = Form(...),
    artist_name: str = Form(""),
    title: str = Form(...),
    category: str = Form("Allgemein"),
    image_url: str = Form(""),
    content: str = Form(""),
):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return JSONResponse({"ok": False}, status_code=401)
    payload = {"artist_name": artist_name, "title": title.strip(), "category": category.strip() or "Allgemein", "image_url": image_url.strip(), "content": content.strip()}
    try:
        with httpx.Client(timeout=5.0) as client:
            if post_id.strip().isdigit():
                r = client.put(f"{AGENCY_INTERNAL_URL}/internal/artist-portal/news/{int(post_id)}", json=payload)
            else:
                r = client.post(f"{AGENCY_INTERNAL_URL}/internal/artist-portal/news", json=payload)
            if r.status_code < 400 and r.json().get("ok"):
                return JSONResponse({"ok": True})
    except Exception:
        pass
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    posts = list(w.get("news_posts") or [])
    if post_id.strip():
        for p in posts:
            if str(p.get("id")) == post_id.strip():
                p.update({"title": payload["title"], "category": payload["category"], "image_url": payload["image_url"], "content": payload["content"]})
                break
    else:
        posts.insert(0, {"id": secrets.token_hex(6), **payload, "status": "published", "created_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime())})
    w["news_posts"] = posts
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return JSONResponse({"ok": True})


@app.post("/website/video-cat/add")
def website_video_cat_add(request: Request, artist_key: str = Form(...), artist_name: str = Form(""), name: str = Form(...), cover_url: str = Form("")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    cats = list(w.get("video_categories") or [])
    cats.append({"id": "cat-" + secrets.token_hex(4), "name": name.strip(), "cover_url": cover_url.strip(), "video_ids": []})
    w["video_categories"] = cats
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=videos&flash=" + quote("Video-Kategorie erstellt.")), status_code=303)


@app.post("/website/video-cat/assign")
async def website_video_cat_assign(request: Request):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    form = await request.form()
    artist_key = str(form.get("artist_key") or "")
    cat_id = str(form.get("cat_id") or "")
    vids = [str(x) for x in form.getlist("video_ids")]
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    for c in (w.get("video_categories") or []):
        if str(c.get("id")) == cat_id:
            c["video_ids"] = vids
            break
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=videos&flash=" + quote("Video-Zuordnung gespeichert.")), status_code=303)


@app.post("/website/video-cat/delete")
def website_video_cat_delete(request: Request, artist_key: str = Form(...), cat_id: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    w["video_categories"] = [c for c in (w.get("video_categories") or []) if str(c.get("id")) != cat_id]
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=videos&flash=" + quote("Video-Kategorie gelöscht.")), status_code=303)


@app.post("/website/news/add")
def website_news_add(
    request: Request,
    artist_key: str = Form(...),
    artist_name: str = Form(""),
    title: str = Form(...),
    category: str = Form("News"),
    image_url: str = Form(""),
    content: str = Form(...),
):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    try:
        with httpx.Client(timeout=5.0) as client:
            r = client.post(
                f"{AGENCY_INTERNAL_URL}/internal/artist-portal/news",
                json={"artist_name": artist_name, "title": title.strip(), "category": category.strip() or "Allgemein", "image_url": image_url.strip(), "content": content.strip()},
            )
            if r.status_code < 400 and r.json().get("ok"):
                return RedirectResponse(_url(request, "/website?sec=news&flash=" + quote("News-Beitrag direkt in SAL Agency veröffentlicht.")), status_code=303)
    except Exception:
        pass
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    posts = list(w.get("news_posts") or [])
    posts.insert(0, {
        "id": secrets.token_hex(6),
        "title": title.strip(),
        "category": category.strip() or "News",
        "image_url": image_url.strip(),
        "content": content.strip(),
        "status": "published",
        "created_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
    })
    w["news_posts"] = posts
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=news&flash=" + quote("News-Beitrag veröffentlicht.")), status_code=303)


@app.post("/website/news/delete")
def website_news_delete(request: Request, artist_key: str = Form(...), post_id: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    if post_id.isdigit():
        try:
            with httpx.Client(timeout=5.0) as client:
                r = client.delete(f"{AGENCY_INTERNAL_URL}/internal/artist-portal/news/{int(post_id)}")
                if r.status_code < 400:
                    return RedirectResponse(_url(request, "/website?sec=news&flash=" + quote("Beitrag aus SAL Agency gelöscht.")), status_code=303)
        except Exception:
            pass
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    w["news_posts"] = [p for p in (w.get("news_posts") or []) if str(p.get("id")) != post_id]
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=news&flash=" + quote("Beitrag gelöscht.")), status_code=303)


@app.post("/website/shop/add")
def website_shop_add(
    request: Request,
    artist_key: str = Form(...),
    artist_name: str = Form(""),
    title: str = Form(...),
    category: str = Form("Merch"),
    price: str = Form(""),
    url: str = Form(""),
    image_url: str = Form(""),
    ret: str = Form("shop"),
):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    items = list(w.get("pro_shop_items") or [])
    items.insert(0, {
        "id": secrets.token_hex(6),
        "title": title.strip(),
        "category": category.strip() or "Merch",
        "price": price.strip(),
        "url": url.strip(),
        "image_url": image_url.strip(),
    })
    w["pro_shop_items"] = items
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    safe_ret = ret if ret in {"shop", "shop_items"} else "shop"
    return RedirectResponse(_url(request, f"/website?sec={safe_ret}&flash=" + quote("Shop-Produkt hinzugefügt.")), status_code=303)


@app.post("/website/shop/delete")
def website_shop_delete(request: Request, artist_key: str = Form(...), item_id: str = Form(...), ret: str = Form("shop")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    w["pro_shop_items"] = [it for it in (w.get("pro_shop_items") or []) if str(it.get("id")) != item_id]
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    safe_ret = ret if ret in {"shop", "shop_items"} else "shop"
    return RedirectResponse(_url(request, f"/website?sec={safe_ret}&flash=" + quote("Produkt gelöscht.")), status_code=303)


@app.post("/website/mail/add")
def website_mail_add(request: Request, artist_key: str = Form(...), artist_name: str = Form(""), address: str = Form(...), forward_to: str = Form(""), role: str = Form("Booking")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    boxes = list(w.get("mail_mailboxes") or [])
    boxes.append({"id": "mb-" + secrets.token_hex(4), "address": address.strip().lower(), "forward_to": forward_to.strip().lower(), "role": role.strip() or "Kontakt"})
    w["mail_mailboxes"] = boxes
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=mail&flash=" + quote("Postfach hinzugefügt.")), status_code=303)


@app.post("/website/mail/delete")
def website_mail_delete(request: Request, artist_key: str = Form(...), box_id: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    w["mail_mailboxes"] = [m for m in (w.get("mail_mailboxes") or []) if str(m.get("id")) != box_id]
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=mail&flash=" + quote("Postfach entfernt.")), status_code=303)


@app.post("/website/fotos/add")
def website_fotos_add(request: Request, artist_key: str = Form(...), artist_name: str = Form(""), title: str = Form(...), album: str = Form("Galerie"), url: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    photos = list(w.get("gallery_photos") or [])
    photos.insert(0, {"id": "ph-" + secrets.token_hex(4), "title": title.strip(), "album": album.strip() or "Galerie", "url": url.strip()})
    w["gallery_photos"] = photos
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=fotos&flash=" + quote("Foto zur Galerie hinzugefügt.")), status_code=303)


@app.post("/website/fotos/delete")
def website_fotos_delete(request: Request, artist_key: str = Form(...), photo_id: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    w["gallery_photos"] = [p for p in (w.get("gallery_photos") or []) if str(p.get("id")) != photo_id]
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=fotos&flash=" + quote("Foto entfernt.")), status_code=303)


@app.post("/website/shop/category/add")
def website_shop_cat_add(request: Request, artist_key: str = Form(...), artist_name: str = Form(""), name: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, artist_name)
    cats = list(w.get("shop_categories") or [])
    slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-") or secrets.token_hex(3)
    cats.append({"id": "sc-" + secrets.token_hex(4), "name": name.strip(), "slug": slug})
    w["shop_categories"] = cats
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=shop_categories&flash=" + quote("Shop-Kategorie erstellt.")), status_code=303)


@app.post("/website/shop/category/delete")
def website_shop_cat_delete(request: Request, artist_key: str = Form(...), cat_id: str = Form(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    w["shop_categories"] = [c for c in (w.get("shop_categories") or []) if str(c.get("id")) != cat_id]
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=shop_categories&flash=" + quote("Shop-Kategorie gelöscht.")), status_code=303)


@app.post("/website/shop/order/status")
def website_shop_order_status(request: Request, artist_key: str = Form(...), order_id: str = Form(...), status: str = Form("Neu")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    state = load_website_state()
    w = get_artist_website_cfg(state, artist_key, "")
    for o in (w.get("shop_orders") or []):
        if str(o.get("id")) == order_id:
            o["status"] = status.strip()
            break
    state.setdefault("websites", {})[artist_key] = w
    save_website_state(state)
    return RedirectResponse(_url(request, "/website?sec=shop_orders&flash=" + quote("Bestellstatus aktualisiert.")), status_code=303)


# ==============================================================================
# 3. Profil, Label & Video-Channel (für den aktiven Künstler!)
# ==============================================================================
@app.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, flash: str = "", error: str = ""):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    b = _base(request)
    state = load_website_state()
    music = fetch_music_data()
    videos = fetch_video_data()
    social = fetch_social_data()
    managed = build_unified_artists(user, music, videos, social)
    active_artist = resolve_active_artist(request, managed)

    music_card = ""
    if active_artist and active_artist.get("music_artist"):
        a = active_artist["music_artist"]
        music_card = f"""
        <div class="card">
          <h3 style="margin-top:0;">🎵 SAL Music Profil: {html.escape(str(a.get('name') or ''))} <span class="badge badge-info">ID #{a.get('id')}</span></h3>
          <form method="post" action="{b}/profile/artist/{a.get('id')}" style="display:flex;flex-direction:column;gap:12px;">
            <div class="form-grid">
              <div><label>Künstlername</label><input type="text" name="name" value="{html.escape(str(a.get('name') or ''))}" required></div>
              <div><label>Land / Herkunft</label><input type="text" name="country" value="{html.escape(str(a.get('country') or ''))}"></div>
            </div>
            <div><label>Biografie</label><textarea name="bio">{html.escape(str(a.get('bio') or ''))}</textarea></div>
            <div><button class="btn btn-primary" type="submit">💾 Direkt auf SAL Music speichern</button></div>
          </form>
        </div>"""

    channel_card = ""
    if active_artist and active_artist.get("video_channel"):
        c = active_artist["video_channel"]
        channel_card = f"""
        <div class="card">
          <h3 style="margin-top:0;">🎬 SAL Videos Channel: {html.escape(str(c.get('name') or c.get('handle') or ''))} <span class="badge badge-blue">ID #{c.get('id')}</span></h3>
          <form method="post" action="{b}/profile/channel/{c.get('id')}" style="display:flex;flex-direction:column;gap:12px;">
            <div class="form-grid">
              <div><label>Channel-Name</label><input type="text" name="name" value="{html.escape(str(c.get('name') or ''))}" required></div>
              <div><label>@Handle</label><input type="text" name="handle" value="{html.escape(str(c.get('handle') or ''))}"></div>
            </div>
            <div><label>Channel-Beschreibung</label><textarea name="description">{html.escape(str(c.get('description') or ''))}</textarea></div>
            <div><button class="btn btn-primary" type="submit">💾 Direkt auf SAL Videos speichern</button></div>
          </form>
        </div>"""

    fanpage_card = ""
    if active_artist and active_artist.get("social_fanpage"):
        fp = active_artist["social_fanpage"]
        fanpage_card = f"""
        <div class="card">
          <h3 style="margin-top:0;">🌐 SAL Social Fanpage: {html.escape(str(fp.get('display_name') or fp.get('nickname') or fp.get('username') or ''))} <span class="badge badge-ok">Verknüpft</span></h3>
          <p style="color:#64748b;margin:0 0 10px;">Diese Fanpage ist mit <strong>{html.escape(active_artist['name'])}</strong> verknüpft und wird nicht doppelt aufgelistet.</p>
          <a class="btn btn-sm" href="{html.escape(SOCIAL_PUBLIC_URL)}/" target="_blank" rel="noopener">↗ Auf SAL Social öffnen</a>
        </div>"""

    can_manage_labels = (user.get("role") or "").lower() in {"admin", "label_manager", "label"}
    if can_manage_labels:
        label_section = f"""
        <div class="card">
          <h2 style="margin-top:0;">🏷️ Label-Verwaltung (Berechtigt)</h2>
          <form method="post" action="{b}/profile/label" style="display:flex;flex-direction:column;gap:12px;">
            <div class="form-grid">
              <div><label>Label-Name</label><input type="text" name="label_name" value="{html.escape(state.get('label_name', ''))}" placeholder="z. B. SAL Records"></div>
              <div><label>Label-E-Mail</label><input type="email" name="label_email" value="{html.escape(state.get('label_email', ''))}"></div>
              <div><label>Label-Website</label><input type="url" name="label_website" value="{html.escape(state.get('label_website', ''))}"></div>
            </div>
            <div><button class="btn btn-primary" type="submit">💾 Label speichern</button></div>
          </form>
        </div>"""
    else:
        lbl_name = state.get("label_name") or "Kein Label zugeordnet"
        lbl_web = state.get("label_website") or ""
        label_section = f"""
        <div class="card">
          <h3 style="margin-top:0;">🏷️ Zugeordnetes Label</h3>
          <p style="margin:0;font-size:15px;"><strong>{html.escape(lbl_name)}</strong>{f' · <a href="{html.escape(lbl_web)}" target="_blank" rel="noopener">{html.escape(lbl_web)}</a>' if lbl_web else ''}</p>
          <small style="color:#64748b;">Label-Daten können nur von Benutzern mit Label-Verwaltungsrechten bearbeitet werden.</small>
        </div>"""

    body = f"""
    {label_section}
    {music_card}{channel_card}{fanpage_card}
    """
    aname = active_artist["name"] if active_artist else "Künstler"
    return render_page(request, "profile", f"Profil, Label & Kanäle · {aname}", "Alle verknüpften Profile für den ausgewählten Künstler an einem Ort.", body, managed, active_artist, flash=flash, error=error)


@app.post("/profile/label")
def save_label(request: Request, label_name: str = Form(""), label_email: str = Form(""), label_website: str = Form("")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    if (user.get("role") or "").lower() not in {"admin", "label_manager", "label"}:
        return RedirectResponse(_url(request, "/profile?error=" + quote("Keine Berechtigung zur Label-Verwaltung.")), status_code=303)
    st = load_website_state()
    st["label_name"], st["label_email"], st["label_website"] = label_name.strip(), label_email.strip(), label_website.strip()
    save_website_state(st)
    return RedirectResponse(_url(request, "/profile?flash=" + quote("Label-Daten gespeichert.")), status_code=303)


@app.post("/profile/artist/{artist_id}")
def update_music_artist(request: Request, artist_id: int, name: str = Form(...), country: str = Form(""), bio: str = Form("")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    ok = False
    with httpx.Client(timeout=5.0) as client:
        for base in MUSIC_INTERNAL_CANDIDATES:
            try:
                if client.put(f"{base}/api/agency/v1/admin/artists/{artist_id}", headers=_music_headers(), json={"name": name.strip(), "country": country.strip(), "bio": bio.strip()}).status_code < 400:
                    ok = True
                    break
            except Exception:
                continue
    return RedirectResponse(_url(request, "/profile?" + ("flash=" + quote("Künstlerprofil auf SAL Music aktualisiert.") if ok else "error=" + quote("Aktualisierung fehlgeschlagen."))), status_code=303)


@app.post("/profile/channel/{channel_id}")
def update_video_channel(request: Request, channel_id: int, name: str = Form(...), handle: str = Form(""), description: str = Form("")):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    ok = False
    with httpx.Client(timeout=5.0) as client:
        for base in VIDEO_INTERNAL_CANDIDATES:
            try:
                if client.post(f"{base}/internal/agency/channels/{channel_id}", headers=_video_headers(), json={"action": "update", "name": name.strip(), "handle": handle.strip(), "description": description.strip()}).status_code < 400:
                    ok = True
                    break
            except Exception:
                continue
    return RedirectResponse(_url(request, "/profile?" + ("flash=" + quote("Video-Channel auf SAL Videos aktualisiert.") if ok else "error=" + quote("Aktualisierung fehlgeschlagen."))), status_code=303)


# ==============================================================================
# 4. Musik-Releases (Album-Grid mit Filter, vorgefiltert auf aktiven Künstler!)
# ==============================================================================
@app.get("/music", response_class=HTMLResponse)
def music_releases_page(request: Request, flash: str = "", error: str = ""):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    b = _base(request)
    music = fetch_music_data()
    videos = fetch_video_data()
    social = fetch_social_data()
    managed = build_unified_artists(user, music, videos, social)
    active_artist = resolve_active_artist(request, managed)

    agency_aid = resolve_agency_artist_id(active_artist)
    if agency_aid and active_artist:
        iframe_src = f"{b}/agency/artists/{agency_aid}/releases" if STANDALONE_DB_ACTIVE else f"{b}/agency-proxy/agency/artists/{agency_aid}/releases"
        body = f"""
        <div class="card" style="padding:0;overflow:hidden;border-radius:16px;">
          <iframe id="salAgencyLiveFrame" src="{html.escape(iframe_src)}" style="width:100%;min-height:820px;border:0;display:block;background:#f8fafc;"></iframe>
        </div>
        <script>
          window.addEventListener('message', function(ev) {{
            if (!ev || !ev.data) return;
            if (ev.data.type === 'sal-artist-height' && Number(ev.data.h) > 300) {{
              const fr = document.getElementById('salAgencyLiveFrame');
              if (fr) fr.style.height = (Number(ev.data.h) + 40) + 'px';
            }} else if (ev.data.type === 'sal-artist-scroll-top') {{
              window.scrollTo({{ top: 0, behavior: 'smooth' }});
            }}
          }});
        </script>
        """
        return render_page(
            request,
            "music",
            f"Veröffentlichungen · {active_artist['name']}",
            "Vollständige Musik-, Track-, Cover-, Mediathek- & recordJet-Verwaltung direkt über die zentrale Datenbank.",
            body,
            managed,
            active_artist,
            flash=flash,
            error=error,
        )

    allowed_music_ids = {int(a["music_artist"]["id"]) for a in managed if a.get("music_artist") and a["music_artist"].get("id")}
    active_music_id = int(active_artist["music_artist"]["id"]) if (active_artist and active_artist.get("music_artist")) else 0

    artists = [a for a in music["artists"] if int(a.get("id") or 0) in allowed_music_ids]
    albums = [al for al in music["albums"] if int(al.get("artist_id") or 0) in allowed_music_ids]
    tracks = [t for t in music["tracks"] if int(t.get("artist_id") or 0) in allowed_music_ids]

    artist_opts = "".join(
        f'<option value="{a.get("id")}" {"selected" if int(a.get("id") or 0) == active_music_id else ""}>{html.escape(str(a.get("name") or ""))}</option>'
        for a in artists
    )
    genres = sorted({str(al.get("primary_genre") or "").strip() for al in albums if str(al.get("primary_genre") or "").strip()})
    genre_opts = "".join(f'<option value="{html.escape(g.lower())}">{html.escape(g)}</option>' for g in genres)

    tracks_by_album: dict[int, list[dict[str, Any]]] = {}
    loose_tracks: list[dict[str, Any]] = []
    for t in tracks:
        aid = t.get("album_id")
        if aid:
            tracks_by_album.setdefault(int(aid), []).append(t)
        else:
            loose_tracks.append(t)

    album_cards: list[str] = []
    for al in albums:
        al_id = int(al.get("id") or 0)
        al_tracks = tracks_by_album.get(al_id, [])
        rtype = str(al.get("release_type") or "album").lower()
        genre = str(al.get("primary_genre") or "").strip()
        cover_rel = str(al.get("cover_url") or "").strip()
        cover_html = f'<img src="{b}/cover/album/{al_id}" alt="{html.escape(str(al.get("title") or ""))}" loading="lazy" onerror="this.style.display=\'none\';this.parentElement.insertAdjacentText(\'afterbegin\',\'💿\')">'
        track_lis = "".join(
            f'<li><span>{int(t.get("track_number") or idx)}. {html.escape(str(t.get("title") or ""))}</span><span style="color:#64748b;">▶ {int(t.get("play_count") or 0)}</span></li>'
            for idx, t in enumerate(al_tracks, 1)
        )
        search_blob = " ".join([str(al.get("title") or ""), str(al.get("artist_name") or ""), str(al.get("label_name") or ""), genre, " ".join(str(t.get("title") or "") for t in al_tracks)]).lower()
        album_cards.append(f"""
        <article class="album-card" data-artist="{al.get('artist_id', '')}" data-type="{html.escape(rtype)}" data-genre="{html.escape(genre.lower())}" data-search="{html.escape(search_blob)}">
          <div class="album-cover">{cover_html}<span class="album-type-tag">{html.escape(rtype.upper())}</span></div>
          <div class="album-body">
            <h3 class="album-title">{html.escape(str(al.get('title') or 'Unbenannt'))}</h3>
            <div class="album-meta"><strong>{html.escape(str(al.get('artist_name') or ''))}</strong></div>
            <div class="album-meta">{html.escape(str(al.get('release_date') or 'Kein Datum'))}{' · ' + html.escape(genre) if genre else ''}</div>
            <details class="album-tracks-box"><summary>🎵 {len(al_tracks)} Track(s) anzeigen</summary><ul class="album-track-list">{track_lis or '<li style="color:#64748b;">Keine Tracks.</li>'}</ul></details>
          </div>
        </article>""")

    loose_rows = "".join(
        f'<tr class="loose-track-row" data-artist="{t.get("artist_id", "")}" data-search="{html.escape((str(t.get("title") or "") + " " + str(t.get("artist_name") or "")).lower())}">'
        f'<td><strong>{html.escape(str(t.get("title") or ""))}</strong></td><td>{html.escape(str(t.get("artist_name") or "-"))}</td><td>{html.escape(str(t.get("genre") or "-"))}</td><td>▶ {int(t.get("play_count") or 0)}</td></tr>'
        for t in loose_tracks
    )

    body = f"""
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
        <div class="pill-group" id="typePills">
          <button type="button" class="pill-btn active" data-rtype="">Alle ({len(albums)})</button>
          <button type="button" class="pill-btn" data-rtype="album">💿 Alben</button>
          <button type="button" class="pill-btn" data-rtype="ep">📀 EPs</button>
          <button type="button" class="pill-btn" data-rtype="single">🎵 Singles</button>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button type="button" class="btn btn-primary" onclick="document.getElementById('uploadBox').open = !document.getElementById('uploadBox').open">➕ Neuen Release hochladen</button>
          <a class="btn" href="{html.escape(MUSIC_PUBLIC_URL)}" target="_blank" rel="noopener">↗ SAL Music</a>
        </div>
      </div>
      <div class="album-filter-bar">
        <div><label>Suche</label><input type="text" id="filterSearch" placeholder="Album, Track, Label..." oninput="filterAlbums()"></div>
        <div><label>Künstler</label><select id="filterArtist" onchange="filterAlbums()"><option value="">Alle meine Künstler ({len(artists)})</option>{artist_opts}</select></div>
        <div><label>Genre</label><select id="filterGenre" onchange="filterAlbums()"><option value="">Alle Genres</option>{genre_opts}</select></div>
      </div>
      <details id="uploadBox" style="border-top:1px solid #e2e8f0;padding-top:12px;">
        <summary style="cursor:pointer;font-weight:700;color:#7c3aed;">⬆️ Direkt-Upload an SAL Music</summary>
        <form method="post" action="{b}/music/upload" enctype="multipart/form-data" style="display:flex;flex-direction:column;gap:12px;margin-top:12px;">
          <div class="form-grid">
            <div><label>Track-Titel</label><input type="text" name="title" required></div>
            <div><label>Album / EP (optional)</label><input type="text" name="album_title" placeholder="Single"></div>
            <div><label>Künstler</label><select name="artist_id">{artist_opts or '<option value="">Standard</option>'}</select></div>
          </div>
          <div><label>Audiodatei</label><input type="file" name="audio_file" accept="audio/*" required></div>
          <div><button class="btn btn-primary" type="submit">🎵 Auf SAL Music veröffentlichen</button></div>
        </form>
      </details>
    </div>
    <div class="album-grid" id="albumGrid">{''.join(album_cards) or '<div class="card" style="grid-column:1/-1;"><p style="color:#64748b;margin:0;">Keine Alben gefunden.</p></div>'}</div>
    {'<div class="card"><h2 style="margin-top:0;">Einzel-Tracks / Singles (' + str(len(loose_tracks)) + ')</h2><div class="table-wrap"><table><thead><tr><th>Titel</th><th>Künstler</th><th>Genre</th><th>Plays</th></tr></thead><tbody>' + loose_rows + '</tbody></table></div></div>' if loose_tracks else ''}
    <script>
      let activeType = '';
      document.querySelectorAll('#typePills .pill-btn').forEach(btn => {{
        btn.addEventListener('click', () => {{
          document.querySelectorAll('#typePills .pill-btn').forEach(b => b.classList.remove('active'));
          btn.classList.add('active');
          activeType = btn.dataset.rtype || '';
          filterAlbums();
        }});
      }});
      function filterAlbums() {{
        const q = (document.getElementById('filterSearch').value || '').trim().toLowerCase();
        const artist = document.getElementById('filterArtist').value || '';
        const genre = document.getElementById('filterGenre').value || '';
        document.querySelectorAll('#albumGrid .album-card').forEach(card => {{
          const okQ = !q || (card.dataset.search || '').includes(q);
          const okA = !artist || card.dataset.artist === artist;
          const okT = !activeType || card.dataset.type === activeType;
          const okG = !genre || card.dataset.genre === genre;
          card.style.display = (okQ && okA && okT && okG) ? '' : 'none';
        }});
        document.querySelectorAll('.loose-track-row').forEach(row => {{
          const okQ = !q || (row.dataset.search || '').includes(q);
          const okA = !artist || row.dataset.artist === artist;
          row.style.display = (okQ && okA) ? '' : 'none';
        }});
      }}
      filterAlbums();
    </script>"""
    return render_page(request, "music", "Musik-Releases & Alben", "Alben, EPs und Singles direkt über die SAL Music API.", body, managed, active_artist, flash=flash, error=error)


@app.post("/music/upload")
async def upload_music_release(request: Request, title: str = Form(...), album_title: str = Form(""), artist_id: str = Form(""), audio_file: UploadFile = File(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    content = await audio_file.read()
    with httpx.Client(timeout=60.0) as client:
        for base in MUSIC_INTERNAL_CANDIDATES:
            try:
                r = client.post(
                    f"{base}/api/agency/v1/admin/demo/upload-track",
                    headers=_music_headers(),
                    data={"title": title.strip(), "album_title": album_title.strip(), "artist_id": artist_id.strip()},
                    files={"file": (audio_file.filename or "track.mp3", content, audio_file.content_type or "audio/mpeg")},
                )
                if r.status_code < 400:
                    return RedirectResponse(_url(request, "/music?flash=" + quote(f"'{title}' direkt an SAL Music übertragen.")), status_code=303)
            except Exception:
                continue
    return RedirectResponse(_url(request, "/music?error=" + quote("Upload zu SAL Music fehlgeschlagen.")), status_code=303)


# ==============================================================================
# 5. Video-Releases (gefiltert auf verwaltete / aktive Channels)
# ==============================================================================
@app.get("/videos", response_class=HTMLResponse)
def video_releases_page(request: Request, flash: str = "", error: str = ""):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    b = _base(request)
    music = fetch_music_data()
    videos = fetch_video_data()
    social = fetch_social_data()
    managed = build_unified_artists(user, music, videos, social)
    active_artist = resolve_active_artist(request, managed)

    agency_aid = resolve_agency_artist_id(active_artist)
    if agency_aid and active_artist:
        iframe_src = f"{b}/agency/artists/{agency_aid}/videos" if STANDALONE_DB_ACTIVE else f"{b}/agency-proxy/agency/artists/{agency_aid}/videos"
        body = f"""
        <div class="card" style="padding:0;overflow:hidden;border-radius:16px;">
          <iframe id="salAgencyLiveFrame" src="{html.escape(iframe_src)}" style="width:100%;min-height:820px;border:0;display:block;background:#f8fafc;"></iframe>
        </div>
        <script>
          window.addEventListener('message', function(ev) {{
            if (!ev || !ev.data) return;
            if (ev.data.type === 'sal-artist-height' && Number(ev.data.h) > 300) {{
              const fr = document.getElementById('salAgencyLiveFrame');
              if (fr) fr.style.height = (Number(ev.data.h) + 40) + 'px';
            }} else if (ev.data.type === 'sal-artist-scroll-top') {{
              window.scrollTo({{ top: 0, behavior: 'smooth' }});
            }}
          }});
        </script>
        """
        return render_page(
            request,
            "videos",
            f"Video-Verwaltung · {active_artist['name']}",
            "Vollständige Video-Verwaltung, Upload & SAL-Videos-Verknüpfung direkt über die zentrale Datenbank.",
            body,
            managed,
            active_artist,
            flash=flash,
            error=error,
        )

    allowed_chan_ids = {int(a["video_channel"]["id"]) for a in managed if a.get("video_channel") and a["video_channel"].get("id")}
    active_chan_id = int(active_artist["video_channel"]["id"]) if (active_artist and active_artist.get("video_channel")) else 0

    chans = [c for c in videos["channels"] if int(c.get("id") or 0) in allowed_chan_ids]
    vids = [v for v in videos["videos"] if int(v.get("channel_id") or 0) in allowed_chan_ids and (not active_chan_id or int(v.get("channel_id") or 0) == active_chan_id)]

    chan_opts = "".join(
        f'<option value="{c.get("id")}" {"selected" if int(c.get("id") or 0) == active_chan_id else ""}>{html.escape(str(c.get("name") or c.get("handle") or ""))}</option>'
        for c in chans
    )
    vid_rows = "".join(
        f"<tr><td><strong>{html.escape(str(v.get('title') or ''))}</strong></td><td>{html.escape(str(v.get('channel_name') or v.get('channel_id') or '-'))}</td><td><span class='badge badge-info'>{html.escape(str(v.get('status') or 'public'))}</span></td></tr>"
        for v in vids
    )
    body = f"""
    <div class="card">
      <h2 style="margin-top:0;">⬆️ Neues Video-Release direkt zu SAL Videos hochladen</h2>
      <form method="post" action="{b}/videos/upload" enctype="multipart/form-data" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid">
          <div><label>Video-Titel</label><input type="text" name="title" required></div>
          <div><label>Ziel-Channel (SAL Videos)</label><select name="channel_id">{chan_opts or '<option value="">Standard-Channel</option>'}</select></div>
        </div>
        <div><label>Beschreibung</label><textarea name="description"></textarea></div>
        <div><label>Videodatei (MP4, WebM, MOV)</label><input type="file" name="video_file" accept="video/*" required></div>
        <div><button class="btn btn-primary" type="submit">🎬 Direkt auf SAL Videos veröffentlichen</button></div>
      </form>
    </div>
    <div class="card">
      <h2 style="margin-top:0;">Videos ({len(vids)})</h2>
      <div class="table-wrap"><table><thead><tr><th>Titel</th><th>Channel</th><th>Status</th></tr></thead>
      <tbody>{vid_rows or '<tr><td colspan="3" style="color:#64748b;">Keine Videos für den ausgewählten Künstler gefunden.</td></tr>'}</tbody></table></div>
    </div>"""
    return render_page(request, "videos", "Video-Releases (SAL Videos API)", "Alle Videodateien liegen direkt auf SAL Videos und werden per API verwaltet.", body, managed, active_artist, flash=flash, error=error)


@app.post("/videos/upload")
async def upload_video_release(request: Request, title: str = Form(...), description: str = Form(""), channel_id: str = Form(""), video_file: UploadFile = File(...)):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    content = await video_file.read()
    with httpx.Client(timeout=120.0) as client:
        for base in VIDEO_INTERNAL_CANDIDATES:
            try:
                r = client.post(
                    f"{base}/internal/agency/demo/upload-video",
                    headers=_video_headers(),
                    data={"title": title.strip(), "description": description.strip(), "channel_id": channel_id.strip()},
                    files={"file": (video_file.filename or "video.mp4", content, video_file.content_type or "video/mp4")},
                )
                if r.status_code < 400:
                    return RedirectResponse(_url(request, "/videos?flash=" + quote(f"'{title}' direkt an SAL Videos übertragen.")), status_code=303)
            except Exception:
                continue
    return RedirectResponse(_url(request, "/videos?error=" + quote("Upload zu SAL Videos fehlgeschlagen.")), status_code=303)


@app.get("/stats", response_class=HTMLResponse)
def artist_stats_page(request: Request, flash: str = "", error: str = ""):
    user = _require_user(request)
    if isinstance(user, RedirectResponse):
        return user
    music = fetch_music_data()
    videos = fetch_video_data()
    social = fetch_social_data()
    managed = build_unified_artists(user, music, videos, social)
    active_artist = resolve_active_artist(request, managed)

    allowed_music_ids = {int(a["music_artist"]["id"]) for a in managed if a.get("music_artist") and a["music_artist"].get("id")}
    active_mid = int(active_artist["music_artist"]["id"]) if (active_artist and active_artist.get("music_artist")) else 0

    albums_by_id = {int(al.get("id") or 0): al for al in music["albums"] if int(al.get("artist_id") or 0) in allowed_music_ids}

    # Verknüpfte Videos aus SAL Videos nach Titel & ID zuordnen
    vids_by_norm_title: dict[str, int] = {}
    vids_by_ext_id: dict[str, int] = {}
    for a in managed:
        cid = int(a["video_channel"]["id"]) if a.get("video_channel") else 0
        if not cid:
            continue
        for v in videos["videos"]:
            if int(v.get("channel_id") or 0) != cid:
                continue
            vc = int(v.get("views") or v.get("view_count") or 0)
            vid_id = str(v.get("id") or "").strip().lower()
            if vid_id:
                vids_by_ext_id[vid_id] = vc
            vkey = _norm_key(str(v.get("title") or ""))
            if vkey:
                vids_by_norm_title[vkey] = vids_by_norm_title.get(vkey, 0) + vc

    social_by_artist: dict[int, int] = {}
    for a in managed:
        mid = int(a["music_artist"]["id"]) if a.get("music_artist") else 0
        fp = a.get("social_fanpage") or {}
        if fp:
            social_by_artist[mid] = int(fp.get("followers_count") or fp.get("posts_count") or fp.get("likes_count") or 0)

    stat_rows: list[dict[str, Any]] = []
    for t in music["tracks"]:
        mid = int(t.get("artist_id") or 0)
        if mid not in allowed_music_ids:
            continue
        aid = int(t.get("album_id") or 0)
        al = albums_by_id.get(aid) or {}
        rtype = str(al.get("release_type") or ("single" if not aid else "album")).lower()
        rdate = str(t.get("release_date") or al.get("release_date") or t.get("created_at") or "")[:10]
        if len(rdate) < 10 or not rdate[:4].isdigit():
            rdate = time.strftime("%Y-%m-%d")
        m_plays = int(t.get("play_count") or 0)
        ext_vid = str(t.get("video_external_id") or "").strip().lower()
        t_norm = _norm_key(str(t.get("title") or ""))
        v_views = vids_by_ext_id.get(ext_vid, 0) if ext_vid else 0
        if v_views == 0:
            v_views = vids_by_norm_title.get(t_norm, 0)
        has_vid_link = bool(ext_vid or v_views > 0)
        s_plays = int(t.get("social_shares") or t.get("social_links") or (1 if social_by_artist.get(mid, 0) > 0 and m_plays > 0 else 0))
        stat_rows.append({
            "id": int(t.get("id") or 0),
            "title": str(t.get("title") or "Unbenannt"),
            "album_id": aid,
            "album": str(al.get("title") or "Single"),
            "rtype": rtype,
            "artist_id": mid,
            "artist_name": str(t.get("artist_name") or al.get("artist_name") or ""),
            "date": rdate,
            "has_video": has_vid_link,
            "music_plays": m_plays,
            "video_views": v_views,
            "social_plays": s_plays,
            "total": m_plays + v_views + s_plays,
        })

    artist_opts = "".join(
        f'<option value="{a["music_artist"]["id"]}" {"selected" if int(a["music_artist"]["id"]) == active_mid else ""}>{html.escape(a["name"])}</option>'
        for a in managed if a.get("music_artist") and a["music_artist"].get("id")
    )
    rows_json = json.dumps(stat_rows, ensure_ascii=False).replace("</", "<\\/")

    body = f"""
    <style>
      .rj-chart-wrap {{ display: flex; align-items: flex-end; gap: 10px; height: 200px; padding: 14px 8px 4px; overflow-x: auto; border-bottom: 1px solid #e2e8f0; }}
      .rj-col {{ flex: 1 0 36px; max-width: 68px; display: flex; flex-direction: column; align-items: center; gap: 6px; height: 100%; justify-content: flex-end; }}
      .rj-stack {{ width: 100%; display: flex; flex-direction: column-reverse; border-radius: 6px 6px 2px 2px; overflow: hidden; background: #f1f5f9; min-height: 4px; }}
      .rj-seg-m {{ background: #7c3aed; }}
      .rj-seg-v {{ background: #e11d48; }}
      .rj-seg-s {{ background: #0284c7; }}
      .rj-col-lbl {{ font-size: 11px; color: #64748b; white-space: nowrap; }}
      .rj-share-bar {{ display: flex; height: 14px; border-radius: 999px; overflow: hidden; background: #e2e8f0; margin: 10px 0 8px; }}
      .rj-legend {{ display: flex; flex-wrap: wrap; gap: 16px; font-size: 12.5px; color: #475569; }}
      .rj-dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 5px; }}
    </style>

    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
        <div class="pill-group" id="stViewPills">
          <button type="button" class="pill-btn active" data-view="songs">🎵 Nach Songs</button>
          <button type="button" class="pill-btn" data-view="albums">💿 Nach Alben &amp; EPs</button>
        </div>
        <div class="pill-group" id="stTypePills">
          <button type="button" class="pill-btn active" data-rtype="">Alle Typen</button>
          <button type="button" class="pill-btn" data-rtype="album">💿 Alben</button>
          <button type="button" class="pill-btn" data-rtype="ep">📀 EPs</button>
          <button type="button" class="pill-btn" data-rtype="single">🎵 Singles</button>
        </div>
        <button type="button" class="btn btn-sm" onclick="exportStatsCsv()">⬇️ CSV Export</button>
      </div>

      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;padding-top:10px;border-top:1px solid #e2e8f0;">
        <div class="pill-group" id="stRangePills">
          <button type="button" class="pill-btn active" data-range="all">Gesamt</button>
          <button type="button" class="pill-btn" data-range="today">Heute</button>
          <button type="button" class="pill-btn" data-range="7d">7 Tage</button>
          <button type="button" class="pill-btn" data-range="30d">30 Tage</button>
          <button type="button" class="pill-btn" data-range="month">Dieser Monat</button>
          <button type="button" class="pill-btn" data-range="year">Dieses Jahr</button>
          <button type="button" class="pill-btn" data-range="custom">📅 Von – Bis</button>
        </div>
        <div class="pill-group" id="stGranPills">
          <button type="button" class="pill-btn" data-gran="day">Tag</button>
          <button type="button" class="pill-btn active" data-gran="month">Monat</button>
          <button type="button" class="pill-btn" data-gran="year">Jahr</button>
        </div>
      </div>

      <div class="album-filter-bar">
        <div><label>Suche (Song / Album)</label><input type="text" id="stSearch" placeholder="Song, Album oder Artist suchen …" oninput="renderStats()"></div>
        <div><label>Künstler</label><select id="stArtist" onchange="renderStats()"><option value="">Alle meine Künstler ({len(managed)})</option>{artist_opts}</select></div>
        <div><label>Von (Datum)</label><input type="date" id="stFrom" onchange="selectCustomRange()"></div>
        <div><label>Bis (Datum)</label><input type="date" id="stTo" onchange="selectCustomRange()"></div>
      </div>
    </div>

    <div class="grid-kpi">
      <div class="card"><div class="kpi-val" id="kpiTotal" style="color:#7c3aed;">0</div><div class="kpi-lbl">🚀 Gesamt-Streams &amp; Abrufe</div></div>
      <div class="card"><div class="kpi-val" id="kpiMusic">0</div><div class="kpi-lbl">🎵 SAL Music (<span id="pctMusic">0%</span>)</div></div>
      <div class="card"><div class="kpi-val" id="kpiVideo" style="color:#e11d48;">0</div><div class="kpi-lbl">🎬 SAL Videos (<span id="pctVideo">0%</span>)</div></div>
      <div class="card"><div class="kpi-val" id="kpiSocial" style="color:#0284c7;">0</div><div class="kpi-lbl">🌐 SAL Social (<span id="pctSocial">0%</span>)</div></div>
    </div>

    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
        <h2 style="margin:0;">📈 Zeitverlauf &amp; Plattform-Verteilung</h2>
        <div class="rj-legend">
          <span><i class="rj-dot" style="background:#7c3aed;"></i>SAL Music</span>
          <span><i class="rj-dot" style="background:#e11d48;"></i>SAL Videos (inkl. Musikvideos)</span>
          <span><i class="rj-dot" style="background:#0284c7;"></i>SAL Social</span>
        </div>
      </div>
      <div class="rj-share-bar">
        <div id="barShareM" class="rj-seg-m" style="width:0%"></div>
        <div id="barShareV" class="rj-seg-v" style="width:0%"></div>
        <div id="barShareS" class="rj-seg-s" style="width:0%"></div>
      </div>
      <div id="rjTimeChart" class="rj-chart-wrap"></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">🏆 Top 10 <span id="stTopKindLabel">Songs</span></h2>
      <div id="stTopBars" style="display:flex;flex-direction:column;gap:10px;"></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">📋 Detail-Auswertung (<span id="stCount">0</span> Einträge)</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Titel / Release</th><th>Album / Typ</th><th>Künstler</th><th>Datum</th><th>🎬 Video</th><th>🎵 SAL Music</th><th>🎬 SAL Videos</th><th>🌐 SAL Social</th><th>Gesamt</th></tr></thead>
        <tbody id="stTableBody"></tbody>
      </table></div>
    </div>

    <script>
    (() => {{
      const ROWS = {rows_json};
      let viewMode = 'songs', rtype = '', rangeMode = 'all', gran = 'month', lastDisplay = [];
      const esc = s => String(s || '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
      const isoDate = d => d.toISOString().slice(0, 10);

      function applyPresetDates(mode) {{
        const now = new Date();
        const fromEl = document.getElementById('stFrom');
        const toEl = document.getElementById('stTo');
        if (!fromEl || !toEl) return;
        if (mode === 'all') {{ fromEl.value = ''; toEl.value = ''; }}
        else if (mode === 'today') {{ fromEl.value = isoDate(now); toEl.value = isoDate(now); }}
        else if (mode === '7d') {{ const d = new Date(now); d.setDate(d.getDate() - 7); fromEl.value = isoDate(d); toEl.value = isoDate(now); }}
        else if (mode === '30d') {{ const d = new Date(now); d.setDate(d.getDate() - 30); fromEl.value = isoDate(d); toEl.value = isoDate(now); }}
        else if (mode === 'month') {{ fromEl.value = isoDate(new Date(now.getFullYear(), now.getMonth(), 1)); toEl.value = isoDate(now); }}
        else if (mode === 'year') {{ fromEl.value = now.getFullYear() + '-01-01'; toEl.value = isoDate(now); }}
      }}

      window.selectCustomRange = function() {{
        rangeMode = 'custom';
        document.querySelectorAll('#stRangePills .pill-btn').forEach(x => x.classList.toggle('active', x.dataset.range === 'custom'));
        window.renderStats();
      }};

      document.querySelectorAll('#stViewPills .pill-btn').forEach(b => b.addEventListener('click', () => {{
        document.querySelectorAll('#stViewPills .pill-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active'); viewMode = b.dataset.view || 'songs'; window.renderStats();
      }}));
      document.querySelectorAll('#stTypePills .pill-btn').forEach(b => b.addEventListener('click', () => {{
        document.querySelectorAll('#stTypePills .pill-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active'); rtype = b.dataset.rtype || ''; window.renderStats();
      }}));
      document.querySelectorAll('#stRangePills .pill-btn').forEach(b => b.addEventListener('click', () => {{
        document.querySelectorAll('#stRangePills .pill-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active'); rangeMode = b.dataset.range || 'all';
        if (rangeMode !== 'custom') applyPresetDates(rangeMode);
        window.renderStats();
      }}));
      document.querySelectorAll('#stGranPills .pill-btn').forEach(b => b.addEventListener('click', () => {{
        document.querySelectorAll('#stGranPills .pill-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active'); gran = b.dataset.gran || 'month'; window.renderStats();
      }}));

      window.renderStats = function() {{
        const q = (document.getElementById('stSearch')?.value || '').trim().toLowerCase();
        const art = document.getElementById('stArtist')?.value || '';
        const dFrom = document.getElementById('stFrom')?.value || '';
        const dTo = document.getElementById('stTo')?.value || '';

        const filtered = ROWS.filter(r => {{
          if (art && String(r.artist_id) !== art) return false;
          if (rtype && r.rtype !== rtype) return false;
          if (dFrom && r.date < dFrom) return false;
          if (dTo && r.date > dTo) return false;
          if (q && !(r.title.toLowerCase().includes(q) || r.album.toLowerCase().includes(q) || r.artist_name.toLowerCase().includes(q))) return false;
          return true;
        }});

        let sumM = 0, sumV = 0, sumS = 0;
        const buckets = new Map();
        filtered.forEach(r => {{
          sumM += r.music_plays; sumV += r.video_views; sumS += r.social_plays;
          const bkey = gran === 'day' ? r.date : (gran === 'year' ? r.date.slice(0, 4) : r.date.slice(0, 7));
          const cur = buckets.get(bkey) || {{ m: 0, v: 0, s: 0 }};
          cur.m += r.music_plays; cur.v += r.video_views; cur.s += r.social_plays;
          buckets.set(bkey, cur);
        }});
        const sumAll = sumM + sumV + sumS;
        const pct = v => sumAll > 0 ? Math.round((v / sumAll) * 100) + '%' : '0%';
        document.getElementById('kpiTotal').textContent = sumAll.toLocaleString('de-DE');
        document.getElementById('kpiMusic').textContent = sumM.toLocaleString('de-DE');
        document.getElementById('kpiVideo').textContent = sumV.toLocaleString('de-DE');
        document.getElementById('kpiSocial').textContent = sumS.toLocaleString('de-DE');
        document.getElementById('pctMusic').textContent = pct(sumM);
        document.getElementById('pctVideo').textContent = pct(sumV);
        document.getElementById('pctSocial').textContent = pct(sumS);
        document.getElementById('barShareM').style.width = pct(sumM);
        document.getElementById('barShareV').style.width = pct(sumV);
        document.getElementById('barShareS').style.width = pct(sumS);

        // Zeitverlaufs-Chart rendern
        const bEntries = Array.from(buckets.entries()).sort((a, b) => a[0].localeCompare(b[0])).slice(-24);
        const maxB = Math.max(1, ...bEntries.map(([, v]) => v.m + v.v + v.s));
        document.getElementById('rjTimeChart').innerHTML = bEntries.length ? bEntries.map(([k, v]) => {{
          const tot = v.m + v.v + v.s;
          const hTot = Math.max(6, Math.round((tot / maxB) * 155));
          const hM = tot ? Math.round((v.m / tot) * hTot) : 0;
          const hV = tot ? Math.round((v.v / tot) * hTot) : 0;
          const hS = Math.max(0, hTot - hM - hV);
          return `<div class="rj-col" title="${{esc(k)}}: ${{tot}} (Music ${{v.m}} · Video ${{v.v}} · Social ${{v.s}})"><span style="font-size:11px;font-weight:700;color:#334155;">${{tot}}</span><div class="rj-stack" style="height:${{hTot}}px"><div class="rj-seg-m" style="height:${{hM}}px"></div><div class="rj-seg-v" style="height:${{hV}}px"></div><div class="rj-seg-s" style="height:${{hS}}px"></div></div><span class="rj-col-lbl">${{esc(k)}}</span></div>`;
        }}).join('') : '<p style="color:#64748b;margin:auto;">Keine Zeitreihen-Daten im gewählten Zeitraum.</p>';

        // Aggregieren nach Songs ODER Alben/EPs
        let displayRows = [];
        if (viewMode === 'albums') {{
          const byAlb = new Map();
          filtered.forEach(r => {{
            const k = r.artist_id + ':' + (r.album_id || r.album);
            const cur = byAlb.get(k) || {{ title: r.album, sub: r.rtype.toUpperCase(), artist_name: r.artist_name, date: r.date, has_video: false, music_plays: 0, video_views: 0, social_plays: 0, total: 0 }};
            cur.music_plays += r.music_plays; cur.video_views += r.video_views; cur.social_plays += r.social_plays; cur.total += r.total;
            if (r.has_video) cur.has_video = true;
            if (r.date > cur.date) cur.date = r.date;
            byAlb.set(k, cur);
          }});
          displayRows = Array.from(byAlb.values()).sort((a, b) => b.total - a.total);
          document.getElementById('stTopKindLabel').textContent = 'Alben & EPs';
        }} else {{
          displayRows = filtered.map(r => ({{ title: r.title, sub: r.album + ' · ' + r.rtype.toUpperCase(), artist_name: r.artist_name, date: r.date, has_video: r.has_video, music_plays: r.music_plays, video_views: r.video_views, social_plays: r.social_plays, total: r.total }})).sort((a, b) => b.total - a.total);
          document.getElementById('stTopKindLabel').textContent = 'Songs';
        }}
        lastDisplay = displayRows;
        document.getElementById('stCount').textContent = String(displayRows.length);

        const top = displayRows.slice(0, 10);
        const maxVal = Math.max(1, ...top.map(r => r.total));
        document.getElementById('stTopBars').innerHTML = top.length ? top.map(r => {{
          const pctW = Math.max(4, Math.round((r.total / maxVal) * 100));
          return `<div><div style="display:flex;justify-content:space-between;font-size:13px;margin-bottom:3px;"><strong>${{esc(r.title)}}</strong><span style="color:#64748b;">${{r.total.toLocaleString('de-DE')}} (🎵 ${{r.music_plays}} · 🎬 ${{r.video_views}} · 🌐 ${{r.social_plays}})</span></div><div class="stat-bar-track"><div class="stat-bar-fill" style="width:${{pctW}}%"></div></div></div>`;
        }}).join('') : '<p style="color:#64748b;margin:0;">Keine Daten für den gewählten Filter.</p>';

        document.getElementById('stTableBody').innerHTML = displayRows.length ? displayRows.map(r =>
          `<tr><td><strong>${{esc(r.title)}}</strong></td><td><span class="badge badge-info">${{esc(r.sub)}}</span></td><td>${{esc(r.artist_name)}}</td><td>${{esc(r.date)}}</td><td>${{r.has_video ? '<span class="badge badge-ok">🎬 Verknüpft</span>' : '–'}}</td><td>${{r.music_plays}}</td><td>${{r.video_views}}</td><td>${{r.social_plays}}</td><td><strong>${{r.total}}</strong></td></tr>`
        ).join('') : '<tr><td colspan="9" style="color:#64748b;">Keine Einträge gefunden.</td></tr>';
      }};

      window.exportStatsCsv = function() {{
        const header = ['Titel', 'Album/Typ', 'Kuenstler', 'Datum', 'SAL_Music', 'SAL_Videos', 'SAL_Social', 'Gesamt'];
        const lines = [header.join(';')].concat(lastDisplay.map(r =>
          [r.title, r.sub, r.artist_name, r.date, r.music_plays, r.video_views, r.social_plays, r.total].map(x => '"' + String(x || '').replace(/"/g, '""') + '"').join(';')
        ));
        const blob = new Blob([lines.join('\\n')], {{ type: 'text/csv;charset=utf-8' }});
        const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'sal-artist-statistiken.csv'; a.click();
      }};

      window.renderStats();
    }})();
    </script>
    """
    aname = active_artist["name"] if active_artist else "Alle Künstler"
    return render_page(request, "stats", f"Streaming-Statistiken · {aname}", "recordJet-Style Analytics für SAL Music, SAL Videos (inkl. verknüpfter Musikvideos) und SAL Social – filterbar nach Artist, Song/Album/EP & Zeitraum (Tag, Monat, Jahr, Von–Bis).", body, managed, active_artist, flash=flash, error=error)


@app.get("/uploads/{filepath:path}")
def serve_artist_uploads(filepath: str):
    """Liefert Uploads (Galerie, Beitragsbilder, Logos) lokal aus SAL DATA oder per Fallback von suite."""
    from fastapi.responses import FileResponse
    import mimetypes
    rel = Path(filepath.lstrip("/"))
    if ".." in rel.parts:
        return Response(status_code=404)
    for root_dir in (
        Path(os.getenv("SAL_UPLOADS_DIR", "/app/uploads")).resolve(),
        Path(os.getenv("SAL_CLOUD_DIR", "/app/cloud_files")).resolve(),
    ):
        cand = (root_dir / rel).resolve()
        if root_dir in cand.parents and cand.is_file():
            ctype, _ = mimetypes.guess_type(str(cand))
            return FileResponse(str(cand), media_type=ctype or "application/octet-stream", headers={"Cache-Control": "public, max-age=86400"})
    try:
        with httpx.Client(timeout=4.0, trust_env=False) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/uploads/{filepath.lstrip('/')}")
            if r.status_code == 200:
                return Response(content=r.content, media_type=r.headers.get("content-type", "application/octet-stream"), headers={"Cache-Control": "public, max-age=86400"})
    except Exception:
        pass
    return Response(status_code=404)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "sal-artist",
        "version": APP_VERSION,
        "standalone_db_active": STANDALONE_DB_ACTIVE,
        "standalone_db_error": STANDALONE_DB_ERROR,
    }


@app.get("/internal/artist/website")
def internal_artist_website():
    return JSONResponse(load_website_state())


# Eigenständige Artist-Module aus SAL Artist/modules/ direkt auf PostgreSQL aktivieren
STANDALONE_DB_ACTIVE = False
STANDALONE_DB_ERROR = ""
try:
    from artist_engine import install_standalone_artist_modules
    STANDALONE_DB_ACTIVE = install_standalone_artist_modules(app, get_current_user, lambda *a, **kw: HTMLResponse(""))
    if STANDALONE_DB_ACTIVE:
        from modules import artist_directory
        artist_directory.install(app,get_current_user,_base)
except Exception as _eng_exc:
    STANDALONE_DB_ERROR = str(_eng_exc)
    print(f"[SAL Artist] Hinweis: Standalone DB-Engine nicht aktiv ({_eng_exc}), nutze Proxy-Fallback.")
