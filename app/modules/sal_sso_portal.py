"""Central SAL Single Sign-On (sso.sal-sys.de), Profile Hub, Sync & Developer Admin."""
import hashlib
import hmac
import html
import os
import re
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
import jwt
from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from modules.agency_oauth_providers import SOCIAL_PROVIDERS
from modules.sal_sso_mail import (
    encrypt_secret,
    list_sal_mail_accounts,
    load_sso_config,
    render_branded_email,
    save_sso_config,
    send_sso_email,
)

SSO_SOCIAL_ORDER = ("google", "youtube", "amazon", "facebook", "paypal")
LEGAL_PAGES = {
    "agb": ("AGB", "legal_agb"),
    "datenschutz": ("Datenschutz", "legal_datenschutz"),
    "impressum": ("Impressum", "legal_impressum"),
}


def _clean_origin(value: str, default: str) -> str:
    raw = (value or default).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return raw
    return default.rstrip("/")


def backend_origin() -> str:
    return _clean_origin(os.getenv("SAL_PUBLIC_URL", ""), "https://backend.sal-sys.de")


def sso_origin() -> str:
    return _clean_origin(os.getenv("SAL_SSO_URL", ""), "https://sso.sal-sys.de")


def configured_sso_origin() -> str:
    """Return configured SAL_SSO_URL if explicitly set, else empty string."""
    raw = (os.getenv("SAL_SSO_URL") or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return raw
    return ""


def sso_hostname() -> str:
    return (urllib.parse.urlsplit(sso_origin()).hostname or "").lower().rstrip(".")


def backend_hostname() -> str:
    return (urllib.parse.urlsplit(backend_origin()).hostname or "").lower().rstrip(".")


def request_hostname(request: Request) -> str:
    raw = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("x-original-host")
        or request.headers.get("host")
        or ""
    ).split(",")[0].strip()
    if raw:
        if raw.startswith("["):
            host = raw.split("]", 1)[0].lstrip("[")
        else:
            host = raw.split(":", 1)[0]
        return host.lower().rstrip(".")
    return (request.url.hostname or "").lower().rstrip(".")


def is_sso_host(request: Request) -> bool:
    host = request_hostname(request)
    if not host:
        return False
    if host.startswith("sso."):
        return True
    target = sso_hostname()
    return bool(target and host == target)


def shared_cookie_domain(request: Optional[Request] = None) -> Optional[str]:
    """Return shared cookie domain (e.g. '.sal-sys.de') if applicable to the request host."""
    explicit = (os.getenv("SAL_SSO_COOKIE_DOMAIN") or "").strip().lower()
    candidate = ""
    if explicit:
        candidate = explicit if explicit.startswith(".") else "." + explicit
    else:
        sso_h = sso_hostname()
        pub_h = backend_hostname()
        if sso_h and pub_h:
            sso_parts = sso_h.split(".")
            pub_parts = pub_h.split(".")
            common = []
            for a, b in zip(reversed(sso_parts), reversed(pub_parts)):
                if a == b:
                    common.append(a)
                else:
                    break
            if len(common) >= 2:
                candidate = "." + ".".join(reversed(common))
    if not candidate:
        return None
    if request is not None:
        host = request_hostname(request)
        bare = candidate.lstrip(".")
        if not host or (host != bare and not host.endswith("." + bare)):
            return None
    return candidate


def sso_login_redirect_url(return_to: str, request: Optional[Request] = None) -> str:
    origin = configured_sso_origin()
    query = urllib.parse.urlencode({"return_to": return_to}) if return_to else ""
    if origin:
        if request is not None and is_sso_host(request):
            return "/?" + query if query else "/"
        return origin + ("/?" + query if query else "/")
    return "/?" + query if query else "/"


def _is_sso_admin(user) -> bool:
    if not user:
        return False
    return getattr(user, "role", "") == "admin" or (getattr(user, "username", "") or "").casefold() == "sandro"


def _find_user_by_login(db, User, ident: str):
    from sqlalchemy import func
    user = db.query(User).filter(func.lower(User.username) == ident.casefold()).first()
    if not user and "@" in ident:
        user = db.query(User).filter(func.lower(User.email) == ident.casefold()).first()
    return user


def _find_duplicate_email(db, User, clean_email: str, exclude_user_id: int):
    from sqlalchemy import func
    return db.query(User).filter(func.lower(User.email) == clean_email, User.id != exclude_user_id).first()


def _find_duplicate_username(db, User, username: str):
    from sqlalchemy import func
    return db.query(User).filter(func.lower(User.username) == username.casefold()).first()


def _same_origin(request: Request) -> bool:
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return True
    parsed = urllib.parse.urlsplit(origin)
    req_host = (request.headers.get("host") or "").strip().lower()
    return bool(parsed.netloc and parsed.netloc.lower() == req_host)


def _describe_return_target(return_to: str) -> str:
    if not return_to:
        return ""
    if return_to.startswith("/agency/video-login"):
        return "SAL Videos"
    if return_to.startswith("/agency/music-login"):
        return "SAL Music"
    if return_to.startswith("/agency/social-login"):
        return "SAL Social"
    if return_to.startswith("/agency/cloud-login"):
        return "SAL Cloud"
    if return_to.startswith("/agency/pictures-login"):
        return "SAL Pictures"
    if return_to.startswith("/agency/chat-login"):
        return "SAL Chat"
    if return_to.startswith("/artist-account/sso"):
        return "SAL Künstlerseite"
    if return_to.startswith("/RDP") or return_to.startswith("/rdp") or return_to.startswith("/agency/remote"):
        return "SAL Remote (RDP)"
    parsed = urllib.parse.urlsplit(return_to)
    if parsed.hostname:
        return parsed.hostname
    return "SAL Plattform"


def _render_sso_app_downloads_section() -> str:
    """Zeigt Nutzern automatisch die neuesten App-Versionen aus /app/app-downloads/ zum Download an."""
    from pathlib import Path as _P
    dl_dir = _P("/app/app-downloads")
    if not dl_dir.is_dir():
        return ""
    apps_list = []
    mf = dl_dir / "manifest.json"
    if mf.is_file():
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            for a in (data.get("apps") or {}).values():
                cur = a.get("current") or {}
                fn = str(cur.get("filename") or "")
                if fn and (dl_dir / fn).is_file():
                    apps_list.append({
                        "name": str(a.get("name") or fn),
                        "platform": str(a.get("platform") or "App"),
                        "version": str(cur.get("version") or ""),
                        "filename": fn,
                        "changelog": str(cur.get("changelog") or ""),
                    })
        except Exception:
            pass
    if not apps_list:
        for fp in sorted(dl_dir.iterdir()):
            if fp.is_file() and fp.name not in ("manifest.json", ".gitkeep") and not fp.name.startswith("."):
                ext = fp.suffix.lower()
                plat = "Android" if ext == ".apk" else ("Windows" if ext in (".exe", ".msi") else "App")
                apps_list.append({
                    "name": fp.stem.replace("-", " ").replace("_", " "),
                    "platform": plat,
                    "version": "",
                    "filename": fp.name,
                    "changelog": "",
                })
    if not apps_list:
        return ""
    pub = backend_origin().rstrip("/")
    cards = []
    for a in apps_list:
        ico = "🤖" if "android" in a["platform"].lower() else ("🪟" if "windows" in a["platform"].lower() else "📱")
        ver_b = f' · v{html.escape(a["version"])}' if a["version"] else ""
        chg = f'<div class="muted" style="font-size:12px;margin-top:4px;">{html.escape(a["changelog"])}</div>' if a["changelog"] else ""
        href = f'{pub}/app-downloads/{urllib.parse.quote(a["filename"])}'
        cards.append(
            f'<a class="app-card" href="{html.escape(href)}" download>'
            f'<div class="app-head"><span class="app-ico">{ico}</span><span class="app-badge">{html.escape(a["platform"])}{ver_b}</span></div>'
            f'<div class="app-name">{html.escape(a["name"])}</div>'
            f'<div class="app-desc">Neueste Version direkt herunterladen ({html.escape(a["filename"])})</div>'
            f'{chg}'
            f'<div class="app-status is-ok">⬇️ Jetzt herunterladen</div>'
            f'</a>'
        )
    return (
        '<section class="sso-card" style="margin-top:18px;">'
        '<h2>📱 SAL Apps &amp; Clients (Neueste Versionen)</h2>'
        '<div class="muted" style="margin-bottom:14px;">Lade dir die aktuellsten nativen Apps für Android &amp; Windows direkt herunter.</div>'
        f'<div class="grid-apps">{"".join(cards)}</div>'
        '</section>'
    )


def _platform_cards(primary_domains: dict, user_role: str) -> list[dict]:
    pub = backend_origin().rstrip("/")
    parsed_pub = urllib.parse.urlsplit(pub)
    pub_scheme = parsed_pub.scheme or "https"
    pub_host = (parsed_pub.hostname or "").lower()
    for _pref in ("www.", "agency.", "sso."):
        if pub_host.startswith(_pref):
            pub_host = pub_host[len(_pref):]
            break
    pub_port = f":{parsed_pub.port}" if parsed_pub.port else ""
    is_real_domain = bool(pub_host and "." in pub_host and not re.fullmatch(r"[0-9.]+", pub_host))

    def _sub_or_path(sub: str, path_fallback: str, env_key: str = "", dom_key: str = "") -> str:
        if dom_key and primary_domains.get(dom_key):
            return f"{pub_scheme}://{primary_domains[dom_key]}".rstrip("/")
        if env_key:
            env_val = (os.getenv(env_key) or "").strip().rstrip("/")
            if env_val:
                return env_val
        if is_real_domain:
            return f"{pub_scheme}://{sub}.{pub_host}{pub_port}"
        return f"{pub}{path_fallback}"

    chat_url = _sub_or_path("chat", "/SALChat", "CHAT_PUBLIC_URL") + "/"
    video_base = _sub_or_path("videos", "/SALVideos", "SAL_VIDEO_PUBLIC_URL", "video")
    music_base = _sub_or_path("music", "/SALMUSIC", "SAL_MUSIC_PUBLIC_URL", "music")
    social_base = _sub_or_path("social", "/SALSocial", "SAL_SOCIAL_PUBLIC_URL", "social")
    cloud_base = _sub_or_path("cloud", "/SALCloud", "SAL_CLOUD_PUBLIC_URL", "cloud")
    photos_base = _sub_or_path("photos", "/SALPictures", "SAL_PHOTOS_PUBLIC_URL", "pictures")
    rdp_base = _sub_or_path("rdp", "/RDP", "SAL_RDP_URL")
    backend_base = _sub_or_path("backend", "/SALBackend", "SAL_BACKEND_PUBLIC_URL")
    artist_base = _sub_or_path("artist", "/SALArtist", "SAL_ARTIST_PUBLIC_URL")
    git_base = _sub_or_path("git", "/GIT", "SAL_GIT_PUBLIC_URL", "git")

    cards = [
        {
            "key": "artist",
            "name": "SAL Artist",
            "desc": "Künstlerprofile, Label, Channels, Website & Releases",
            "url": artist_base + "/sso/start",
            "icon": "🎤",
            "badge": "Studio · SSO",
        },
    ]
    if user_role == "admin":
        cards.insert(0, {
            "key": "backend",
            "name": "SAL Backend",
            "desc": "Plattform-Steuerung, Benutzer, SSO, SEO, Wartung & Lizenzen",
            "url": backend_base + "/sso/start",
            "icon": "⚙️",
            "badge": "Admin · SSO",
        })

    return cards + [
        {
            "key": "cloud",
            "name": "SAL Cloud",
            "desc": "Dateien, Kalender, Kontakte, Notizen & Euro-Office",
            "url": cloud_base + "/sso/start",
            "icon": "☁️",
            "badge": "SSO",
        },
        {
            "key": "photos",
            "name": "SAL Photos",
            "desc": "Fotos, Alben & Medien-Galerie",
            "url": photos_base + "/sso/start",
            "icon": "🖼️",
            "badge": "SSO",
        },
        {
            "key": "rdp",
            "name": "SAL Remote (RDP)",
            "desc": "Fernwartung, Live-Chat & RDP-Geräte (rdp.sal-sys.de)",
            "url": rdp_base + "/",
            "icon": "🖥️",
            "badge": "RDP · SSO",
        },
        {
            "key": "video",
            "name": "SAL Videos",
            "desc": "Videos, Livestreams & Kanäle",
            "url": video_base + "/sso/start",
            "icon": "🎬",
            "badge": "SSO",
        },
        {
            "key": "music",
            "name": "SAL Music",
            "desc": "Musik-Streaming, Releases & Künstlerprofile",
            "url": music_base + "/sso/start",
            "icon": "🎵",
            "badge": "SSO",
        },
        {
            "key": "social",
            "name": "SAL Social",
            "desc": "Community, Beiträge & Fanpages",
            "url": social_base + "/suite/login",
            "icon": "🌐",
            "badge": "SSO",
        },
        {
            "key": "chat",
            "name": "SAL Chat",
            "desc": "Nachrichten, Gruppen & Anrufe",
            "url": chat_url,
            "icon": "💬",
            "badge": "SSO",
        },
        {
            "key": "mail",
            "name": "SAL Mail",
            "desc": "Webmail, Postfächer, Unterordner, Filter & Admin-Verwaltung",
            "url": "/sso/mail",
            "icon": "✉️",
            "badge": "Mail · SSO",
        },
        {
            "key": "git",
            "name": "SAL GitHub",
            "desc": "Eigener Git-Server, Repositories, Issues & GitHub-Spiegelung",
            "url": git_base + "/sso/start",
            "icon": "🐙",
            "badge": "Git · SSO",
        },
    ]


def fetch_platform_connection_statuses(db, user, secret: str) -> Dict[str, Dict[str, Any]]:
    """Prüft für jede SAL Plattform, ob der Benutzer dort bereits ein Konto hat und verbunden ist."""
    uid = int(user.id)
    uname = str(user.username or "")
    email = str(getattr(user, "email", None) or "").strip()
    statuses: Dict[str, Dict[str, Any]] = {
        "backend": {"connected": True, "label": "✅ Konto aktiv & verbunden"},
        "cloud": {"connected": True, "label": "✅ SSO-Konto verbunden"},
        "photos": {"connected": True, "label": "✅ SSO-Konto verbunden"},
        "rdp": {"connected": True, "label": "✅ SSO-Konto verbunden"},
        "video": {"connected": False, "label": "○ Noch nicht verbunden"},
        "music": {"connected": False, "label": "○ Noch nicht verbunden"},
        "social": {"connected": False, "label": "○ Noch nicht verbunden"},
        "chat": {"connected": True, "label": "✅ SSO-Konto verbunden"},
        "git": {"connected": True, "label": "✅ Git-Server aktiv & verbunden"},
        "mail": (
            {"connected": True, "label": f"✅ Verbunden ({email})"}
            if email
            else {"connected": False, "label": "○ Keine E-Mail hinterlegt"}
        ),
    }

    # Check shared PostgreSQL tables safely with SAVEPOINT so errors never abort the outer transaction
    from sqlalchemy import text
    try:
        with db.begin_nested():
            c_cnt = db.execute(text("SELECT COUNT(*) FROM cloud_items WHERE owner = :u"), {"u": uname}).scalar() or 0
            if c_cnt > 0:
                statuses["cloud"] = {"connected": True, "label": f"✅ Verbunden ({int(c_cnt)} Dateien/Ordner)"}
    except Exception:
        pass
    try:
        from pathlib import Path as _Path
        rdp_file = _Path("/app/data/sal_remote") / f"devices_{uid}.json"
        if rdp_file.is_file():
            rdp_list = json.loads(rdp_file.read_text(encoding="utf-8"))
            if isinstance(rdp_list, list) and len(rdp_list) > 0:
                statuses["rdp"] = {"connected": True, "label": f"✅ Verbunden ({len(rdp_list)} Gerät(e))"}
    except Exception:
        pass

    # Check internal SSO endpoints for Videos, Music & Social
    music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
    music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret).strip()
    video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret).strip()
    social_base = (os.getenv("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
    checks = [
        ("video", f"http://sal-videos:8000/internal/sso/user-channels/{uid}", video_key, "channels"),
        ("music", f"{music_base}/api/agency/v1/sso/user-artists/{uid}", music_key, "artists"),
        ("social", f"{social_base}/internal/sso/user-fanpages/{uid}", secret, "pages"),
    ]
    with httpx.Client(timeout=2.5, trust_env=False) as client:
        for pkey, url, tok, list_field in checks:
            try:
                resp = client.get(url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
                if resp.status_code == 200:
                    data = resp.json() if isinstance(resp.json(), dict) else {}
                    items = data.get(list_field) if isinstance(data.get(list_field), list) else []
                    linked = bool(data.get("account_linked")) or len(items) > 0
                    if linked:
                        statuses[pkey] = {"connected": True, "label": "✅ Konto vorhanden & verbunden"}
                    else:
                        statuses[pkey] = {"connected": False, "label": "○ Noch kein Konto verbunden"}
                else:
                    statuses[pkey] = {"connected": False, "label": "⚠️ Status nicht abrufbar"}
            except Exception:
                statuses[pkey] = {"connected": False, "label": "⚠️ Plattform nicht erreichbar"}
    return statuses


def sync_profile_to_platforms(user, secret: str, social_links: str = "") -> Dict[str, Dict[str, Any]]:
    """Push central SSO profile fields + social links + avatar/cover URLs to SAL Social, SAL Videos & SAL Music."""
    pub = backend_origin()
    avatar_url = f"{pub}/profile-images/{urllib.parse.quote(user.profile_image)}" if getattr(user, "profile_image", None) else ""
    cover_url = f"{pub}/profile-images/{urllib.parse.quote(user.cover_image)}" if getattr(user, "cover_image", None) else ""
    payload = {
        "agency_user_id": int(user.id),
        "username": user.username or "",
        "display_name": (getattr(user, "display_name", None) or user.username or "").strip(),
        "email": (getattr(user, "email", None) or "").strip(),
        "short_bio": (getattr(user, "short_bio", None) or "").strip(),
        "about_me": (getattr(user, "about_me", None) or "").strip(),
        "my_story": (getattr(user, "my_story", None) or "").strip(),
        "social_links": (social_links or "").strip()[:2000],
        "avatar_url": avatar_url,
        "cover_url": cover_url,
    }
    music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
    music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret).strip()
    video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret).strip()
    targets = [
        ("SAL Social", "http://sal-social:5000/internal/sso/profile-sync", secret),
        ("SAL Videos", "http://sal-videos:8000/internal/sso/profile-sync", video_key),
        ("SAL Music", f"{music_base}/api/agency/v1/sso/profile-sync", music_key),
    ]
    results: Dict[str, Dict[str, Any]] = {}
    with httpx.Client(timeout=6.0, trust_env=False) as client:
        for name, url, token in targets:
            try:
                resp = client.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                )
                if resp.status_code == 200:
                    data = resp.json() if "application/json" in (resp.headers.get("content-type") or "") else {}
                    results[name] = {"ok": True, "detail": data.get("detail") or "Synchronisiert"}
                elif resp.status_code == 404:
                    results[name] = {"ok": False, "detail": "Konto dort noch nicht einmalig angemeldet"}
                else:
                    results[name] = {"ok": False, "detail": f"HTTP {resp.status_code}"}
            except Exception:
                results[name] = {"ok": False, "detail": "Plattform aktuell nicht erreichbar"}
    return results


def fetch_user_linked_entities(user_id: int, secret: str) -> Dict[str, Any]:
    """Fetch user's linked SAL Videos channels, SAL Music artists, and SAL Social fanpages."""
    music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
    music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret).strip()
    video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret).strip()
    social_base = (os.getenv("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
    out: Dict[str, Any] = {"channels": [], "artists": [], "fanpages": [], "errors": {}}
    targets = [
        ("channels", f"http://sal-videos:8000/internal/sso/user-channels/{int(user_id)}", video_key, "channels"),
        ("artists", f"{music_base}/api/agency/v1/sso/user-artists/{int(user_id)}", music_key, "artists"),
        ("fanpages", f"{social_base}/internal/sso/user-fanpages/{int(user_id)}", secret, "pages"),
    ]
    with httpx.Client(timeout=4.0, trust_env=False) as client:
        for key, url, token, json_field in targets:
            try:
                resp = client.get(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and isinstance(data.get(json_field), list):
                        out[key] = data[json_field]
                else:
                    out["errors"][key] = f"HTTP {resp.status_code}"
            except Exception:
                out["errors"][key] = "Plattform aktuell nicht erreichbar"
    return out


def _normalize_brand_key(value: str) -> str:
    """Normalize a handle or brand display name for cross-platform grouping."""
    raw = (value or "").strip().lstrip("@").casefold()
    return re.sub(r"[^a-z0-9]+", "", raw)


def render_linked_entities_panel(user, secret: str, next_url: str = "/sso", dark_mode: bool = True) -> str:
    """Render unified brand/account cards for linked Channels, Artists, and Fanpages (SSO Portal & Backend)."""
    data = fetch_user_linked_entities(int(user.id), secret)
    next_esc = html.escape(next_url, quote=True)
    panel_uid = f"salLinked_{secrets.token_hex(4)}"

    channels = data.get("channels") or []
    artists = data.get("artists") or []
    fanpages = data.get("fanpages") or []
    errors = data.get("errors") or {}

    groups: List[Dict[str, Any]] = []
    key_to_idx: Dict[str, int] = {}

    def _attach(kind: str, item: Dict[str, Any], raw_handle: str, raw_title: str) -> None:
        h_key = _normalize_brand_key(raw_handle)
        t_key = _normalize_brand_key(raw_title)
        cand_keys = [k for k in (h_key, t_key) if k]
        idx: Optional[int] = None
        for k in cand_keys:
            if k in key_to_idx:
                idx = key_to_idx[k]
                break
        if idx is None:
            idx = len(groups)
            groups.append(
                {
                    "display_name": "",
                    "handle": "",
                    "channels": [],
                    "artists": [],
                    "fanpages": [],
                }
            )
        for k in cand_keys:
            key_to_idx[k] = idx
        grp = groups[idx]
        grp[kind].append(item)
        clean_title = (raw_title or "").strip()
        clean_handle = (raw_handle or "").strip().lstrip("@")
        if clean_title and not grp["display_name"]:
            grp["display_name"] = clean_title
        if clean_handle and not grp["handle"]:
            grp["handle"] = clean_handle

    for c in channels:
        _attach("channels", c, c.get("name") or "", c.get("title") or c.get("name") or "")
    for a in artists:
        _attach("artists", a, a.get("handle") or "", a.get("name") or "")
    for fp in fanpages:
        _attach("fanpages", fp, fp.get("handle") or "", fp.get("name") or "")

    for grp in groups:
        if not grp["display_name"]:
            grp["display_name"] = grp["handle"] or "Unbenannter Account"

    groups.sort(
        key=lambda g: (
            -(int(bool(g["channels"])) + int(bool(g["artists"])) + int(bool(g["fanpages"]))),
            (g["display_name"] or "").casefold(),
        )
    )

    if dark_mode:
        card_style = "padding:16px;border-radius:14px;background:rgba(2,6,23,0.62);border:1px solid rgba(148,163,184,0.20);display:flex;flex-direction:column;gap:10px"
        det_style = "padding:11px 13px;border-radius:10px;background:rgba(15,23,42,0.75);border:1px solid rgba(148,163,184,0.18)"
        muted_style = "color:#94a3b8;font-size:12.5px"
        title_color = "#f8fafc"
        badge_base = "display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:999px;font-size:11.5px;font-weight:700;"
        badge_video = badge_base + "background:rgba(239,68,68,0.16);color:#fecaca;border:1px solid rgba(239,68,68,0.35)"
        badge_music = badge_base + "background:rgba(168,85,247,0.18);color:#e9d5ff;border:1px solid rgba(168,85,247,0.38)"
        badge_social = badge_base + "background:rgba(59,130,246,0.18);color:#bfdbfe;border:1px solid rgba(59,130,246,0.38)"
        badge_multi = badge_base + "background:rgba(16,185,129,0.16);color:#a7f3d0;border:1px solid rgba(16,185,129,0.35)"
        filter_bg = "rgba(30,41,59,0.75)"
        filter_fg = "#e2e8f0"
        filter_border = "rgba(148,163,184,0.28)"
        filter_active_bg = "#2563eb"
        filter_active_fg = "#ffffff"
        err_style = "padding:10px 12px;border-radius:10px;background:rgba(245,158,11,0.12);border:1px solid rgba(245,158,11,0.32);color:#fde68a;font-size:12.5px;margin-bottom:12px"
        btn_cls = "btn"
    else:
        card_style = "padding:16px;border-radius:12px;background:#ffffff;border:1px solid #cbd5e1;box-shadow:0 2px 8px rgba(15,23,42,0.05);display:flex;flex-direction:column;gap:10px"
        det_style = "padding:11px 13px;border-radius:10px;background:#f8fafc;border:1px solid #cbd5e1"
        muted_style = "color:#64748b;font-size:12.5px"
        title_color = "#0f172a"
        badge_base = "display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:999px;font-size:11.5px;font-weight:700;"
        badge_video = badge_base + "background:#fee2e2;color:#991b1b;border:1px solid #fca5a5"
        badge_music = badge_base + "background:#f3e8ff;color:#6b21a8;border:1px solid #d8b4fe"
        badge_social = badge_base + "background:#dbeafe;color:#1e40af;border:1px solid #93c5fd"
        badge_multi = badge_base + "background:#d1fae5;color:#065f46;border:1px solid #6ee7b7"
        filter_bg = "#f1f5f9"
        filter_fg = "#1e293b"
        filter_border = "#cbd5e1"
        filter_active_bg = "#2563eb"
        filter_active_fg = "#ffffff"
        err_style = "padding:10px 12px;border-radius:10px;background:#fef3c7;border:1px solid #f59e0b;color:#92400e;font-size:12.5px;margin-bottom:12px"
        btn_cls = "btn-success"

    err_parts = []
    label_map = {"channels": "SAL Videos", "artists": "SAL Music", "fanpages": "SAL Social"}
    for ek, ev in errors.items():
        err_parts.append(f"{label_map.get(ek, ek)}: {ev}")
    err_html = (
        f'<div style="{err_style}">⚠️ Hinweis beim Laden: {html.escape(" · ".join(err_parts))}</div>'
        if err_parts
        else ""
    )

    cards_html_parts = []
    for grp in groups:
        p_tags = []
        badges = []
        if grp["channels"]:
            p_tags.append("video")
            cnt_lbl = f" ({len(grp['channels'])})" if len(grp["channels"]) > 1 else ""
            badges.append(f'<span style="{badge_video}">📺 Videos{cnt_lbl}</span>')
        if grp["artists"]:
            p_tags.append("music")
            cnt_lbl = f" ({len(grp['artists'])})" if len(grp["artists"]) > 1 else ""
            badges.append(f'<span style="{badge_music}">🎵 Music{cnt_lbl}</span>')
        if grp["fanpages"]:
            p_tags.append("social")
            cnt_lbl = f" ({len(grp['fanpages'])})" if len(grp["fanpages"]) > 1 else ""
            badges.append(f'<span style="{badge_social}">🌐 Social{cnt_lbl}</span>')
        if len(p_tags) >= 2:
            badges.append(f'<span style="{badge_multi}">🔗 {len(p_tags)} Plattformen</span>')

        detail_blocks = []
        for c in grp["channels"]:
            vis = c.get("channel_visibility") or "public"
            detail_blocks.append(f"""
            <details style="{det_style}">
              <summary style="cursor:pointer;font-weight:700;font-size:13.5px">📺 SAL Videos · {html.escape(c.get('title') or c.get('name') or '')} <span style="{muted_style}">@{html.escape(c.get('name') or '')} · {'🌐 Öffentlich' if vis == 'public' else '🔒 Privat'}</span></summary>
              <form method="post" action="/sso/linked/channel/{int(c['id'])}" style="display:grid;gap:9px;margin-top:12px">
                <input type="hidden" name="next" value="{next_esc}">
                <label class="field"><b>Kanaltitel</b><input type="text" name="title" maxlength="100" required value="{html.escape(c.get('title') or '', quote=True)}"></label>
                <label class="field"><b>Sichtbarkeit</b>
                  <select name="channel_visibility">
                    <option value="public" {"selected" if vis == "public" else ""}>🌐 Öffentlich</option>
                    <option value="private" {"selected" if vis != "public" else ""}>🔒 Privat</option>
                  </select>
                </label>
                <label class="field"><b>Kurzbeschreibung</b><textarea name="description" rows="3" maxlength="4000">{html.escape(c.get('description') or '')}</textarea></label>
                <label class="field"><b>Über mich (Kanal)</b><textarea name="about" rows="3" maxlength="10000">{html.escape(c.get('about') or '')}</textarea></label>
                <div><button type="submit" class="{btn_cls}">💾 Channel speichern</button></div>
              </form>
            </details>""")

        for a in grp["artists"]:
            detail_blocks.append(f"""
            <details style="{det_style}">
              <summary style="cursor:pointer;font-weight:700;font-size:13.5px">🎵 SAL Music · {html.escape(a.get('name') or '')} <span style="{muted_style}">{('@' + html.escape(a['handle'])) if a.get('handle') else ''}</span></summary>
              <form method="post" action="/sso/linked/artist/{int(a['id'])}" style="display:grid;gap:9px;margin-top:12px">
                <input type="hidden" name="next" value="{next_esc}">
                <label class="field"><b>Künstlername</b><input type="text" name="name" maxlength="150" required value="{html.escape(a.get('name') or '', quote=True)}"></label>
                <label class="field"><b>Website (optional)</b><input type="text" name="website_url" maxlength="500" value="{html.escape(a.get('website_url') or '', quote=True)}" placeholder="https://..."></label>
                <label class="field"><b>Kurzbiografie</b><textarea name="bio" rows="3" maxlength="4000">{html.escape(a.get('bio') or '')}</textarea></label>
                <label class="field"><b>Über den Künstler</b><textarea name="about_text" rows="3" maxlength="8000">{html.escape(a.get('about_text') or '')}</textarea></label>
                <div><button type="submit" class="{btn_cls}">💾 Artist speichern</button></div>
              </form>
            </details>""")

        for fp in grp["fanpages"]:
            detail_blocks.append(f"""
            <details style="{det_style}">
              <summary style="cursor:pointer;font-weight:700;font-size:13.5px">🌐 SAL Social · {html.escape(fp.get('name') or '')} <span style="{muted_style}">@{html.escape(fp.get('handle') or '')}</span></summary>
              <form method="post" action="/sso/linked/fanpage/{int(fp['id'])}" style="display:grid;gap:9px;margin-top:12px">
                <input type="hidden" name="next" value="{next_esc}">
                <label class="field"><b>Fanpage-Name</b><input type="text" name="name" maxlength="100" required value="{html.escape(fp.get('name') or '', quote=True)}"></label>
                <label class="field"><b>Ort / Stadt</b><input type="text" name="city" maxlength="100" value="{html.escape(fp.get('city') or '', quote=True)}"></label>
                <label class="field"><b>Biografie / Beschreibung</b><textarea name="bio" rows="3" maxlength="4000">{html.escape(fp.get('bio') or '')}</textarea></label>
                <label class="field"><b>Meine Geschichte</b><textarea name="my_story" rows="3" maxlength="8000">{html.escape(fp.get('my_story') or '')}</textarea></label>
                <div><button type="submit" class="{btn_cls}">💾 Fanpage speichern</button></div>
              </form>
            </details>""")

        ch_ids = ",".join(str(int(c["id"])) for c in grp["channels"] if c.get("id"))
        art_ids = ",".join(str(int(a["id"])) for a in grp["artists"] if a.get("id"))
        fp_ids = ",".join(str(int(fp["id"])) for fp in grp["fanpages"] if fp.get("id"))
        prefill_bio = (
            (grp["artists"][0].get("bio") if grp["artists"] else "")
            or (grp["channels"][0].get("description") if grp["channels"] else "")
            or (grp["fanpages"][0].get("bio") if grp["fanpages"] else "")
            or ""
        )
        prefill_about = (
            (grp["artists"][0].get("about_text") if grp["artists"] else "")
            or (grp["channels"][0].get("about") if grp["channels"] else "")
            or ""
        )
        prefill_story = (grp["fanpages"][0].get("my_story") if grp["fanpages"] else "") or ""
        prefill_web = (grp["artists"][0].get("website_url") if grp["artists"] else "") or ""

        sync_all_block = f"""
            <details style="{det_style};border-color:rgba(99,102,241,0.55)">
              <summary style="cursor:pointer;font-weight:800;font-size:13.5px;color:#818cf8">✨ Alle Kanäle gemeinsam synchronisieren (Social-Links, Texte, Profil- &amp; Titelbild)</summary>
              <form method="post" action="/sso/linked/brand-sync" enctype="multipart/form-data" style="display:grid;gap:9px;margin-top:12px">
                <input type="hidden" name="next" value="{next_esc}">
                <input type="hidden" name="channel_ids" value="{ch_ids}">
                <input type="hidden" name="artist_ids" value="{art_ids}">
                <input type="hidden" name="fanpage_ids" value="{fp_ids}">
                <label class="field"><b>Künstler- / Markenname</b><input type="text" name="display_name" maxlength="120" value="{html.escape(grp['display_name'] or '', quote=True)}"></label>
                <label class="field"><b>Social-Media-Links (eine URL pro Zeile – YouTube, TikTok, Instagram, Spotify, Website …)</b><textarea name="social_links" rows="3" maxlength="2000" placeholder="https://www.youtube.com/@...&#10;https://www.tiktok.com/@...&#10;https://www.instagram.com/...">{html.escape(prefill_web)}</textarea></label>
                <label class="field"><b>Kurze Bio</b><textarea name="short_bio" rows="2" maxlength="1000">{html.escape(prefill_bio[:1000])}</textarea></label>
                <label class="field"><b>Über mich</b><textarea name="about_me" rows="3" maxlength="4000">{html.escape(prefill_about[:4000])}</textarea></label>
                <label class="field"><b>Meine Geschichte</b><textarea name="my_story" rows="3" maxlength="8000">{html.escape(prefill_story[:8000])}</textarea></label>
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:9px">
                  <label class="field"><b>Profilbild / Logo (optional)</b><input type="file" name="avatar_image" accept="image/jpeg,image/png,image/webp,image/gif"></label>
                  <label class="field"><b>Titelbild / Banner (optional)</b><input type="file" name="cover_image" accept="image/jpeg,image/png,image/webp,image/gif"></label>
                </div>
                <div><button type="submit" class="{btn_cls}">🔄 Auf alle verknüpften Kanäle synchronisieren</button></div>
              </form>
            </details>"""

        handle_line = f'<div style="{muted_style}">@{html.escape(grp["handle"])}</div>' if grp["handle"] else ""
        cards_html_parts.append(f"""
        <article class="sal-linked-card" data-platforms="{' '.join(p_tags)}" style="{card_style}">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap">
            <div>
              <div style="font-weight:800;font-size:16px;color:{title_color}">{html.escape(grp['display_name'])}</div>
              {handle_line}
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">{"".join(badges)}</div>
          </div>
          <div style="display:grid;gap:8px">{sync_all_block}{"".join(detail_blocks)}</div>
        </article>""")

    if not cards_html_parts:
        cards_body = f'<p style="{muted_style}">Noch keine verknüpften Channels, Artists oder Fanpages gefunden.</p>'
    else:
        cards_body = f'<div class="sal-linked-grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px">{"".join(cards_html_parts)}</div>'

    return f"""
    <div id="{panel_uid}">
      <style>
        #{panel_uid} .sal-lf-bar {{ display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px; }}
        #{panel_uid} .sal-lf-pills {{ display:flex;gap:6px;flex-wrap:wrap; }}
        #{panel_uid} .sal-lf-btn {{
          padding:6px 12px;border-radius:999px;font-size:12.5px;font-weight:700;cursor:pointer;
          min-height:36px;border:1px solid {filter_border};background:{filter_bg};color:{filter_fg};
          transition:background 0.15s ease,border-color 0.15s ease,color 0.15s ease;
        }}
        #{panel_uid} .sal-lf-btn.is-active {{ background:{filter_active_bg};border-color:{filter_active_bg};color:{filter_active_fg}; }}
        @media (max-width: 780px) {{
          #{panel_uid} .sal-linked-grid {{ grid-template-columns: 1fr !important; }}
          #{panel_uid} .sal-lf-btn {{ min-height: 40px; }}
        }}
      </style>
      <div class="sal-lf-bar">
        <div style="{muted_style};font-weight:600">
          <strong style="color:{title_color}">{len(groups)}</strong> gemeinsame Marken/Accounts ·
          📺 <strong>{len(channels)}</strong> Videos ·
          🎵 <strong>{len(artists)}</strong> Music ·
          🌐 <strong>{len(fanpages)}</strong> Social
        </div>
        <div class="sal-lf-pills" role="group" aria-label="Plattform-Filter">
          <button type="button" class="sal-lf-btn is-active" data-lf="all">Alle ({len(groups)})</button>
          <button type="button" class="sal-lf-btn" data-lf="video">📺 Videos ({len(channels)})</button>
          <button type="button" class="sal-lf-btn" data-lf="music">🎵 Music ({len(artists)})</button>
          <button type="button" class="sal-lf-btn" data-lf="social">🌐 Social ({len(fanpages)})</button>
        </div>
      </div>
      {err_html}
      {cards_body}
      <script>
      (() => {{
        const root = document.getElementById('{panel_uid}');
        if (!root) return;
        const btns = root.querySelectorAll('[data-lf]');
        const cards = root.querySelectorAll('.sal-linked-card');
        btns.forEach(btn => {{
          btn.addEventListener('click', () => {{
            const f = btn.getAttribute('data-lf') || 'all';
            btns.forEach(b => b.classList.toggle('is-active', b === btn));
            cards.forEach(card => {{
              const plats = (card.getAttribute('data-platforms') || '').split(/\\s+/);
              card.style.display = (f === 'all' || plats.includes(f)) ? '' : 'none';
            }});
          }});
        }});
      }})();
      </script>
    </div>
    """


SSO_STYLE = """
<style>
  :root {
    --bg: #070b14;
    --bg-grad: radial-gradient(circle at 18% 12%, #1e3a8a55, transparent 42%),
               radial-gradient(circle at 82% 85%, #4f46e544, transparent 46%),
               #070b14;
    --card: rgba(15, 23, 42, 0.90);
    --card-border: rgba(148, 163, 184, 0.18);
    --text: #f8fafc;
    --muted: #94a3b8;
    --accent: #3b82f6;
    --accent-hover: #2563eb;
    --ok-bg: rgba(22, 163, 74, 0.16);
    --ok-border: rgba(34, 197, 94, 0.45);
    --err-bg: rgba(239, 68, 68, 0.16);
    --err-border: rgba(239, 68, 68, 0.45);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; display: flex; flex-direction: column;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg-grad); color: var(--text); line-height: 1.5;
  }
  a { color: #93c5fd; text-decoration: none; }
  a:hover { text-decoration: underline; }
  .sso-main { flex: 1; }
  .sso-shell { max-width: 1120px; margin: 0 auto; padding: 26px 20px 44px; }
  .sso-login-wrap { flex: 1; display: flex; align-items: center; justify-content: center; padding: 28px 18px; }
  .sso-card {
    background: var(--card); border: 1px solid var(--card-border); border-radius: 16px;
    padding: 26px; backdrop-filter: blur(14px); box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
  }
  .sso-login-card { width: 100%; max-width: 460px; padding: 34px 30px; }
  .brand-row { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; }
  .brand-badge {
    width: 44px; height: 44px; border-radius: 12px;
    background: linear-gradient(135deg, #2563eb, #6366f1);
    display: inline-flex; align-items: center; justify-content: center;
    font-weight: 800; font-size: 16px; color: #fff; letter-spacing: 0.5px; flex: none;
  }
  .brand-logo { max-height: 46px; max-width: 180px; object-fit: contain; border-radius: 8px; }
  .brand-title { font-size: 21px; font-weight: 700; margin: 0; }
  .muted { color: var(--muted); font-size: 13.5px; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px;
    font-size: 12px; font-weight: 600; background: rgba(59, 130, 246, 0.18);
    color: #bfdbfe; border: 1px solid rgba(59, 130, 246, 0.35);
  }
  .pill-ok { background: var(--ok-bg); border-color: var(--ok-border); color: #bbf7d0; }
  .notice {
    padding: 12px 14px; border-radius: 10px; margin: 14px 0; font-size: 14px;
    background: var(--ok-bg); border: 1px solid var(--ok-border); color: #dcfce7;
  }
  .notice.error { background: var(--err-bg); border-color: var(--err-border); color: #fee2e2; }
  form.stack { display: flex; flex-direction: column; gap: 13px; }
  label.field { display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: #cbd5e1; font-weight: 600; }
  label.check { display: flex; align-items: center; gap: 9px; font-size: 13.5px; color: #e2e8f0; cursor: pointer; }
  input[type="text"], input[type="email"], input[type="password"], input[type="number"], input[type="file"], select, textarea {
    width: 100%; padding: 10px 12px; border-radius: 10px;
    border: 1px solid rgba(148, 163, 184, 0.28);
    background: rgba(2, 6, 23, 0.68); color: #f8fafc; font-size: 14px; font-family: inherit;
  }
  textarea { min-height: 92px; resize: vertical; }
  input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.25); }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 8px;
    padding: 10px 16px; border-radius: 10px; border: 0; cursor: pointer;
    background: var(--accent); color: #fff; font-weight: 600; font-size: 14px;
    transition: background 0.15s ease;
  }
  .btn:hover { background: var(--accent-hover); text-decoration: none; }
  .btn-secondary {
    background: rgba(148, 163, 184, 0.14); color: #e2e8f0;
    border: 1px solid rgba(148, 163, 184, 0.26);
  }
  .btn-secondary:hover { background: rgba(148, 163, 184, 0.24); }
  .btn-danger { background: rgba(239, 68, 68, 0.18); color: #fecaca; border: 1px solid rgba(239, 68, 68, 0.35); }
  .btn-danger:hover { background: rgba(239, 68, 68, 0.32); }
  .social-stack { display: grid; grid-template-columns: 1fr; gap: 9px; margin-top: 16px; }
  .social-btn {
    display: flex; align-items: center; justify-content: center; gap: 10px;
    padding: 10px 14px; border-radius: 10px; font-weight: 600; font-size: 14px;
    border: 1px solid transparent; cursor: pointer; text-decoration: none;
  }
  .social-btn:hover { filter: brightness(1.06); text-decoration: none; }
  .cover-banner {
    height: 170px; border-radius: 16px; overflow: hidden; margin-bottom: -44px; position: relative;
    background: linear-gradient(135deg, #1d4ed8, #4f46e5, #0f172a);
    border: 1px solid var(--card-border);
  }
  .cover-banner img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .topbar {
    display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between;
    gap: 16px; margin-bottom: 22px; padding: 0 12px; position: relative; z-index: 2;
  }
  .user-chip { display: flex; align-items: flex-end; gap: 14px; }
  .avatar-lg {
    width: 78px; height: 78px; border-radius: 50%; object-fit: cover;
    background: #1e293b; border: 3px solid #0b1120; box-shadow: 0 8px 24px rgba(0,0,0,0.45);
    display: inline-flex; align-items: center; justify-content: center; font-size: 32px; flex: none;
  }
  .grid-apps { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 13px; margin-top: 14px; }
  .app-tile {
    display: flex; flex-direction: column; gap: 6px; padding: 16px;
    border-radius: 14px; background: rgba(30, 41, 59, 0.6);
    border: 1px solid rgba(148, 163, 184, 0.16); color: var(--text);
    transition: transform 0.15s ease, border-color 0.15s ease, background 0.15s ease;
  }
  .app-tile:hover { transform: translateY(-2px); text-decoration: none; border-color: rgba(96, 165, 250, 0.55); background: rgba(30, 41, 59, 0.9); }
  .app-head { display: flex; align-items: center; justify-content: space-between; }
  .app-icon { font-size: 21px; }
  .app-title { font-weight: 700; font-size: 15px; }
  .app-desc { font-size: 12.5px; color: var(--muted); }
  .grid-two { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; margin-top: 20px; }
  .row-two { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .social-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding: 11px 13px; border-radius: 12px; background: rgba(2, 6, 23, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.16);
  }
  .sso-footer {
    border-top: 1px solid rgba(148, 163, 184, 0.14); padding: 18px 20px;
    text-align: center; font-size: 13px; color: var(--muted);
    display: flex; flex-wrap: wrap; justify-content: center; gap: 16px;
  }
  h2 { margin: 0 0 6px; font-size: 18px; }
  h3 { margin: 0 0 6px; font-size: 15.5px; }
  hr.sep { border: 0; border-top: 1px solid var(--card-border); margin: 20px 0; }
  .topbar-actions { display: flex; gap: 8px; flex-wrap: wrap; }
  .sso-tabbar {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    margin: 0 0 18px; padding: 8px; border-radius: 14px;
    background: rgba(15, 23, 42, 0.82); border: 1px solid var(--card-border);
    backdrop-filter: blur(12px);
  }
  .sso-tab-btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 7px;
    padding: 9px 15px; border-radius: 10px; border: 1px solid transparent;
    background: transparent; color: #cbd5e1; font-weight: 600; font-size: 13.5px;
    cursor: pointer; white-space: nowrap; transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
    font-family: inherit;
  }
  .sso-tab-btn:hover { background: rgba(148, 163, 184, 0.14); color: #f8fafc; }
  .sso-tab-btn.is-active {
    background: linear-gradient(135deg, #2563eb, #4f46e5); color: #ffffff;
    border-color: rgba(96, 165, 250, 0.5); box-shadow: 0 4px 14px rgba(37, 99, 235, 0.35);
  }
  .sso-tab-panel { display: none; }
  .sso-tab-panel.is-active { display: block; }
  .sso-mobile-menu-btn {
    display: none; position: fixed; top: 12px; left: 12px; z-index: 1100;
    align-items: center; justify-content: center;
    min-width: 44px; min-height: 44px; padding: 0 12px; border-radius: 12px;
    border: 1px solid rgba(148, 163, 184, 0.32);
    background: rgba(15, 23, 42, 0.90); color: #f8fafc;
    font-size: 20px; font-weight: 700; cursor: pointer;
    backdrop-filter: blur(12px); box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45);
  }
  .sso-mobile-backdrop {
    display: none; position: fixed; inset: 0; z-index: 1150;
    background: rgba(2, 6, 23, 0.68); backdrop-filter: blur(4px);
  }
  .sso-mobile-backdrop.is-open { display: block; }
  .sso-mobile-drawer {
    position: fixed; top: 0; left: 0; bottom: 0; width: 290px; max-width: 84vw; z-index: 1200;
    background: #0b1222; border-right: 1px solid rgba(148, 163, 184, 0.22);
    box-shadow: 12px 0 40px rgba(0, 0, 0, 0.55);
    transform: translateX(-105%); transition: transform 0.22s ease;
    display: flex; flex-direction: column; padding: 16px; gap: 8px; overflow-y: auto;
  }
  .sso-mobile-drawer.is-open { transform: translateX(0); }
  .sso-drawer-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding-bottom: 12px; margin-bottom: 4px; border-bottom: 1px solid rgba(148, 163, 184, 0.18);
  }
  .sso-drawer-close {
    min-width: 40px; min-height: 40px; border-radius: 10px; border: 1px solid rgba(148, 163, 184, 0.25);
    background: rgba(30, 41, 59, 0.7); color: #f8fafc; font-size: 16px; cursor: pointer;
  }
  .sso-drawer-section {
    font-size: 11px; font-weight: 800; letter-spacing: 0.06em; text-transform: uppercase;
    color: var(--muted); padding: 8px 6px 2px;
  }
  .sso-drawer-item {
    display: flex; align-items: center; gap: 10px; width: 100%; text-align: left;
    min-height: 44px; padding: 10px 12px; border-radius: 10px;
    border: 1px solid transparent; background: transparent; color: #e2e8f0;
    font-size: 14px; font-weight: 600; cursor: pointer; text-decoration: none; font-family: inherit;
  }
  .sso-drawer-item:hover { background: rgba(148, 163, 184, 0.14); text-decoration: none; }
  .sso-drawer-item.is-active {
    background: linear-gradient(135deg, #2563eb, #4f46e5); color: #ffffff;
    border-color: rgba(96, 165, 250, 0.45);
  }
  .sso-drawer-item.is-danger { color: #fecaca; }
  .sso-drawer-item.is-danger:hover { background: rgba(239, 68, 68, 0.18); }
  @media (max-width: 780px) {
    .grid-two, .row-two { grid-template-columns: 1fr; }
    .sso-shell { padding: 14px 12px 32px; }
    .sso-card { padding: 16px; border-radius: 14px; }
    .cover-banner { height: 126px; margin-bottom: -36px; border-radius: 14px; }
    .topbar { margin-bottom: 14px; padding: 0 4px; gap: 10px; }
    .topbar.topbar-plain { padding-left: 52px; }
    .avatar-lg { width: 62px; height: 62px; font-size: 26px; }
    .topbar-actions { display: none !important; }
    .sso-mobile-menu-btn { display: inline-flex; }
    .sso-tabbar {
      flex-wrap: nowrap; overflow-x: auto; -webkit-overflow-scrolling: touch;
      scrollbar-width: none; padding: 6px; gap: 6px; margin-bottom: 14px;
    }
    .sso-tabbar::-webkit-scrollbar { display: none; }
    .sso-tab-btn { flex: 0 0 auto; min-height: 44px; padding: 8px 13px; font-size: 13px; }
    .btn, .social-btn { min-height: 44px; }
    input[type="text"], input[type="email"], input[type="password"], input[type="number"], input[type="file"], select, textarea {
      font-size: 16px;
    }
    .grid-apps { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
    .app-tile { padding: 12px; border-radius: 12px; gap: 4px; min-width: 0; }
    .app-icon { font-size: 19px; }
    .app-title { font-size: 13.5px; word-break: break-word; }
    .app-desc { font-size: 11.5px; line-height: 1.35; }
    #ssoWebmailGrid { grid-template-columns: 1fr !important; }
  }
  @media (max-width: 480px) {
    .sso-shell { padding: 10px 10px 28px; }
    .sso-card { padding: 14px; }
    .sso-login-card { padding: 24px 18px; }
    .grid-apps { gap: 8px; }
    .app-tile { padding: 10px; }
  }
</style>
"""


def _sso_tabs_and_drawer_js(valid_tabs: tuple, default_tab: str) -> str:
    tabs_js = "[" + ",".join(f"'{t}'" for t in valid_tabs) + "]"
    return f"""
<script>
(() => {{
  const validTabs = new Set({tabs_js});
  const defaultTab = '{default_tab}';
  const tabBtns = document.querySelectorAll('[data-sso-tab]');
  const panels = document.querySelectorAll('[data-sso-panel]');
  const drawer = document.getElementById('ssoMobileDrawer');
  const backdrop = document.getElementById('ssoMobileBackdrop');
  const menuBtn = document.getElementById('ssoMobileMenuBtn');
  const closeBtn = document.getElementById('ssoDrawerCloseBtn');

  function setDrawer(open) {{
    if (!drawer || !backdrop) return;
    drawer.classList.toggle('is-open', open);
    backdrop.classList.toggle('is-open', open);
    drawer.setAttribute('aria-hidden', open ? 'false' : 'true');
    if (menuBtn) menuBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    document.body.style.overflow = open ? 'hidden' : '';
  }}

  function activateTab(tabKey, pushUrl) {{
    const key = validTabs.has(tabKey) ? tabKey : defaultTab;
    tabBtns.forEach(btn => {{
      const isAct = btn.getAttribute('data-sso-tab') === key;
      btn.classList.toggle('is-active', isAct);
      if (btn.getAttribute('role') === 'tab') btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
    }});
    panels.forEach(panel => {{
      panel.classList.toggle('is-active', panel.getAttribute('data-sso-panel') === key);
    }});
    if (pushUrl && window.history && window.history.replaceState) {{
      try {{
        const u = new URL(window.location.href);
        u.searchParams.set('tab', key);
        if (u.hash && u.hash.startsWith('#tab-')) u.hash = '';
        window.history.replaceState(null, '', u.pathname + u.search + u.hash);
      }} catch (_) {{}}
    }}
  }}

  tabBtns.forEach(btn => {{
    btn.addEventListener('click', () => {{
      const key = btn.getAttribute('data-sso-tab');
      activateTab(key, true);
      setDrawer(false);
    }});
  }});

  if (menuBtn) menuBtn.addEventListener('click', () => setDrawer(!drawer.classList.contains('is-open')));
  if (closeBtn) closeBtn.addEventListener('click', () => setDrawer(false));
  if (backdrop) backdrop.addEventListener('click', () => setDrawer(false));
  document.addEventListener('keydown', ev => {{
    if (ev.key === 'Escape') setDrawer(false);
  }});

  const params = new URLSearchParams(window.location.search);
  const hashTab = (window.location.hash || '').startsWith('#tab-') ? window.location.hash.slice(5) : '';
  const initial = params.get('tab') || hashTab || defaultTab;
  activateTab(initial, false);
}})();
</script>
"""


def install_sso_portal(
    app,
    get_db,
    User,
    Setting,
    get_current_user: Callable,
    verify_pw: Callable,
    hash_pw: Callable,
    set_session_cookie: Callable,
    delete_session_cookie: Callable,
    valid_sso_return_path: Callable,
    platform_primary_domains: Callable,
    render_social_login: Callable,
    profile_images_dir: str,
    max_profile_image_bytes: int,
    secret_salt: str,
):
    def _post_login_target(request: Request, return_to: str) -> str:
        if return_to and valid_sso_return_path(return_to):
            return return_to
        return "/" if is_sso_host(request) else "/sso"

    def _sso_home_path(request: Request) -> str:
        return "/" if is_sso_host(request) else "/sso"

    def _social_helpers() -> dict:
        return getattr(app.state, "sal_social_helpers", None) or {}

    def _logo_url(cfg: dict, absolute: bool = False) -> str:
        if not cfg.get("logo_filename"):
            return ""
        base = sso_origin() if absolute else ""
        return f"{base}/sso/logo?v={urllib.parse.quote(cfg['logo_filename'])}"

    def _brand_header_html(cfg: dict) -> str:
        title = html.escape(cfg.get("login_headline") or cfg.get("site_title") or "SAL Account")
        sub = html.escape(cfg.get("login_subtitle") or "Ein Login für alle SAL Plattformen")
        if cfg.get("logo_filename"):
            icon = f'<img class="brand-logo" src="{html.escape(_logo_url(cfg), quote=True)}" alt="{title}">'
        else:
            icon = '<span class="brand-badge">SAL</span>'
        return f'<div class="brand-row">{icon}<div><h1 class="brand-title">{title}</h1><div class="muted">{sub}</div></div></div>'

    def _footer_html(cfg: dict) -> str:
        site = html.escape(cfg.get("site_title") or "SAL Account")
        return (
            f'<footer class="sso-footer">'
            f'<span>© {site}</span>'
            f'<a href="/sso/legal/agb">AGB</a>'
            f'<a href="/sso/legal/datenschutz">Datenschutz</a>'
            f'<a href="/sso/legal/impressum">Impressum</a>'
            f'</footer>'
        )

    def _render_sso_social_buttons(db, return_to: str) -> str:
        helpers = _social_helpers()
        ready_fn = helpers.get("ready")
        if not ready_fn:
            return render_social_login(db, return_to) or ""
        btns = []
        for provider in SSO_SOCIAL_ORDER:
            if not ready_fn(db, provider):
                continue
            meta = SOCIAL_PROVIDERS[provider]
            href = f"/auth/social/{provider}/start?{urllib.parse.urlencode({'return_to': return_to})}"
            btns.append(
                f'<a class="social-btn" href="{html.escape(href, quote=True)}" '
                f'style="background:{meta["bg"]};color:{meta["fg"]};border-color:{meta["border"]}">'
                f'<span>{html.escape(meta["icon"])}</span><span>{html.escape(meta["label"])}</span></a>'
            )
        if not btns:
            return ""
        return '<div class="social-stack">' + "".join(btns) + "</div>"

    def _render_sso_social_link_panel(request: Request, db, user) -> str:
        helpers = _social_helpers()
        ready_fn = helpers.get("ready")
        id_fn = helpers.get("identities")
        csrf_fn = helpers.get("csrf_token")
        if not (ready_fn and id_fn and csrf_fn):
            return '<p class="muted">Social-Login-Modul ist nicht aktiv.</p>'
        identities = id_fn(db, user.id)
        csrf_val = html.escape(csrf_fn(request), quote=True)
        next_val = html.escape("/sso?tab=security", quote=True)
        rows = []
        for provider in SSO_SOCIAL_ORDER:
            meta = SOCIAL_PROVIDERS[provider]
            ident = identities.get(provider)
            enabled = bool(ready_fn(db, provider))
            if not ident and not enabled:
                continue
            badge = f'<span class="pill pill-ok">✓ Verknüpft{(" · " + html.escape(ident.label)) if ident.label else ""}</span>' if ident else '<span class="muted">Nicht verknüpft</span>'
            if ident:
                action_form = (
                    f'<form method="post" action="/auth/social/{provider}/unlink" style="margin:0">'
                    f'<input type="hidden" name="csrf" value="{csrf_val}">'
                    f'<input type="hidden" name="next" value="{next_val}">'
                    f'<button class="btn btn-danger" type="submit" style="padding:7px 12px;font-size:12.5px">Trennen</button></form>'
                )
            else:
                action_form = (
                    f'<form method="post" action="/auth/social/{provider}/link" style="margin:0">'
                    f'<input type="hidden" name="csrf" value="{csrf_val}">'
                    f'<input type="hidden" name="next" value="{next_val}">'
                    f'<button class="social-btn" type="submit" style="padding:7px 12px;font-size:12.5px;background:{meta["bg"]};color:{meta["fg"]};border-color:{meta["border"]}">'
                    f'{html.escape(meta["icon"])} Mit {html.escape(meta["name"])} verknüpfen</button></form>'
                )
            rows.append(
                f'<div class="social-row"><div><strong>{html.escape(meta["name"])}</strong><div>{badge}</div></div>{action_form}</div>'
            )
        if not rows:
            return '<p class="muted">Noch keine Social-Login-Anbieter (Google, YouTube, Amazon, Facebook, PayPal) aktiviert.</p>'
        return '<div style="display:grid;gap:10px">' + "".join(rows) + "</div>"

    def _issue_token(purpose: str, user, ttl_seconds: int) -> str:
        pw_fp = hashlib.sha256((user.password_hash or "").encode("utf-8")).hexdigest()[:16]
        return jwt.encode(
            {
                "sub": str(user.id),
                "purpose": purpose,
                "fp": pw_fp,
                "iss": "sal-sso",
                "iat": int(time.time()),
                "exp": int(time.time()) + ttl_seconds,
            },
            secret_salt,
            algorithm="HS256",
        )

    def _verify_token(purpose: str, token: str, db):
        try:
            claims = jwt.decode(
                token,
                secret_salt,
                algorithms=["HS256"],
                issuer="sal-sso",
                options={"require": ["sub", "purpose", "fp", "exp", "iat"]},
            )
        except Exception:
            return None
        if claims.get("purpose") != purpose:
            return None
        user = db.get(User, int(claims["sub"]))
        if not user:
            return None
        pw_fp = hashlib.sha256((user.password_hash or "").encode("utf-8")).hexdigest()[:16]
        if not hmac.compare_digest(pw_fp, str(claims.get("fp") or "")):
            return None
        return user

    def _save_uploaded_image(raw_data: bytes, filename: str, prefix: str, previous: str = "") -> str:
        ext = os.path.splitext(filename or "")[1].lower()
        signatures = {
            ".jpg": lambda d: d.startswith(b"\xff\xd8\xff"),
            ".jpeg": lambda d: d.startswith(b"\xff\xd8\xff"),
            ".png": lambda d: d.startswith(b"\x89PNG\r\n\x1a\n"),
            ".gif": lambda d: d.startswith((b"GIF87a", b"GIF89a")),
            ".webp": lambda d: d.startswith(b"RIFF") and d[8:12] == b"WEBP",
        }
        if ext not in signatures:
            raise ValueError("Erlaubt sind JPG, PNG, GIF und WEBP.")
        if len(raw_data) > max_profile_image_bytes:
            raise ValueError("Die Bilddatei darf höchstens 4 MB groß sein.")
        if not signatures[ext](raw_data):
            raise ValueError("Die Datei passt nicht zum ausgewählten Bildformat.")
        os.makedirs(profile_images_dir, exist_ok=True)
        out_name = f"{prefix}_{secrets.token_hex(16)}{ext}"
        with open(os.path.join(profile_images_dir, out_name), "wb") as f:
            f.write(raw_data)
        if previous:
            old_path = os.path.join(profile_images_dir, os.path.basename(previous))
            if os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        return out_name

    def render_sso_page(request: Request, db, return_to: str = "", msg: str = "", err: str = "", tab: str = "") -> HTMLResponse:
        cfg = load_sso_config(db, Setting)
        user = get_current_user(request, db)
        safe_return = return_to if valid_sso_return_path(return_to) else ""

        if user and safe_return:
            return RedirectResponse(
                safe_return,
                status_code=303,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )

        site_title = cfg.get("site_title") or "SAL Account"
        if not user:
            target_label = _describe_return_target(safe_return)
            target_badge = f'<div style="margin:10px 0 14px"><span class="pill">Weiter zu: {html.escape(target_label)}</span></div>' if target_label else ""
            notice_html = ""
            if err:
                notice_html = f'<div class="notice error" role="alert">{html.escape(err)}</div>'
            elif msg:
                notice_html = f'<div class="notice" role="status">{html.escape(msg)}</div>'
            social_html = _render_sso_social_buttons(db, safe_return)
            reg_link = '<a href="/sso/register">Neues Konto registrieren</a>' if cfg.get("allow_registration") else ""
            aux_links = (
                f'<div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:14px;font-size:13.5px">'
                f'<a href="/sso/forgot-password">Passwort vergessen?</a>{reg_link}</div>'
            )
            page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(site_title)} · Login</title>{SSO_STYLE}</head>
<body>
  <div class="sso-login-wrap">
    <main class="sso-card sso-login-card">
      {_brand_header_html(cfg)}
      {target_badge}
      {notice_html}
      <form class="stack" method="post" action="/sso/login">
        <input type="hidden" name="return_to" value="{html.escape(safe_return, quote=True)}">
        <label class="field">Benutzername oder E-Mail
          <input type="text" name="username" autocomplete="username" required autofocus placeholder="benutzername oder name@sal-sys.de">
        </label>
        <label class="field">Passwort
          <input type="password" name="password" autocomplete="current-password" required>
        </label>
        <button class="btn" type="submit">🔐 Anmelden</button>
      </form>
      {aux_links}
      {social_html}
      <p class="muted" style="margin:18px 0 0;text-align:center;font-size:12.5px">
        {html.escape(cfg.get("login_footer_note") or "")}
      </p>
    </main>
  </div>
  {_footer_html(cfg)}
</body></html>"""
            return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"})

        primary = platform_primary_domains(db)
        conn_statuses = fetch_platform_connection_statuses(db, user, secret_salt)
        conn_statuses.setdefault("artist", {"connected": True, "label": "✅ Studio aktiv & verbunden"})
        card_parts = []
        for c in _platform_cards(primary, user.role):
            st = conn_statuses.get(c.get("key", ""), {"connected": False, "label": "○ Status unbekannt"})
            st_color = "#34d399" if st.get("connected") else "#fbbf24"
            st_bg = "rgba(16,185,129,0.14)" if st.get("connected") else "rgba(245,158,11,0.14)"
            st_border = "rgba(16,185,129,0.35)" if st.get("connected") else "rgba(245,158,11,0.35)"
            card_parts.append(
                f'<a class="app-tile" href="{html.escape(c["url"], quote=True)}">'
                f'<div class="app-head"><span class="app-icon">{c["icon"]}</span><span class="pill">{html.escape(c["badge"])}</span></div>'
                f'<div class="app-title">{html.escape(c["name"])}</div>'
                f'<div class="app-desc">{html.escape(c["desc"])}</div>'
                f'<div style="margin-top:10px;display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;font-size:11.5px;font-weight:700;color:{st_color};background:{st_bg};border:1px solid {st_border}">{html.escape(str(st.get("label") or ""))}</div>'
                f'</a>'
            )
        cards_html = "".join(card_parts)
        display = user.display_name or user.username
        avatar_html = (
            f'<img class="avatar-lg" src="/profile-images/{urllib.parse.quote(user.profile_image)}" alt="Profilbild">'
            if user.profile_image
            else '<span class="avatar-lg" aria-hidden="true">👤</span>'
        )
        cover_img = getattr(user, "cover_image", None)
        cover_html = (
            f'<div class="cover-banner"><img src="/profile-images/{urllib.parse.quote(cover_img)}" alt="Titelbild"></div>'
            if cover_img
            else '<div class="cover-banner"></div>'
        )
        notice_html = ""
        if err:
            notice_html = f'<div class="notice error" role="alert">{html.escape(err)}</div>'
        elif msg:
            notice_html = f'<div class="notice" role="status">{html.escape(msg)}</div>'
        admin_btn = '<a class="btn" href="/sso/admin">🛠️ SSO Admin</a>' if _is_sso_admin(user) else ""
        social_link_panel = _render_sso_social_link_panel(request, db, user)
        sso_home = _sso_home_path(request)
        next_platforms = html.escape(f"{sso_home}?tab=platforms", quote=True)
        next_profile = html.escape(f"{sso_home}?tab=profile", quote=True)
        next_linked = f"{sso_home}?tab=linked"
        next_security = html.escape(f"{sso_home}?tab=security", quote=True)
        linked_panel_html = render_linked_entities_panel(user, secret_salt, next_url=next_linked, dark_mode=True)

        valid_tabs = ("platforms", "profile", "linked", "security")
        raw_tab = (tab or request.query_params.get("tab") or "").strip().lower()
        active_tab = raw_tab if raw_tab in valid_tabs else "platforms"
        tab_defs = [
            ("platforms", "🌐 Plattformen"),
            ("profile", "👤 Profil & Medien"),
            ("linked", "🔗 Verknüpfte Accounts"),
            ("security", "🔐 Sicherheit & Logins"),
        ]
        tabbar_btns = "".join(
            f'<button type="button" role="tab" class="sso-tab-btn {"is-active" if active_tab == tk else ""}" '
            f'data-sso-tab="{tk}" aria-selected="{"true" if active_tab == tk else "false"}">{tl}</button>'
            for tk, tl in tab_defs
        )
        drawer_tab_btns = "".join(
            f'<button type="button" class="sso-drawer-item {"is-active" if active_tab == tk else ""}" '
            f'data-sso-tab="{tk}">{tl}</button>'
            for tk, tl in tab_defs
        )
        drawer_admin_link = '<a class="sso-drawer-item" href="/sso/admin">🛠️ SSO Admin</a>' if _is_sso_admin(user) else ""
        backend_href = html.escape(backend_origin() + "/agency", quote=True)

        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(site_title)} · {html.escape(display)}</title>{SSO_STYLE}</head>
<body>
  <button type="button" id="ssoMobileMenuBtn" class="sso-mobile-menu-btn" aria-label="Menü öffnen" aria-expanded="false" aria-controls="ssoMobileDrawer">☰</button>
  <div id="ssoMobileBackdrop" class="sso-mobile-backdrop" aria-hidden="true"></div>
  <aside id="ssoMobileDrawer" class="sso-mobile-drawer" aria-hidden="true" aria-label="Navigation">
    <div class="sso-drawer-head">
      <div style="min-width:0">
        <div style="font-weight:800;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{html.escape(display)}</div>
        <div class="muted" style="font-size:12px">@{html.escape(user.username)}</div>
      </div>
      <button type="button" id="ssoDrawerCloseBtn" class="sso-drawer-close" aria-label="Menü schließen">✕</button>
    </div>
    <div class="sso-drawer-section">Dashboard</div>
    {drawer_tab_btns}
    <div class="sso-drawer-section">Schnellzugriff</div>
    {drawer_admin_link}
    <a class="sso-drawer-item" href="{backend_href}">🏢 Backend</a>
    <a class="sso-drawer-item is-danger" href="/sso/logout">🚪 Abmelden</a>
  </aside>

  <div class="sso-main">
    <div class="sso-shell">
      {cover_html}
      <header class="topbar">
        <div class="user-chip">
          {avatar_html}
          <div style="padding-bottom:4px">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <strong style="font-size:21px">{html.escape(display)}</strong>
              <span class="pill">{html.escape(user.role)}</span>
            </div>
            <div class="muted">@{html.escape(user.username)}{(' · ' + html.escape(user.email)) if user.email else ''}</div>
          </div>
        </div>
        <div class="topbar-actions">
          {admin_btn}
          <a class="btn btn-secondary" href="{backend_href}">🏢 Backend</a>
          <a class="btn btn-danger" href="/sso/logout">Abmelden</a>
        </div>
      </header>

      <nav class="sso-tabbar" role="tablist" aria-label="SSO Dashboard Bereiche">
        {tabbar_btns}
      </nav>

      {notice_html}

      <div class="sso-tab-panel {"is-active" if active_tab == "platforms" else ""}" data-sso-panel="platforms" role="tabpanel">
        <section class="sso-card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
            <div>
              <h2>Deine SAL Plattformen</h2>
              <div class="muted">Du bist zentral angemeldet – ein Klick öffnet jede Plattform direkt mit deinem SAL Account.</div>
            </div>
            <form method="post" action="/sso/profile/sync" style="margin:0">
              <input type="hidden" name="next" value="{next_platforms}">
              <button class="btn" type="submit">🔄 Profil auf alle Plattformen synchronisieren</button>
            </form>
          </div>
          <div class="grid-apps">{cards_html}</div>
        </section>
        {_render_sso_app_downloads_section()}
      </div>

      <div class="sso-tab-panel {"is-active" if active_tab == "profile" else ""}" data-sso-panel="profile" role="tabpanel">
        <div class="grid-two" style="margin-top:0">
          <section class="sso-card">
            <h2>Profil &amp; Biografie</h2>
            <div class="muted" style="margin-bottom:16px">Wird zentral gespeichert und kann auf alle SAL Plattformen synchronisiert werden.</div>
            <form class="stack" method="post" action="/sso/profile/update">
              <input type="hidden" name="next" value="{next_profile}">
              <label class="field">Anzeigename
                <input type="text" name="display_name" maxlength="80" value="{html.escape(user.display_name or '', quote=True)}" placeholder="{html.escape(user.username, quote=True)}">
              </label>
              <div class="row-two">
                <label class="field">Vorname
                  <input type="text" name="first_name" maxlength="100" value="{html.escape(user.first_name or '', quote=True)}">
                </label>
                <label class="field">Nachname
                  <input type="text" name="last_name" maxlength="100" value="{html.escape(user.last_name or '', quote=True)}">
                </label>
              </div>
              <label class="field">E-Mail-Adresse
                <input type="email" name="email" maxlength="320" value="{html.escape(user.email or '', quote=True)}" placeholder="name@sal-sys.de">
              </label>
              <label class="field">Kurzbeschreibung / Text über mich (max. 280 Zeichen)
                <input type="text" name="short_bio" maxlength="280" value="{html.escape(getattr(user, 'short_bio', None) or '', quote=True)}" placeholder="Kurzer Satz über dich …">
              </label>
              <label class="field">Beschreibung über mich
                <textarea name="about_me" maxlength="4000" placeholder="Ausführliche Beschreibung über dich …">{html.escape(getattr(user, 'about_me', None) or '')}</textarea>
              </label>
              <label class="field">Meine Geschichte
                <textarea name="my_story" maxlength="8000" placeholder="Deine Geschichte, Werdegang oder Projekte …">{html.escape(getattr(user, 'my_story', None) or '')}</textarea>
              </label>
              <label class="field">Social-Media-Links (eine URL pro Zeile)
                <textarea name="social_links" rows="3" maxlength="2000" placeholder="https://www.youtube.com/@...&#10;https://www.tiktok.com/@...">{html.escape((db.query(Setting).filter_by(key=f"user_social_links:{int(user.id)}").first().value) if db.query(Setting).filter_by(key=f"user_social_links:{int(user.id)}").first() else '')}</textarea>
              </label>
              <label class="check"><input type="checkbox" name="sync_now" value="1" checked> Direkt nach dem Speichern auf alle Plattformen synchronisieren</label>
              <button class="btn" type="submit">Profil speichern</button>
            </form>
          </section>

          <section class="sso-card">
            <h2>Profilbild &amp; Titelbild</h2>
            <div class="muted" style="margin-bottom:16px">Aktualisiere dein zentrales Profilbild und dein Titelbild für das SSO-Portal und synchronisierte Plattformen.</div>
            <div class="stack" style="gap:18px">
              <form class="stack" method="post" action="/sso/profile/avatar" enctype="multipart/form-data">
                <input type="hidden" name="next" value="{next_profile}">
                <label class="field">Profilbild (max. 4 MB)
                  <input type="file" name="profile_image" accept="image/jpeg,image/png,image/webp,image/gif" required>
                </label>
                <label class="check"><input type="checkbox" name="sync_now" value="1" checked> Direkt auf alle Plattformen synchronisieren</label>
                <button class="btn btn-secondary" type="submit">Profilbild speichern</button>
              </form>
              <hr class="sep" style="margin:4px 0">
              <form class="stack" method="post" action="/sso/profile/cover" enctype="multipart/form-data">
                <input type="hidden" name="next" value="{next_profile}">
                <label class="field">Titelbild / Banner (max. 4 MB)
                  <input type="file" name="cover_image" accept="image/jpeg,image/png,image/webp,image/gif" required>
                </label>
                <label class="check"><input type="checkbox" name="sync_now" value="1" checked> Direkt auf alle Plattformen synchronisieren</label>
                <button class="btn btn-secondary" type="submit">Titelbild speichern</button>
              </form>
            </div>
          </section>
        </div>
      </div>

      <div class="sso-tab-panel {"is-active" if active_tab == "linked" else ""}" data-sso-panel="linked" role="tabpanel">
        <section class="sso-card">
          <h2>🔗 Verknüpfte Accounts, Channels, Artists &amp; Fanpages</h2>
          <div class="muted" style="margin-bottom:14px">Zusammengehörige Marken &amp; Profile aus SAL Videos, SAL Music und SAL Social werden gemeinsam gruppiert angezeigt.</div>
          {linked_panel_html}
        </section>
      </div>

      <div class="sso-tab-panel {"is-active" if active_tab == "security" else ""}" data-sso-panel="security" role="tabpanel">
        <div class="grid-two" style="margin-top:0">
          <section class="sso-card">
            <h2>Social-Login verknüpfen</h2>
            <div class="muted" style="margin-bottom:14px">Verknüpfe dein SAL Konto nachträglich mit Google, YouTube, Amazon, Facebook oder PayPal.</div>
            {social_link_panel}
          </section>

          <section class="sso-card">
            <h2>Passwort &amp; Sicherheit</h2>
            <div class="muted" style="margin-bottom:14px">Ein neues Passwort gilt sofort für alle Plattformen.</div>
            <form class="stack" method="post" action="/sso/profile/password">
              <input type="hidden" name="next" value="{next_security}">
              <label class="field">Aktuelles Passwort
                <input type="password" name="current_password" autocomplete="current-password" required>
              </label>
              <label class="field">Neues Passwort (mind. 8 Zeichen)
                <input type="password" name="new_password" autocomplete="new-password" minlength="8" maxlength="72" required>
              </label>
              <label class="field">Neues Passwort bestätigen
                <input type="password" name="confirm_password" autocomplete="new-password" minlength="8" maxlength="72" required>
              </label>
              <button class="btn" type="submit">Passwort ändern</button>
            </form>
          </section>
        </div>
      </div>
    </div>
  </div>
  {_footer_html(cfg)}
  {_sso_tabs_and_drawer_js(valid_tabs, "platforms")}
</body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"})

    @app.get("/sso", response_class=HTMLResponse)
    @app.get("/sso/login", response_class=HTMLResponse)
    def sso_portal_view(request: Request, return_to: str = "", msg: str = "", err: str = "", tab: str = "", db=Depends(get_db)):
        return render_sso_page(request, db, return_to=return_to, msg=msg, err=err, tab=tab)

    @app.get("/sso/logo")
    def sso_logo_serve(db=Depends(get_db)):
        cfg = load_sso_config(db, Setting)
        fname = os.path.basename(cfg.get("logo_filename") or "")
        if not fname:
            raise HTTPException(404)
        fpath = os.path.join(profile_images_dir, fname)
        if not os.path.isfile(fpath):
            raise HTTPException(404)
        return FileResponse(fpath, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/sso/legal/{slug}", response_class=HTMLResponse)
    def sso_legal_page(slug: str, request: Request, db=Depends(get_db)):
        if slug not in LEGAL_PAGES:
            raise HTTPException(404)
        cfg = load_sso_config(db, Setting)
        title, key = LEGAL_PAGES[slug]
        raw_text = (cfg.get(key) or "").strip()
        body_html = (
            '<div style="white-space:pre-wrap;color:#e2e8f0;font-size:14.5px;line-height:1.7">' + html.escape(raw_text) + "</div>"
            if raw_text
            else '<p class="muted">Dieser Rechtstext wurde noch nicht im SSO-Adminbereich hinterlegt.</p>'
        )
        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} · {html.escape(cfg.get('site_title') or 'SAL Account')}</title>{SSO_STYLE}</head>
<body>
  <div class="sso-main"><div class="sso-shell" style="max-width:820px">
    <p><a href="{html.escape(_sso_home_path(request), quote=True)}">← Zurück</a></p>
    <article class="sso-card"><h1>{html.escape(title)}</h1>{body_html}</article>
  </div></div>
  {_footer_html(cfg)}
</body></html>"""
        return HTMLResponse(page)

    @app.post("/sso/login")
    def sso_login_submit(
        request: Request,
        username: str = Form(...),
        password: str = Form(...),
        return_to: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        ident = (username or "").strip()
        user = _find_user_by_login(db, User, ident)
        if user and verify_pw(password, user.password_hash):
            if getattr(user, "email_verified", True) is False:
                return RedirectResponse(
                    _sso_home_path(request) + "?" + urllib.parse.urlencode({"err": "Bitte bestätige zuerst deine E-Mail-Adresse über den Aktivierungslink."}),
                    status_code=303,
                )
            dest = _post_login_target(request, return_to)
            resp = RedirectResponse(dest, status_code=303, headers={"Cache-Control": "no-store"})
            set_session_cookie(resp, user, request)
            return resp
        params = {"err": "Benutzername oder Passwort ungültig."}
        if return_to and valid_sso_return_path(return_to):
            params["return_to"] = return_to
        return RedirectResponse(_sso_home_path(request) + "?" + urllib.parse.urlencode(params), status_code=303)

    @app.get("/sso/logout")
    @app.post("/sso/logout")
    def sso_logout(request: Request):
        resp = RedirectResponse(
            _sso_home_path(request) + "?" + urllib.parse.urlencode({"msg": "Erfolgreich abgemeldet."}),
            status_code=303,
            headers={"Cache-Control": "no-store"},
        )
        delete_session_cookie(resp, request)
        return resp

    # --- REGISTRIEREN & E-MAIL-AKTIVIERUNG ---
    @app.get("/sso/register", response_class=HTMLResponse)
    def sso_register_view(request: Request, msg: str = "", err: str = "", db=Depends(get_db)):
        cfg = load_sso_config(db, Setting)
        if get_current_user(request, db):
            return RedirectResponse(_sso_home_path(request), status_code=303)
        notice_html = f'<div class="notice error">{html.escape(err)}</div>' if err else (f'<div class="notice">{html.escape(msg)}</div>' if msg else "")
        if not cfg.get("allow_registration"):
            inner = '<p class="muted">Die öffentliche Registrierung ist derzeit deaktiviert.</p><p><a class="btn btn-secondary" href="' + html.escape(_sso_home_path(request), quote=True) + '">Zum Login</a></p>'
        else:
            inner = f"""
            <form class="stack" method="post" action="/sso/register">
              <label class="field">Benutzername
                <input type="text" name="username" minlength="3" maxlength="32" pattern="[A-Za-z0-9._-]+" required placeholder="z. B. max.muster">
              </label>
              <label class="field">Anzeigename
                <input type="text" name="display_name" maxlength="80" placeholder="Optional">
              </label>
              <label class="field">E-Mail-Adresse
                <input type="email" name="email" maxlength="320" required placeholder="name@beispiel.de">
              </label>
              <label class="field">Passwort (mind. 8 Zeichen)
                <input type="password" name="password" minlength="8" maxlength="72" autocomplete="new-password" required>
              </label>
              <label class="field">Passwort bestätigen
                <input type="password" name="confirm_password" minlength="8" maxlength="72" autocomplete="new-password" required>
              </label>
              <label class="check"><input type="checkbox" name="accept_legal" value="1" required> Ich akzeptiere die <a href="/sso/legal/agb" target="_blank">AGB</a> und <a href="/sso/legal/datenschutz" target="_blank">Datenschutzhinweise</a>.</label>
              <button class="btn" type="submit">Konto erstellen</button>
            </form>
            <p style="margin-top:14px;font-size:13.5px"><a href="{html.escape(_sso_home_path(request), quote=True)}">Bereits ein Konto? Zum Login</a></p>
            """
        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Registrieren · {html.escape(cfg.get('site_title') or 'SAL Account')}</title>{SSO_STYLE}</head>
<body>
  <div class="sso-login-wrap"><main class="sso-card sso-login-card">
    {_brand_header_html(cfg)}
    <h2>Neues Konto registrieren</h2>
    {notice_html}
    {inner}
  </main></div>
  {_footer_html(cfg)}
</body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.post("/sso/register")
    def sso_register_submit(
        request: Request,
        username: str = Form(...),
        display_name: str = Form(""),
        email: str = Form(...),
        password: str = Form(...),
        confirm_password: str = Form(...),
        accept_legal: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        cfg = load_sso_config(db, Setting)
        if not cfg.get("allow_registration"):
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Registrierung ist deaktiviert."}), status_code=303)
        uname = (username or "").strip()
        clean_email = (email or "").strip().casefold()
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,32}", uname):
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Benutzername darf nur 3–32 Zeichen (Buchstaben, Zahlen, . _ -) enthalten."}), status_code=303)
        if not clean_email or len(clean_email) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", clean_email):
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Bitte eine gültige E-Mail-Adresse eingeben."}), status_code=303)
        if password != confirm_password:
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Die Passwörter stimmen nicht überein."}), status_code=303)
        if len(password) < 8 or len(password.encode("utf-8")) > 72:
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Das Passwort muss 8 bis 72 Zeichen lang sein."}), status_code=303)
        if accept_legal != "1":
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Bitte AGB und Datenschutz akzeptieren."}), status_code=303)
        if _find_duplicate_username(db, User, uname):
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Dieser Benutzername ist bereits vergeben."}), status_code=303)
        if _find_duplicate_email(db, User, clean_email, 0):
            return RedirectResponse("/sso/register?" + urllib.parse.urlencode({"err": "Diese E-Mail-Adresse ist bereits registriert."}), status_code=303)

        require_verify = bool(cfg.get("require_email_verification"))
        new_user = User(
            username=uname,
            display_name=(display_name or "").strip()[:80] or uname,
            email=clean_email,
            password_hash=hash_pw(password),
            role="edit",
        )
        if hasattr(new_user, "email_verified"):
            new_user.email_verified = not require_verify
        db.add(new_user)
        db.commit()
        db.refresh(new_user)

        if require_verify:
            token = _issue_token("verify_email", new_user, 86400)
            verify_url = f"{sso_origin()}/sso/verify-email?{urllib.parse.urlencode({'token': token})}"
            site_title = cfg.get("site_title") or "SAL Account"
            plain, html_mail = render_branded_email(
                site_title=site_title,
                headline="Willkommen! Bitte bestätige deine E-Mail-Adresse",
                intro=f"Hallo {new_user.display_name or new_user.username},",
                body_lines=[
                    f"vielen Dank für deine Registrierung bei {site_title}.",
                    "Klicke auf den Button unten, um dein Konto zu aktivieren. Der Link ist 24 Stunden gültig.",
                ],
                cta_label="E-Mail-Adresse bestätigen",
                cta_url=verify_url,
                footer_note=cfg.get("login_footer_note") or site_title,
                logo_url=_logo_url(cfg, absolute=True),
            )
            try:
                send_sso_email(cfg, secret_salt, clean_email, f"{site_title} – Konto aktivieren", plain, html_mail)
            except Exception as exc:
                return RedirectResponse(
                    _sso_home_path(request) + "?" + urllib.parse.urlencode({"err": f"Konto angelegt, aber Aktivierungs-E-Mail konnte nicht gesendet werden: {exc}"}),
                    status_code=303,
                )
            return RedirectResponse(
                _sso_home_path(request) + "?" + urllib.parse.urlencode({"msg": "Konto erstellt! Bitte prüfe dein E-Mail-Postfach zur Aktivierung."}),
                status_code=303,
            )

        resp = RedirectResponse(_sso_home_path(request) + "?" + urllib.parse.urlencode({"msg": "Willkommen! Dein Konto ist aktiv."}), status_code=303)
        set_session_cookie(resp, new_user, request)
        return resp

    @app.get("/sso/verify-email")
    def sso_verify_email(request: Request, token: str = "", db=Depends(get_db)):
        user = _verify_token("verify_email", token, db)
        if not user:
            return RedirectResponse(_sso_home_path(request) + "?" + urllib.parse.urlencode({"err": "Der Aktivierungslink ist ungültig oder abgelaufen."}), status_code=303)
        if hasattr(user, "email_verified"):
            user.email_verified = True
            db.commit()
        return RedirectResponse(_sso_home_path(request) + "?" + urllib.parse.urlencode({"msg": "E-Mail bestätigt! Du kannst dich jetzt anmelden."}), status_code=303)

    # --- PASSWORT VERGESSEN & ZURÜCKSETZEN ---
    @app.get("/sso/forgot-password", response_class=HTMLResponse)
    def sso_forgot_view(request: Request, msg: str = "", err: str = "", db=Depends(get_db)):
        cfg = load_sso_config(db, Setting)
        notice_html = f'<div class="notice error">{html.escape(err)}</div>' if err else (f'<div class="notice">{html.escape(msg)}</div>' if msg else "")
        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Passwort vergessen · {html.escape(cfg.get('site_title') or 'SAL Account')}</title>{SSO_STYLE}</head>
<body>
  <div class="sso-login-wrap"><main class="sso-card sso-login-card">
    {_brand_header_html(cfg)}
    <h2>Passwort vergessen</h2>
    <p class="muted">Gib deinen Benutzernamen oder deine E-Mail-Adresse ein. Wir senden dir einen Link zum Zurücksetzen.</p>
    {notice_html}
    <form class="stack" method="post" action="/sso/forgot-password">
      <label class="field">Benutzername oder E-Mail
        <input type="text" name="identity" required autofocus placeholder="benutzername oder name@sal-sys.de">
      </label>
      <button class="btn" type="submit">Reset-Link senden</button>
    </form>
    <p style="margin-top:14px;font-size:13.5px"><a href="{html.escape(_sso_home_path(request), quote=True)}">← Zurück zum Login</a></p>
  </main></div>
  {_footer_html(cfg)}
</body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.post("/sso/forgot-password")
    def sso_forgot_submit(request: Request, identity: str = Form(...), db=Depends(get_db)):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        cfg = load_sso_config(db, Setting)
        user = _find_user_by_login(db, User, (identity or "").strip())
        if user and getattr(user, "email", None):
            token = _issue_token("reset_password", user, 1800)
            reset_url = f"{sso_origin()}/sso/reset-password?{urllib.parse.urlencode({'token': token})}"
            site_title = cfg.get("site_title") or "SAL Account"
            plain, html_mail = render_branded_email(
                site_title=site_title,
                headline="Passwort zurücksetzen",
                intro=f"Hallo {user.display_name or user.username},",
                body_lines=[
                    f"für dein Konto bei {site_title} wurde ein Link zum Zurücksetzen des Passworts angefordert.",
                    "Klicke auf den Button unten, um ein neues Passwort festzulegen. Der Link ist 30 Minuten gültig.",
                    "Falls du diese Anfrage nicht gestellt hast, kannst du diese E-Mail einfach ignorieren.",
                ],
                cta_label="Neues Passwort festlegen",
                cta_url=reset_url,
                footer_note=cfg.get("login_footer_note") or site_title,
                logo_url=_logo_url(cfg, absolute=True),
            )
            try:
                send_sso_email(cfg, secret_salt, user.email, f"{site_title} – Passwort zurücksetzen", plain, html_mail)
            except Exception as exc:
                return RedirectResponse("/sso/forgot-password?" + urllib.parse.urlencode({"err": f"E-Mail-Versand fehlgeschlagen: {exc}"}), status_code=303)
        return RedirectResponse(
            "/sso/forgot-password?" + urllib.parse.urlencode({"msg": "Wenn ein passendes Konto mit E-Mail existiert, wurde ein Reset-Link gesendet."}),
            status_code=303,
        )

    @app.get("/sso/reset-password", response_class=HTMLResponse)
    def sso_reset_view(request: Request, token: str = "", err: str = "", db=Depends(get_db)):
        cfg = load_sso_config(db, Setting)
        user = _verify_token("reset_password", token, db)
        notice_html = f'<div class="notice error">{html.escape(err)}</div>' if err else ""
        if not user:
            body = f'<div class="notice error">Der Reset-Link ist ungültig oder abgelaufen.</div><p><a class="btn btn-secondary" href="/sso/forgot-password">Neuen Link anfordern</a></p>'
        else:
            body = f"""
            {notice_html}
            <form class="stack" method="post" action="/sso/reset-password">
              <input type="hidden" name="token" value="{html.escape(token, quote=True)}">
              <label class="field">Neues Passwort (mind. 8 Zeichen)
                <input type="password" name="new_password" minlength="8" maxlength="72" autocomplete="new-password" required>
              </label>
              <label class="field">Neues Passwort bestätigen
                <input type="password" name="confirm_password" minlength="8" maxlength="72" autocomplete="new-password" required>
              </label>
              <button class="btn" type="submit">Passwort speichern</button>
            </form>"""
        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Neues Passwort · {html.escape(cfg.get('site_title') or 'SAL Account')}</title>{SSO_STYLE}</head>
<body>
  <div class="sso-login-wrap"><main class="sso-card sso-login-card">
    {_brand_header_html(cfg)}
    <h2>Neues Passwort festlegen</h2>
    {body}
  </main></div>
  {_footer_html(cfg)}
</body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.post("/sso/reset-password")
    def sso_reset_submit(
        request: Request,
        token: str = Form(...),
        new_password: str = Form(...),
        confirm_password: str = Form(...),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = _verify_token("reset_password", token, db)
        if not user:
            return RedirectResponse(_sso_home_path(request) + "?" + urllib.parse.urlencode({"err": "Der Reset-Link ist ungültig oder abgelaufen."}), status_code=303)
        if new_password != confirm_password:
            return RedirectResponse("/sso/reset-password?" + urllib.parse.urlencode({"token": token, "err": "Die Passwörter stimmen nicht überein."}), status_code=303)
        if len(new_password) < 8 or len(new_password.encode("utf-8")) > 72:
            return RedirectResponse("/sso/reset-password?" + urllib.parse.urlencode({"token": token, "err": "Das Passwort muss 8 bis 72 Zeichen lang sein."}), status_code=303)
        user.password_hash = hash_pw(new_password)
        if hasattr(user, "email_verified"):
            user.email_verified = True
        db.commit()
        return RedirectResponse(_sso_home_path(request) + "?" + urllib.parse.urlencode({"msg": "Passwort wurde erfolgreich zurückgesetzt. Bitte anmelden."}), status_code=303)

    def _safe_profile_next(request: Request, next_val: str) -> str:
        allowed = {
            "/?tab=profile",
            "/?tab=profile&sec=edit_profile",
            "/?tab=profile&sec=linked_profiles",
            "/?tab=settings",
            "/?tab=platforms",
            "/?tab=linked",
            "/?tab=security",
            "/sso",
            "/sso?tab=platforms",
            "/sso?tab=profile",
            "/sso?tab=linked",
            "/sso?tab=security",
            "/",
        }
        return next_val if next_val in allowed else _sso_home_path(request)

    def _redirect_with_param(target: str, key: str, value: str) -> RedirectResponse:
        sep = "&" if "?" in target else "?"
        return RedirectResponse(target + sep + urllib.parse.urlencode({key: value}), status_code=303)

    # --- ZENTRALE PROFILVERWALTUNG & PLATTFORM-SYNC ---
    @app.post("/sso/profile/update")
    def sso_profile_update(
        request: Request,
        display_name: str = Form(""),
        first_name: str = Form(""),
        last_name: str = Form(""),
        email: str = Form(""),
        short_bio: str = Form(""),
        about_me: str = Form(""),
        my_story: str = Form(""),
        social_links: str = Form(""),
        sync_now: str = Form(""),
        next: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)

        home = _safe_profile_next(request, next)
        clean_email = email.strip().casefold()
        if clean_email and (len(clean_email) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", clean_email)):
            return _redirect_with_param(home, "err", "Bitte eine gültige E-Mail-Adresse eingeben.")
        if clean_email and _find_duplicate_email(db, User, clean_email, user.id):
            return _redirect_with_param(home, "err", "Diese E-Mail-Adresse wird bereits verwendet.")

        user.display_name = display_name.strip()[:80] or None
        user.first_name = first_name.strip()[:100] or None
        user.last_name = last_name.strip()[:100] or None
        user.email = clean_email or None
        if hasattr(user, "short_bio"):
            user.short_bio = short_bio.strip()[:280] or None
        if hasattr(user, "about_me"):
            user.about_me = about_me.strip()[:4000] or None
        if hasattr(user, "my_story"):
            user.my_story = my_story.strip()[:8000] or None
        skey = f"user_social_links:{int(user.id)}"
        srow = db.query(Setting).filter_by(key=skey).first()
        clean_social = social_links.strip()[:2000]
        if srow:
            srow.value = clean_social
        elif clean_social:
            db.add(Setting(key=skey, value=clean_social))
        db.commit()

        msg = "Profil wurde gespeichert."
        if sync_now == "1":
            res = sync_profile_to_platforms(user, secret_salt, social_links=clean_social)
            summary = " · ".join(f"{k}: {'✓' if v['ok'] else v['detail']}" for k, v in res.items())
            msg = f"Profil gespeichert & synchronisiert ({summary})"
        return _redirect_with_param(home, "msg", msg)

    @app.post("/sso/profile/sync")
    def sso_profile_sync(request: Request, next: str = Form(""), db=Depends(get_db)):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        srow = db.query(Setting).filter_by(key=f"user_social_links:{int(user.id)}").first()
        res = sync_profile_to_platforms(user, secret_salt, social_links=(srow.value if srow else ""))
        summary = " · ".join(f"{k}: {'✓' if v['ok'] else v['detail']}" for k, v in res.items())
        target = _safe_profile_next(request, next)
        return _redirect_with_param(target, "msg", f"Synchronisation: {summary}")

    @app.post("/sso/profile/password")
    def sso_profile_password(
        request: Request,
        current_password: str = Form(...),
        new_password: str = Form(...),
        confirm_password: str = Form(...),
        next: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        if not verify_pw(current_password, user.password_hash):
            return _redirect_with_param(home, "err", "Das aktuelle Passwort ist nicht korrekt.")
        if new_password != confirm_password:
            return _redirect_with_param(home, "err", "Die neuen Passwörter stimmen nicht überein.")
        if len(new_password) < 8 or len(new_password.encode("utf-8")) > 72:
            return _redirect_with_param(home, "err", "Das neue Passwort muss 8 bis 72 Zeichen lang sein.")
        user.password_hash = hash_pw(new_password)
        db.commit()
        resp = _redirect_with_param(home, "msg", "Passwort wurde geändert.")
        set_session_cookie(resp, user, request)
        return resp

    @app.post("/sso/profile/avatar")
    async def sso_profile_avatar(request: Request, profile_image: UploadFile = File(...), sync_now: str = Form(""), next: str = Form(""), db=Depends(get_db)):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        data = await profile_image.read(max_profile_image_bytes + 1)
        await profile_image.close()
        try:
            fname = _save_uploaded_image(data, profile_image.filename or "", f"user_{user.id}", user.profile_image or "")
        except ValueError as exc:
            return _redirect_with_param(home, "err", str(exc))
        user.profile_image = fname
        db.commit()
        if sync_now == "1":
            srow = db.query(Setting).filter_by(key=f"user_social_links:{int(user.id)}").first()
            sync_profile_to_platforms(user, secret_salt, social_links=(srow.value if srow else ""))
            return _redirect_with_param(home, "msg", "Profilbild aktualisiert & auf alle Plattformen synchronisiert.")
        return _redirect_with_param(home, "msg", "Profilbild wurde aktualisiert.")

    @app.post("/sso/profile/cover")
    async def sso_profile_cover(request: Request, cover_image: UploadFile = File(...), sync_now: str = Form(""), next: str = Form(""), db=Depends(get_db)):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        data = await cover_image.read(max_profile_image_bytes + 1)
        await cover_image.close()
        try:
            fname = _save_uploaded_image(data, cover_image.filename or "", f"cover_{user.id}", getattr(user, "cover_image", None) or "")
        except ValueError as exc:
            return _redirect_with_param(home, "err", str(exc))
        if hasattr(user, "cover_image"):
            user.cover_image = fname
            db.commit()
        if sync_now == "1":
            srow = db.query(Setting).filter_by(key=f"user_social_links:{int(user.id)}").first()
            sync_profile_to_platforms(user, secret_salt, social_links=(srow.value if srow else ""))
            return _redirect_with_param(home, "msg", "Titelbild aktualisiert & auf alle Plattformen synchronisiert.")
        return _redirect_with_param(home, "msg", "Titelbild wurde aktualisiert.")

    @app.post("/sso/linked/brand-sync")
    async def sso_linked_brand_sync(
        request: Request,
        channel_ids: str = Form(""),
        artist_ids: str = Form(""),
        fanpage_ids: str = Form(""),
        display_name: str = Form(""),
        social_links: str = Form(""),
        short_bio: str = Form(""),
        about_me: str = Form(""),
        my_story: str = Form(""),
        avatar_image: Optional[UploadFile] = File(None),
        cover_image: Optional[UploadFile] = File(None),
        next: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        pub = backend_origin()
        avatar_url = ""
        cover_url = ""
        if avatar_image and getattr(avatar_image, "filename", ""):
            raw = await avatar_image.read(max_profile_image_bytes + 1)
            await avatar_image.close()
            if raw:
                try:
                    af = _save_uploaded_image(raw, avatar_image.filename or "", f"brand_av_{user.id}", "")
                    avatar_url = f"{pub}/profile-images/{urllib.parse.quote(af)}"
                except ValueError as exc:
                    return _redirect_with_param(home, "err", f"Profilbild: {exc}")
        if cover_image and getattr(cover_image, "filename", ""):
            raw = await cover_image.read(max_profile_image_bytes + 1)
            await cover_image.close()
            if raw:
                try:
                    cf = _save_uploaded_image(raw, cover_image.filename or "", f"brand_cv_{user.id}", "")
                    cover_url = f"{pub}/profile-images/{urllib.parse.quote(cf)}"
                except ValueError as exc:
                    return _redirect_with_param(home, "err", f"Titelbild: {exc}")

        clean_name = display_name.strip()[:120]
        clean_links = social_links.strip()[:2000]
        clean_bio = short_bio.strip()[:1000]
        clean_about = about_me.strip()[:4000]
        clean_story = my_story.strip()[:8000]
        combined_about = "\n\n".join(p for p in (clean_about, clean_story) if p)
        first_url = next((ln.strip() for ln in clean_links.splitlines() if ln.strip().startswith(("http://", "https://"))), "")

        music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
        music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret_salt).strip()
        video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret_salt).strip()
        social_base = (os.getenv("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
        summary: List[str] = []

        with httpx.Client(timeout=8.0, trust_env=False) as client:
            for cid_s in [x.strip() for x in channel_ids.split(",") if x.strip().isdigit()]:
                try:
                    r = client.post(
                        f"http://sal-videos:8000/internal/sso/channels/{int(cid_s)}",
                        json={
                            "agency_user_id": int(user.id),
                            "is_admin": user.role == "admin",
                            "title": clean_name,
                            "description": clean_bio,
                            "about": combined_about,
                            "social_links": clean_links,
                            "avatar_url": avatar_url,
                            "cover_url": cover_url,
                        },
                        headers={"Authorization": f"Bearer {video_key}", "Accept": "application/json"},
                    )
                    summary.append(f"Video #{cid_s}: {'✓' if r.status_code == 200 else f'HTTP {r.status_code}'}")
                except Exception:
                    summary.append(f"Video #{cid_s}: Fehler")

            for aid_s in [x.strip() for x in artist_ids.split(",") if x.strip().isdigit()]:
                try:
                    r = client.put(
                        f"{music_base}/api/agency/v1/sso/artists/{int(aid_s)}",
                        json={
                            "agency_user_id": int(user.id),
                            "is_admin": user.role == "admin",
                            "name": clean_name,
                            "bio": clean_bio,
                            "about_text": combined_about,
                            "website_url": first_url,
                            "social_links": clean_links,
                            "avatar_url": avatar_url,
                            "cover_url": cover_url,
                        },
                        headers={"Authorization": f"Bearer {music_key}", "Accept": "application/json"},
                    )
                    summary.append(f"Music #{aid_s}: {'✓' if r.status_code == 200 else f'HTTP {r.status_code}'}")
                except Exception:
                    summary.append(f"Music #{aid_s}: Fehler")

            for fid_s in [x.strip() for x in fanpage_ids.split(",") if x.strip().isdigit()]:
                try:
                    r = client.post(
                        f"{social_base}/internal/sso/fanpages/{int(fid_s)}",
                        json={
                            "agency_user_id": int(user.id),
                            "is_admin": user.role == "admin",
                            "name": clean_name,
                            "bio": "\n\n".join(p for p in (clean_bio, clean_about) if p),
                            "my_story": clean_story,
                            "social_links": clean_links,
                            "avatar_url": avatar_url,
                            "cover_url": cover_url,
                        },
                        headers={"Authorization": f"Bearer {secret_salt}", "Accept": "application/json"},
                    )
                    summary.append(f"Social #{fid_s}: {'✓' if r.status_code == 200 else f'HTTP {r.status_code}'}")
                except Exception:
                    summary.append(f"Social #{fid_s}: Fehler")

        return _redirect_with_param(home, "msg", "Künstler-Kanäle synchronisiert: " + (" · ".join(summary) if summary else "Keine Kanäle verknüpft"))

    # --- VERKNÜPFTE CHANNELS, ARTISTS & FANPAGES BEARBEITEN ---
    @app.post("/sso/linked/channel/{channel_id}")
    def sso_linked_channel_update(
        channel_id: int,
        request: Request,
        title: str = Form(""),
        description: str = Form(""),
        about: str = Form(""),
        channel_visibility: str = Form("public"),
        next: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret_salt).strip()
        try:
            with httpx.Client(timeout=6.0, trust_env=False) as client:
                r = client.post(
                    f"http://sal-videos:8000/internal/sso/channels/{channel_id}",
                    json={
                        "agency_user_id": int(user.id),
                        "is_admin": user.role == "admin",
                        "title": title,
                        "description": description,
                        "about": about,
                        "channel_visibility": channel_visibility,
                    },
                    headers={"Authorization": f"Bearer {video_key}", "Accept": "application/json"},
                )
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
            return _redirect_with_param(home, "msg", "SAL-Videos-Channel wurde gespeichert.")
        except Exception as exc:
            return _redirect_with_param(home, "err", f"Channel konnte nicht gespeichert werden: {exc}")

    @app.post("/sso/linked/artist/{artist_id}")
    def sso_linked_artist_update(
        artist_id: int,
        request: Request,
        name: str = Form(""),
        bio: str = Form(""),
        about_text: str = Form(""),
        website_url: str = Form(""),
        next: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
        music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret_salt).strip()
        try:
            with httpx.Client(timeout=6.0, trust_env=False) as client:
                r = client.put(
                    f"{music_base}/api/agency/v1/sso/artists/{artist_id}",
                    json={
                        "agency_user_id": int(user.id),
                        "is_admin": user.role == "admin",
                        "name": name,
                        "bio": bio,
                        "about_text": about_text,
                        "website_url": website_url,
                    },
                    headers={"Authorization": f"Bearer {music_key}", "Accept": "application/json"},
                )
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
            return _redirect_with_param(home, "msg", "SAL-Music-Künstlerprofil wurde gespeichert.")
        except Exception as exc:
            return _redirect_with_param(home, "err", f"Artist konnte nicht gespeichert werden: {exc}")

    @app.post("/sso/linked/fanpage/{page_id}")
    def sso_linked_fanpage_update(
        page_id: int,
        request: Request,
        name: str = Form(""),
        city: str = Form(""),
        bio: str = Form(""),
        my_story: str = Form(""),
        next: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request):
            raise HTTPException(403, "Ungültige Anfrage.")
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(_sso_home_path(request), status_code=303)
        home = _safe_profile_next(request, next)
        social_base = (os.getenv("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
        try:
            with httpx.Client(timeout=6.0, trust_env=False) as client:
                r = client.post(
                    f"{social_base}/internal/sso/fanpages/{page_id}",
                    json={
                        "agency_user_id": int(user.id),
                        "is_admin": user.role == "admin",
                        "name": name,
                        "city": city,
                        "bio": bio,
                        "my_story": my_story,
                    },
                    headers={"Authorization": f"Bearer {secret_salt}", "Accept": "application/json"},
                )
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
            return _redirect_with_param(home, "msg", "SAL-Social-Fanpage wurde gespeichert.")
        except Exception as exc:
            return _redirect_with_param(home, "err", f"Fanpage konnte nicht gespeichert werden: {exc}")

    # --- ENTWICKLER / ADMIN BEREICH (/sso/admin) ---
    @app.get("/sso/admin", response_class=HTMLResponse)
    def sso_admin_view(request: Request, msg: str = "", err: str = "", tab: str = "", db=Depends(get_db)):
        user = get_current_user(request, db)
        if not _is_sso_admin(user):
            raise HTTPException(403, "Nur für Entwickler / Administratoren zugänglich.")
        cfg = load_sso_config(db, Setting)
        notice_html = f'<div class="notice error">{html.escape(err)}</div>' if err else (f'<div class="notice">{html.escape(msg)}</div>' if msg else "")
        sal_accounts = list_sal_mail_accounts()
        acc_options = '<option value="">– SAL-Mail-Postfach wählen –</option>' + "".join(
            f'<option value="{html.escape(a, quote=True)}" {"selected" if cfg.get("linked_mail_account") == a else ""}>{html.escape(a)}</option>'
            for a in sal_accounts
        )
        helpers = _social_helpers()
        social_cards = []
        if helpers.get("config") and helpers.get("callback_url") and helpers.get("csrf_token"):
            csrf_val = html.escape(helpers["csrf_token"](request), quote=True)
            for provider in SSO_SOCIAL_ORDER:
                meta = SOCIAL_PROVIDERS[provider]
                pdata, psecret = helpers["config"](db, provider)
                cb = html.escape(helpers["callback_url"](request, provider), quote=True)
                checked = "checked" if pdata.get("enabled") else ""
                sec_hint = "Gespeichert – leer lassen zum Beibehalten" if psecret else "Client-Secret eingeben"
                sandbox_ui = ""
                if provider == "paypal":
                    sb_sel = "selected" if pdata.get("env") == "sandbox" else ""
                    sandbox_ui = f'<label class="field">PayPal Umgebung<select name="env"><option value="live">Live</option><option value="sandbox" {sb_sel}>Sandbox</option></select></label>'
                social_cards.append(f"""
                <div class="sso-card" style="padding:18px;background:rgba(2,6,23,0.55)">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px">
                    <h3>{html.escape(meta['icon'])} {html.escape(meta['name'])}</h3>
                    <span class="pill {'pill-ok' if pdata.get('enabled') else ''}">{'Aktiv' if pdata.get('enabled') else 'Aus'}</span>
                  </div>
                  <p class="muted" style="margin:0 0 10px;font-size:12px">{html.escape(meta['setup_hint'])}</p>
                  <label class="field" style="margin-bottom:8px">Callback-URL (kopieren)
                    <input type="text" value="{cb}" readonly onfocus="this.select()">
                  </label>
                  <form class="stack" method="post" action="/admin/social-login/{provider}">
                    <input type="hidden" name="csrf" value="{csrf_val}">
                    <input type="hidden" name="next" value="/sso/admin?tab=social">
                    <label class="check"><input type="checkbox" name="enabled" value="true" {checked}> Button aktivieren</label>
                    <label class="field">{html.escape(meta['id_label'])}
                      <input type="text" name="client_id" value="{html.escape(pdata.get('client_id', ''), quote=True)}">
                    </label>
                    <label class="field">{html.escape(meta['secret_label'])}
                      <input type="password" name="client_secret" placeholder="{sec_hint}" autocomplete="new-password">
                    </label>
                    {sandbox_ui}
                    <button class="btn btn-secondary" type="submit">{html.escape(meta['name'])} speichern</button>
                  </form>
                </div>""")
        social_grid = '<div class="grid-two" style="margin-top:0">' + "".join(social_cards) + "</div>" if social_cards else '<p class="muted">Social-Login-Modul nicht geladen.</p>'
        logo_preview = (
            f'<div style="margin-bottom:10px"><img class="brand-logo" src="{html.escape(_logo_url(cfg), quote=True)}" alt="Aktuelles Logo"></div>'
            if cfg.get("logo_filename") else '<p class="muted">Standard-SAL-Badge aktiv.</p>'
        )
        pw_placeholder = "Gespeichert – leer lassen zum Beibehalten" if cfg.get("smtp_password_enc") else "SMTP / Postfach-Passwort"

        valid_admin_tabs = ("general", "mail", "social", "legal")
        raw_tab = (tab or request.query_params.get("tab") or "").strip().lower()
        active_tab = raw_tab if raw_tab in valid_admin_tabs else "general"
        admin_tab_defs = [
            ("general", "⚙️ Allgemein & Logo"),
            ("mail", "📧 E-Mail & SMTP"),
            ("social", "🔑 Social-Logins"),
            ("legal", "📜 Rechtstexte"),
        ]
        admin_tabbar_btns = "".join(
            f'<button type="button" role="tab" class="sso-tab-btn {"is-active" if active_tab == tk else ""}" '
            f'data-sso-tab="{tk}" aria-selected="{"true" if active_tab == tk else "false"}">{tl}</button>'
            for tk, tl in admin_tab_defs
        )
        admin_drawer_btns = "".join(
            f'<button type="button" class="sso-drawer-item {"is-active" if active_tab == tk else ""}" '
            f'data-sso-tab="{tk}">{tl}</button>'
            for tk, tl in admin_tab_defs
        )
        sso_home_href = html.escape(_sso_home_path(request), quote=True)
        backend_href = html.escape(backend_origin() + "/agency", quote=True)

        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SSO Admin · {html.escape(cfg.get('site_title') or 'SAL Account')}</title>{SSO_STYLE}</head>
<body>
  <button type="button" id="ssoMobileMenuBtn" class="sso-mobile-menu-btn" aria-label="Admin-Menü öffnen" aria-expanded="false" aria-controls="ssoMobileDrawer">☰</button>
  <div id="ssoMobileBackdrop" class="sso-mobile-backdrop" aria-hidden="true"></div>
  <aside id="ssoMobileDrawer" class="sso-mobile-drawer" aria-hidden="true" aria-label="SSO Admin Navigation">
    <div class="sso-drawer-head">
      <div style="min-width:0">
        <div style="font-weight:800;font-size:15px">🛠️ SSO Admin</div>
        <div class="muted" style="font-size:12px">@{html.escape(user.username)}</div>
      </div>
      <button type="button" id="ssoDrawerCloseBtn" class="sso-drawer-close" aria-label="Menü schließen">✕</button>
    </div>
    <div class="sso-drawer-section">Administration</div>
    {admin_drawer_btns}
    <div class="sso-drawer-section">Navigation</div>
    <a class="sso-drawer-item" href="{sso_home_href}">← Zur SSO-Seite</a>
    <a class="sso-drawer-item" href="{backend_href}">🏢 Backend</a>
  </aside>

  <div class="sso-main"><div class="sso-shell">
    <header class="topbar topbar-plain" style="padding-top:0;padding-right:0">
      <div>
        <h1 style="margin:0;font-size:24px">🛠️ SSO Entwickler- &amp; Admin-Bereich</h1>
        <div class="muted">Angemeldet als @{html.escape(user.username)} · Zentrale Steuerung für sso.sal-sys.de</div>
      </div>
      <div class="topbar-actions">
        <a class="btn btn-secondary" href="{sso_home_href}">← Zur SSO-Seite</a>
        <a class="btn btn-secondary" href="{backend_href}">🏢 Backend</a>
      </div>
    </header>

    <nav class="sso-tabbar" role="tablist" aria-label="SSO Admin Bereiche">
      {admin_tabbar_btns}
    </nav>

    {notice_html}

    <div class="sso-tab-panel {"is-active" if active_tab == "general" else ""}" data-sso-panel="general" role="tabpanel">
      <div class="grid-two" style="margin-top:0">
        <section class="sso-card">
          <h2>Registrierung &amp; Login-Texte</h2>
          <form class="stack" method="post" action="/sso/admin/general" style="margin-top:12px">
            <label class="check"><input type="checkbox" name="allow_registration" value="1" {"checked" if cfg.get("allow_registration") else ""}> Registrierung auf der SSO-Seite erlauben</label>
            <label class="check"><input type="checkbox" name="require_email_verification" value="1" {"checked" if cfg.get("require_email_verification") else ""}> E-Mail-Aktivierung bei Registrierung verlangen</label>
            <label class="field">Seitentitel (Tab &amp; E-Mails)
              <input type="text" name="site_title" maxlength="80" value="{html.escape(cfg.get('site_title') or '', quote=True)}">
            </label>
            <label class="field">Login-Überschrift
              <input type="text" name="login_headline" maxlength="100" value="{html.escape(cfg.get('login_headline') or '', quote=True)}">
            </label>
            <label class="field">Login-Untertitel
              <input type="text" name="login_subtitle" maxlength="180" value="{html.escape(cfg.get('login_subtitle') or '', quote=True)}">
            </label>
            <label class="field">Login-Hinweistext (unten)
              <input type="text" name="login_footer_note" maxlength="240" value="{html.escape(cfg.get('login_footer_note') or '', quote=True)}">
            </label>
            <button class="btn" type="submit">Einstellungen speichern</button>
          </form>
        </section>

        <section class="sso-card">
          <h2>Logo ändern</h2>
          <div class="muted" style="margin-bottom:12px">Erscheint auf der Login-Seite sowie in versendeten Aktivierungs- und Reset-E-Mails.</div>
          {logo_preview}
          <form class="stack" method="post" action="/sso/admin/logo" enctype="multipart/form-data">
            <label class="field">Neues Logo (PNG, JPG, WEBP, GIF · max. 4 MB)
              <input type="file" name="logo_file" accept="image/jpeg,image/png,image/webp,image/gif" required>
            </label>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button class="btn btn-secondary" type="submit">Logo hochladen</button>
            </div>
          </form>
          {'<form method="post" action="/sso/admin/logo/reset" style="margin-top:8px"><button class="btn btn-danger" type="submit">Standard-Logo wiederherstellen</button></form>' if cfg.get('logo_filename') else ''}
        </section>
      </div>
    </div>

    <div class="sso-tab-panel {"is-active" if active_tab == "mail" else ""}" data-sso-panel="mail" role="tabpanel">
      <div class="grid-two" style="margin-top:0">
        <section class="sso-card">
          <h2>E-Mail-Versand (SMTP oder SAL Mail)</h2>
          <form class="stack" method="post" action="/sso/admin/mail" style="margin-top:12px">
            <label class="field">Versandmodus
              <select name="mail_mode">
                <option value="manual" {"selected" if cfg.get("mail_mode") != "sal_mail" else ""}>Manuelle SMTP-Zugangsdaten</option>
                <option value="sal_mail" {"selected" if cfg.get("mail_mode") == "sal_mail" else ""}>Verknüpften SAL-Mail-Account nutzen</option>
              </select>
            </label>
            <label class="field">Verknüpfter SAL-Mail-Account (nur bei Modus „SAL Mail“)
              <select name="linked_mail_account">{acc_options}</select>
            </label>
            <div class="row-two">
              <label class="field">SMTP-Server (manuell)
                <input type="text" name="smtp_host" value="{html.escape(cfg.get('smtp_host') or '', quote=True)}" placeholder="mail.sal-sys.de">
              </label>
              <label class="field">SMTP-Port
                <input type="number" name="smtp_port" min="1" max="65535" value="{int(cfg.get('smtp_port') or 587)}">
              </label>
            </div>
            <div class="row-two">
              <label class="field">Verschlüsselung
                <select name="smtp_security">
                  <option value="starttls" {"selected" if cfg.get("smtp_security") != "ssl" else ""}>STARTTLS (587)</option>
                  <option value="ssl" {"selected" if cfg.get("smtp_security") == "ssl" else ""}>SSL/TLS (465)</option>
                </select>
              </label>
              <label class="field">Absendername
                <input type="text" name="smtp_from_name" value="{html.escape(cfg.get('smtp_from_name') or 'SAL Account', quote=True)}">
              </label>
            </div>
            <div class="row-two">
              <label class="field">SMTP-Benutzername (manuell)
                <input type="text" name="smtp_username" value="{html.escape(cfg.get('smtp_username') or '', quote=True)}" placeholder="noreply@sal-sys.de">
              </label>
              <label class="field">Absender-E-Mail (manuell)
                <input type="email" name="smtp_from_email" value="{html.escape(cfg.get('smtp_from_email') or '', quote=True)}" placeholder="noreply@sal-sys.de">
              </label>
            </div>
            <label class="field">Passwort (SMTP oder gewähltes SAL-Mail-Postfach)
              <input type="password" name="smtp_password" placeholder="{pw_placeholder}" autocomplete="new-password">
            </label>
            <button class="btn" type="submit">Mail-Einstellungen speichern</button>
          </form>
        </section>

        <section class="sso-card">
          <h2>Test-E-Mail senden</h2>
          <div class="muted" style="margin-bottom:14px">Prüfe deine SMTP-/SAL-Mail-Konfiguration mit einer designten Test-Nachricht.</div>
          <form class="stack" method="post" action="/sso/admin/mail/test" style="margin-top:8px">
            <label class="field">Empfänger-E-Mail
              <input type="email" name="test_to" required value="{html.escape(user.email or '', quote=True)}" placeholder="deine@email.de">
            </label>
            <button class="btn btn-secondary" type="submit">✉️ Design-Test-Mail senden</button>
          </form>
        </section>
      </div>
    </div>

    <div class="sso-tab-panel {"is-active" if active_tab == "social" else ""}" data-sso-panel="social" role="tabpanel">
      <section class="sso-card">
        <h2>Social-Login-Buttons (Google, YouTube, Amazon, Facebook, PayPal)</h2>
        <div class="muted" style="margin-bottom:14px">Aktivierte Buttons erscheinen auf der SSO-Login-Seite und stehen Nutzern zum nachträglichen Verknüpfen im Profil zur Verfügung.</div>
        {social_grid}
      </section>
    </div>

    <div class="sso-tab-panel {"is-active" if active_tab == "legal" else ""}" data-sso-panel="legal" role="tabpanel">
      <section class="sso-card">
        <h2>Footer &amp; Rechtstexte (AGB, Datenschutz, Impressum)</h2>
        <form class="stack" method="post" action="/sso/admin/legal" style="margin-top:12px">
          <label class="field">AGB (<a href="/sso/legal/agb" target="_blank">Vorschau</a>)
            <textarea name="legal_agb" maxlength="40000" placeholder="Allgemeine Geschäftsbedingungen …">{html.escape(cfg.get('legal_agb') or '')}</textarea>
          </label>
          <label class="field">Datenschutz (<a href="/sso/legal/datenschutz" target="_blank">Vorschau</a>)
            <textarea name="legal_datenschutz" maxlength="40000" placeholder="Datenschutzerklärung …">{html.escape(cfg.get('legal_datenschutz') or '')}</textarea>
          </label>
          <label class="field">Impressum (<a href="/sso/legal/impressum" target="_blank">Vorschau</a>)
            <textarea name="legal_impressum" maxlength="40000" placeholder="Impressum …">{html.escape(cfg.get('legal_impressum') or '')}</textarea>
          </label>
          <button class="btn" type="submit">Rechtstexte speichern</button>
        </form>
      </section>
    </div>
  </div></div>
  {_footer_html(cfg)}
  {_sso_tabs_and_drawer_js(valid_admin_tabs, "general")}
</body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.post("/sso/admin/general")
    def sso_admin_general(
        request: Request,
        allow_registration: str = Form(""),
        require_email_verification: str = Form(""),
        site_title: str = Form("SAL Account"),
        login_headline: str = Form("SAL Account"),
        login_subtitle: str = Form("Ein Login für alle SAL Plattformen"),
        login_footer_note: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        cfg = load_sso_config(db, Setting)
        cfg["allow_registration"] = allow_registration == "1"
        cfg["require_email_verification"] = require_email_verification == "1"
        cfg["site_title"] = site_title.strip()[:80] or "SAL Account"
        cfg["login_headline"] = login_headline.strip()[:100] or cfg["site_title"]
        cfg["login_subtitle"] = login_subtitle.strip()[:180]
        cfg["login_footer_note"] = login_footer_note.strip()[:240]
        save_sso_config(db, Setting, cfg)
        return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "general", "msg": "Allgemeine SSO-Einstellungen gespeichert."}), status_code=303)

    @app.post("/sso/admin/logo")
    async def sso_admin_logo(request: Request, logo_file: UploadFile = File(...), db=Depends(get_db)):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        cfg = load_sso_config(db, Setting)
        data = await logo_file.read(max_profile_image_bytes + 1)
        await logo_file.close()
        try:
            fname = _save_uploaded_image(data, logo_file.filename or "", "sso_logo", cfg.get("logo_filename") or "")
        except ValueError as exc:
            return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "general", "err": str(exc)}), status_code=303)
        cfg["logo_filename"] = fname
        save_sso_config(db, Setting, cfg)
        return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "general", "msg": "SSO-Logo aktualisiert."}), status_code=303)

    @app.post("/sso/admin/logo/reset")
    def sso_admin_logo_reset(request: Request, db=Depends(get_db)):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        cfg = load_sso_config(db, Setting)
        old = cfg.get("logo_filename") or ""
        if old:
            old_path = os.path.join(profile_images_dir, os.path.basename(old))
            if os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        cfg["logo_filename"] = ""
        save_sso_config(db, Setting, cfg)
        return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "general", "msg": "Standard-Logo wiederhergestellt."}), status_code=303)

    @app.post("/sso/admin/mail")
    def sso_admin_mail(
        request: Request,
        mail_mode: str = Form("manual"),
        linked_mail_account: str = Form(""),
        smtp_host: str = Form(""),
        smtp_port: int = Form(587),
        smtp_security: str = Form("starttls"),
        smtp_username: str = Form(""),
        smtp_from_name: str = Form("SAL Account"),
        smtp_from_email: str = Form(""),
        smtp_password: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        cfg = load_sso_config(db, Setting)
        cfg["mail_mode"] = "sal_mail" if mail_mode == "sal_mail" else "manual"
        cfg["linked_mail_account"] = linked_mail_account.strip().lower()
        cfg["smtp_host"] = smtp_host.strip()
        cfg["smtp_port"] = max(1, min(65535, int(smtp_port or 587)))
        cfg["smtp_security"] = "ssl" if smtp_security == "ssl" else "starttls"
        cfg["smtp_username"] = smtp_username.strip()
        cfg["smtp_from_name"] = smtp_from_name.strip()[:120] or "SAL Account"
        cfg["smtp_from_email"] = smtp_from_email.strip()
        if smtp_password:
            cfg["smtp_password_enc"] = encrypt_secret(secret_salt, smtp_password)
        save_sso_config(db, Setting, cfg)
        return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "mail", "msg": "Mail-Einstellungen gespeichert."}), status_code=303)

    @app.post("/sso/admin/mail/test")
    def sso_admin_mail_test(request: Request, test_to: str = Form(...), db=Depends(get_db)):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        target_email = test_to.strip()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", target_email):
            return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "mail", "err": "Bitte eine gültige Ziel-E-Mail eingeben."}), status_code=303)
        cfg = load_sso_config(db, Setting)
        site_title = cfg.get("site_title") or "SAL Account"
        plain, html_mail = render_branded_email(
            site_title=site_title,
            headline="Test-E-Mail erfolgreich zugestellt",
            intro="Dein zentraler SSO-Mailversand funktioniert!",
            body_lines=[
                f"Diese schön designte Test-E-Mail wurde direkt aus dem Entwickler-Bereich von {site_title} gesendet.",
                "E-Mail-Aktivierungen und Passwort-Zurücksetzen-Links nutzen genau dieses Design.",
            ],
            cta_label="SSO-Portal öffnen",
            cta_url=sso_origin() + "/",
            footer_note=cfg.get("login_footer_note") or site_title,
            logo_url=_logo_url(cfg, absolute=True),
        )
        try:
            send_sso_email(cfg, secret_salt, target_email, f"{site_title} – Test-E-Mail", plain, html_mail)
        except Exception as exc:
            return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "mail", "err": f"Test-E-Mail fehlgeschlagen: {exc}"}), status_code=303)
        return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "mail", "msg": f"Test-E-Mail wurde an {target_email} gesendet."}), status_code=303)

    @app.post("/sso/admin/legal")
    def sso_admin_legal(
        request: Request,
        legal_agb: str = Form(""),
        legal_datenschutz: str = Form(""),
        legal_impressum: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        cfg = load_sso_config(db, Setting)
        cfg["legal_agb"] = legal_agb.strip()[:40000]
        cfg["legal_datenschutz"] = legal_datenschutz.strip()[:40000]
        cfg["legal_impressum"] = legal_impressum.strip()[:40000]
        save_sso_config(db, Setting, cfg)
        return RedirectResponse("/sso/admin?" + urllib.parse.urlencode({"tab": "legal", "msg": "Rechtstexte (AGB, Datenschutz, Impressum) gespeichert."}), status_code=303)

    # =========================================================================
    # SSO MAIL PLATTFORM (User Panel: Webmail, Konten-Wechsler, Unterordner,
    # Filter & Mail-Verwaltung | Admin Panel: Mailserver-Einstellungen & Status)
    # =========================================================================

    def _sso_user_mailboxes(db, user) -> List[str]:
        """Ermittelt alle mit dem SSO-Benutzer verknüpften Mail-Accounts."""
        found: List[str] = []
        seen: set[str] = set()
        def _add(addr: str):
            a = (addr or "").strip().lower()
            if "@" in a and a not in seen:
                seen.add(a)
                found.append(a)
        if getattr(user, "email", None):
            _add(str(user.email))
        # Linked accounts from MailAccountLink / agency_mail_links if present
        from sqlalchemy import text as _sql_text
        for sql_q, params in [
            ("SELECT address FROM mail_account_links WHERE user_id = :uid ORDER BY address", {"uid": int(user.id)}),
            ("SELECT address FROM agency_mail_links WHERE user_id = :uid ORDER BY address", {"uid": int(user.id)}),
            ("SELECT address FROM mail_shared_access WHERE user_id = :uid ORDER BY address", {"uid": int(user.id)}),
        ]:
            try:
                with db.begin_nested():
                    for row in db.execute(_sql_text(sql_q), params).fetchall():
                        if row and row[0]:
                            _add(str(row[0]))
            except Exception:
                pass
        # Also read /mail-config/postfix-accounts.cf for mailboxes matching username or admin
        try:
            cf = Path("/mail-config/postfix-accounts.cf")
            if cf.is_file():
                uname_l = str(user.username or "").strip().lower()
                for line in cf.read_text(encoding="utf-8", errors="ignore").splitlines():
                    addr = line.partition("|")[0].strip().lower()
                    if "@" in addr and not addr.startswith("#"):
                        if _is_sso_admin(user) or addr.split("@", 1)[0] == uname_l or addr == (getattr(user, "email", "") or "").strip().lower():
                            _add(addr)
        except Exception:
            pass
        return found

    @app.get("/sso/mail", response_class=HTMLResponse)
    def sso_mail_platform(
        request: Request,
        tab: str = "webmail",
        account: str = "",
        msg: str = "",
        err: str = "",
        db=Depends(get_db),
    ):
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse("/sso/login?" + urllib.parse.urlencode({"next": "/sso/mail"}), status_code=303)
        cfg = load_sso_config(db, Setting)
        site_title = cfg.get("site_title") or "SAL ID"
        is_adm = _is_sso_admin(user)
        if tab not in ("webmail", "filters", "accounts", "admin"):
            tab = "webmail"
        if tab == "admin" and not is_adm:
            tab = "webmail"

        mailboxes = _sso_user_mailboxes(db, user)
        active_addr = account.strip().lower() if account.strip().lower() in mailboxes else (mailboxes[0] if mailboxes else "")

        notice_html = ""
        if err:
            notice_html = f'<div class="notice error" role="alert">{html.escape(err)}</div>'
        elif msg:
            notice_html = f'<div class="notice" role="status">{html.escape(msg)}</div>'

        # Gruppiertes Dropdown nach Mail-Domains (statt vieler Einzel-Buttons)
        by_domain: Dict[str, List[str]] = {}
        for a in mailboxes:
            dom = a.rsplit("@", 1)[-1].lower() if "@" in a else "Sonstige"
            by_domain.setdefault(dom, []).append(a)
        grouped_options_html = "".join(
            f'<optgroup label="{html.escape(dom, quote=True)}">'
            + "".join(
                f'<option value="{html.escape(a, quote=True)}" {"selected" if a == active_addr else ""}>{html.escape(a)}</option>'
                for a in sorted(addrs)
            )
            + "</optgroup>"
            for dom, addrs in sorted(by_domain.items())
        )
        switcher_select_html = (
            f'<select id="ssoTopMailSwitcher" onchange="location.href=\'/sso/mail?tab={html.escape(tab)}&account=\'+encodeURIComponent(this.value)" '
            f'style="min-width:280px;max-width:100%;padding:8px 12px;border-radius:10px;background:#0b1222;color:#f8fafc;border:1px solid rgba(94,234,212,.45);font-weight:700">'
            f'{grouped_options_html}</select>'
            if mailboxes
            else '<span class="muted">Noch kein Mail-Postfach verknüpft.</span>'
        )

        tabs_nav = (
            f'<a class="btn {"" if tab == "webmail" else "btn-secondary"}" href="/sso/mail?tab=webmail&account={urllib.parse.quote(active_addr)}">📥 Webmail &amp; Unterordner</a>'
            f'<a class="btn {"" if tab == "filters" else "btn-secondary"}" href="/sso/mail?tab=filters&account={urllib.parse.quote(active_addr)}">🔀 Mail-Filter</a>'
            f'<a class="btn {"" if tab == "accounts" else "btn-secondary"}" href="/sso/mail?tab=accounts&account={urllib.parse.quote(active_addr)}">👤 Mail-Accounts ({len(mailboxes)})</a>'
            + (f'<a class="btn {"" if tab == "admin" else "btn-secondary"}" href="/sso/mail?tab=admin&account={urllib.parse.quote(active_addr)}">🛠️ Mailserver Admin</a>' if is_adm else "")
        )

        body_html = ""
        if tab == "webmail":
            addr_opts = grouped_options_html
            body_html = f"""
            <section class="sso-card">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px">
                <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
                  <strong style="font-size:15px">📬 Aktives Postfach:</strong>
                  <select id="ssoMailAddr" style="padding:8px 12px;border-radius:10px;background:#0b1222;color:#f8fafc;border:1px solid rgba(148,163,184,.28)">{addr_opts}</select>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <button type="button" class="btn" id="ssoMailComposeBtn">✉️ Neue E-Mail</button>
                  <button type="button" class="btn btn-secondary" id="ssoMailNewFolderBtn">📁+ Unterordner</button>
                  <button type="button" class="btn btn-secondary" id="ssoMailRefreshBtn">🔄</button>
                </div>
              </div>
              <div style="display:grid;grid-template-columns:230px minmax(0,1fr);gap:14px;align-items:start" id="ssoWebmailGrid">
                <aside style="background:rgba(2,6,23,.55);border:1px solid rgba(148,163,184,.18);border-radius:12px;padding:10px">
                  <div style="font-size:12px;font-weight:800;color:#94a3b8;margin-bottom:8px;letter-spacing:.04em">ORDNER &amp; UNTERORDNER</div>
                  <div id="ssoMailFolders" style="display:grid;gap:4px"></div>
                </aside>
                <div style="background:rgba(2,6,23,.55);border:1px solid rgba(148,163,184,.18);border-radius:12px;padding:12px;min-height:360px">
                  <div id="ssoMailStatus" class="muted" style="margin-bottom:10px">Postfach wird geladen …</div>
                  <div id="ssoMailList" style="display:grid;gap:6px"></div>
                </div>
              </div>
            </section>
            <dialog id="ssoMailConnectDlg" style="max-width:420px;width:92vw;border-radius:14px;border:1px solid #334155;background:#0f172a;color:#f8fafc;padding:20px">
              <h3 style="margin-top:0">🔐 Postfach verbinden</h3>
              <p class="muted">Bitte Mail-Passwort für <strong id="ssoConnAddrLbl">{html.escape(active_addr)}</strong> eingeben (bleibt nur in dieser Sitzung aktiv).</p>
              <form id="ssoMailConnectForm" class="stack">
                <input type="password" id="ssoMailConnPass" required placeholder="Mail-Passwort" style="padding:10px;border-radius:10px;background:#020617;color:#fff;border:1px solid #334155">
                <div style="display:flex;gap:8px;justify-content:flex-end">
                  <button type="button" class="btn btn-secondary" onclick="document.getElementById('ssoMailConnectDlg').close()">Abbrechen</button>
                  <button type="submit" class="btn">Verbinden</button>
                </div>
              </form>
            </dialog>
            <dialog id="ssoMailReadDlg" style="max-width:780px;width:94vw;border-radius:14px;border:1px solid #334155;background:#0f172a;color:#f8fafc;padding:20px">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px">
                <h3 id="ssoReadSubj" style="margin:0">Nachricht</h3>
                <button type="button" class="btn btn-secondary" onclick="document.getElementById('ssoMailReadDlg').close()">✕</button>
              </div>
              <div id="ssoReadMeta" class="muted" style="margin-bottom:10px;font-size:13px"></div>
              <iframe id="ssoReadFrame" sandbox="" style="width:100%;height:55vh;border:1px solid #334155;border-radius:10px;background:#fff"></iframe>
            </dialog>
            <dialog id="ssoMailComposeDlg" style="max-width:600px;width:94vw;border-radius:14px;border:1px solid #334155;background:#0f172a;color:#f8fafc;padding:20px">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
                <h3 style="margin:0">✉️ Neue E-Mail senden</h3>
                <button type="button" class="btn btn-secondary" onclick="document.getElementById('ssoMailComposeDlg').close()">✕</button>
              </div>
              <form id="ssoMailComposeForm" class="stack">
                <label class="field">An <input id="ssoCompTo" type="email" multiple required placeholder="empfaenger@beispiel.de"></label>
                <label class="field">CC <input id="ssoCompCc" type="email" multiple placeholder="Optional"></label>
                <label class="field">Betreff <input id="ssoCompSubj" required maxlength="500"></label>
                <label class="field">Nachricht <textarea id="ssoCompBody" rows="8" required></textarea></label>
                <div style="display:flex;gap:8px;justify-content:flex-end">
                  <button type="button" class="btn btn-secondary" onclick="document.getElementById('ssoMailComposeDlg').close()">Abbrechen</button>
                  <button type="submit" class="btn">Senden</button>
                </div>
              </form>
            </dialog>
            <script>
            (()=>{{
              const addrSel = document.getElementById('ssoMailAddr');
              const foldersEl = document.getElementById('ssoMailFolders');
              const listEl = document.getElementById('ssoMailList');
              const statusEl = document.getElementById('ssoMailStatus');
              const connDlg = document.getElementById('ssoMailConnectDlg');
              const readDlg = document.getElementById('ssoMailReadDlg');
              const compDlg = document.getElementById('ssoMailComposeDlg');
              let curFolder = 'INBOX';
              let curFolders = ['INBOX'];
              const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
              const api = async (url, opt = {{}}) => {{
                const r = await fetch(url, {{ credentials: 'same-origin', ...opt }});
                if (r.status === 401) {{
                  document.getElementById('ssoConnAddrLbl').textContent = addrSel.value;
                  connDlg.showModal();
                  throw Error('__CONNECT__');
                }}
                const d = await r.json().catch(() => ({{ detail: 'Antwortfehler (HTTP ' + r.status + ')' }}));
                if (!r.ok) throw Error(d.detail || 'Fehler');
                return d;
              }};
              async function loadMessages() {{
                if (!addrSel || !addrSel.value) {{ statusEl.textContent = 'Kein Postfach ausgewählt.'; return; }}
                statusEl.textContent = 'Lade Nachrichten in ' + curFolder + ' …';
                try {{
                  const d = await api('/agency/sal-mail/webmail/messages?' + new URLSearchParams({{ address: addrSel.value, folder: curFolder }}));
                  statusEl.textContent = d.messages.length ? (d.messages.length + ' Nachricht(en) in ' + curFolder) : ('Keine Nachrichten in ' + curFolder);
                  listEl.innerHTML = d.messages.map(m => `
                    <button type="button" data-uid="${{esc(m.uid)}}" style="text-align:left;padding:10px 12px;border-radius:10px;background:#0f172a;border:1px solid #1e293b;color:#f8fafc;cursor:pointer;display:grid;gap:2px">
                      <div style="display:flex;justify-content:space-between;gap:8px"><strong>${{esc(m.from || '(ohne Absender)')}}</strong><small style="color:#94a3b8">${{esc(m.date || '')}}</small></div>
                      <span style="color:#cbd5e1;font-size:13.5px">${{esc(m.subject || '(ohne Betreff)')}}</span>
                    </button>`).join('');
                }} catch (e) {{ if (e.message !== '__CONNECT__') statusEl.textContent = e.message; }}
              }}
              async function loadFolders() {{
                if (!addrSel || !addrSel.value) return;
                try {{
                  const d = await api('/agency/sal-mail/webmail/folders?' + new URLSearchParams({{ address: addrSel.value }}));
                  curFolders = d.folders || ['INBOX'];
                  if (!curFolders.includes(curFolder)) curFolder = curFolders[0] || 'INBOX';
                  const sys = new Set(['INBOX','SENT','DRAFTS','TRASH','JUNK','ARCHIVE']);
                  foldersEl.innerHTML = curFolders.map(f => {{
                    const active = f === curFolder;
                    const canDel = !sys.has(f.toUpperCase());
                    return `<div style="display:flex;gap:4px;align-items:center">
                      <button type="button" data-folder="${{esc(f)}}" style="flex:1;text-align:left;padding:7px 10px;border-radius:8px;border:0;cursor:pointer;background:${{active ? '#2563eb' : 'transparent'}};color:${{active ? '#fff' : '#cbd5e1'}};font-weight:${{active ? '700' : '500'}}">📁 ${{esc(f === 'INBOX' ? 'Posteingang' : f)}}</button>
                      ${{canDel ? `<button type="button" data-delfolder="${{esc(f)}}" title="Unterordner löschen" style="background:none;border:0;color:#f87171;cursor:pointer;padding:4px 6px">✕</button>` : ''}}
                    </div>`;
                  }}).join('');
                  await loadMessages();
                }} catch (e) {{ if (e.message !== '__CONNECT__') statusEl.textContent = e.message; }}
              }}
              foldersEl.onclick = async ev => {{
                const del = ev.target.closest('[data-delfolder]');
                if (del) {{
                  const fn = del.dataset.delfolder;
                  if (!confirm('Unterordner „' + fn + '“ wirklich löschen?')) return;
                  try {{
                    await api('/agency/sal-mail/webmail/folders/delete', {{ method: 'POST', headers: {{ 'Content-Type': 'application/x-www-form-urlencoded' }}, body: new URLSearchParams({{ address: addrSel.value, folder: fn }}) }});
                    curFolder = 'INBOX';
                    loadFolders();
                  }} catch (e) {{ if (e.message !== '__CONNECT__') alert(e.message); }}
                  return;
                }}
                const btn = ev.target.closest('[data-folder]');
                if (!btn) return;
                curFolder = btn.dataset.folder;
                loadFolders();
              }};
              listEl.onclick = async ev => {{
                const b = ev.target.closest('[data-uid]');
                if (!b) return;
                try {{
                  const d = await api('/agency/sal-mail/webmail/message?' + new URLSearchParams({{ address: addrSel.value, folder: curFolder, uid: b.dataset.uid }}));
                  document.getElementById('ssoReadSubj').textContent = d.subject || '(ohne Betreff)';
                  document.getElementById('ssoReadMeta').innerHTML = '<b>Von:</b> ' + esc(d.from) + ' · <b>An:</b> ' + esc(d.to) + ' · ' + esc(d.date);
                  document.getElementById('ssoReadFrame').srcdoc = d.html || '';
                  readDlg.showModal();
                }} catch (e) {{ if (e.message !== '__CONNECT__') alert(e.message); }}
              }};
              addrSel.onchange = () => {{ curFolder = 'INBOX'; loadFolders(); }};
              document.getElementById('ssoMailRefreshBtn').onclick = loadFolders;
              document.getElementById('ssoMailComposeBtn').onclick = () => compDlg.showModal();
              document.getElementById('ssoMailNewFolderBtn').onclick = async () => {{
                const name = prompt('Name des neuen Ordners / Unterordners (z. B. Rechnungen oder INBOX.Projekte):');
                if (!name || !name.trim()) return;
                try {{
                  await api('/agency/sal-mail/webmail/folders/create', {{ method: 'POST', headers: {{ 'Content-Type': 'application/x-www-form-urlencoded' }}, body: new URLSearchParams({{ address: addrSel.value, folder: name.trim(), parent: '' }}) }});
                  loadFolders();
                }} catch (e) {{ if (e.message !== '__CONNECT__') alert(e.message); }}
              }};
              document.getElementById('ssoMailConnectForm').onsubmit = async ev => {{
                ev.preventDefault();
                try {{
                  const r = await fetch('/agency/sal-mail/webmail/connect', {{
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {{ 'Content-Type': 'application/x-www-form-urlencoded' }},
                    body: new URLSearchParams({{ address: addrSel.value, password: document.getElementById('ssoMailConnPass').value }})
                  }});
                  const d = await r.json().catch(() => ({{ detail: 'Verbindung fehlgeschlagen.' }}));
                  if (!r.ok) {{ alert(d.detail || 'Anmeldung am Mailserver fehlgeschlagen.'); return; }}
                  document.getElementById('ssoMailConnPass').value = '';
                  connDlg.close();
                  loadFolders();
                }} catch (e) {{ alert(e.message || 'Verbindungsfehler'); }}
              }};
              document.getElementById('ssoMailComposeForm').onsubmit = async ev => {{
                ev.preventDefault();
                try {{
                  await api('/agency/sal-mail/webmail/send', {{ method: 'POST', headers: {{ 'Content-Type': 'application/x-www-form-urlencoded' }}, body: new URLSearchParams({{ address: addrSel.value, to: document.getElementById('ssoCompTo').value, cc: document.getElementById('ssoCompCc').value, subject: document.getElementById('ssoCompSubj').value, body: document.getElementById('ssoCompBody').value }}) }});
                  ev.currentTarget.reset();
                  compDlg.close();
                  alert('✅ E-Mail erfolgreich gesendet!');
                  loadMessages();
                }} catch (e) {{ alert(e.message); }}
              }};
              loadFolders();
            }})();
            </script>"""
        elif tab == "filters":
            addr_opts = grouped_options_html
            body_html = f"""
            <section class="sso-card">
              <h2>🔀 Mail-Filter (Sieve) verwalten</h2>
              <div class="muted" style="margin-bottom:14px">Sortiere eingehende E-Mails automatisch in Unterordner, leite sie weiter oder richte einen Abwesenheitsassistenten ein.</div>
              <div id="sal-sieve" class="stack">
                <div class="row-two">
                  <label class="field">Postfach <select id="sv-address">{addr_opts}</select></label>
                  <label class="field">Mail-Passwort <input id="sv-password" type="password" autocomplete="current-password" placeholder="Zur Sieve-Authentifizierung"></label>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <button type="button" class="btn btn-secondary" id="sv-list">🔄 Aktive Skripte laden</button>
                  <button type="button" class="btn btn-secondary" id="sv-add">➕ Filterregel hinzufügen</button>
                  <button type="button" class="btn" id="sv-save">💾 Regeln prüfen &amp; speichern</button>
                  <button type="button" class="btn" id="sv-activate">✅ SAL-Filter aktivieren</button>
                </div>
                <pre id="sv-status" style="margin:0;color:#5eead4;font-size:12.5px"></pre>
                <div id="sv-rules" class="stack"></div>
                <details style="padding:12px;border-radius:10px;background:rgba(2,6,23,.5);border:1px solid rgba(148,163,184,.18)">
                  <summary style="cursor:pointer;font-weight:700">🛡️ Spam-Filter &amp; Absenderlisten</summary>
                  <div class="stack" style="margin-top:10px">
                    <label class="check"><input type="checkbox" id="sv-spam"> Spamregeln aktivieren</label>
                    <label class="field">Spam-Ordner <input id="sv-junk" value="Junk"></label>
                    <label class="field">Erlaubte Absender (je Zeile eine Adresse) <textarea id="sv-allow" rows="2"></textarea></label>
                    <label class="field">Blockierte Absender (je Zeile eine Adresse) <textarea id="sv-block" rows="2"></textarea></label>
                    <label class="check"><input type="checkbox" id="sv-marked" checked> X-Spam: Yes automatisch in Spam-Ordner verschieben</label>
                  </div>
                </details>
                <details style="padding:12px;border-radius:10px;background:rgba(2,6,23,.5);border:1px solid rgba(148,163,184,.18)">
                  <summary style="cursor:pointer;font-weight:700">🏖️ Abwesenheitsassistent (Urlaub)</summary>
                  <div class="stack" style="margin-top:10px">
                    <label class="check"><input type="checkbox" id="sv-vacation"> Abwesenheitsnotiz aktiv</label>
                    <div class="row-two">
                      <label class="field">Von <input id="sv-start" type="date"></label>
                      <label class="field">Bis <input id="sv-end" type="date"></label>
                    </div>
                    <label class="field">Betreff <input id="sv-subject" value="Abwesenheitsnotiz"></label>
                    <label class="field">Antworttext <textarea id="sv-body" rows="3"></textarea></label>
                  </div>
                </details>
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                  <select id="sv-scripts" style="padding:8px;border-radius:8px;background:#020617;color:#fff;border:1px solid #334155"></select>
                  <button type="button" class="btn btn-secondary" id="sv-restore">Ausgewähltes Skript aktivieren</button>
                </div>
                <pre id="sv-preview" style="font-size:12px;color:#94a3b8;overflow:auto"></pre>
              </div>
              <script src="/agency/sal-mail/sieve/editor.js"></script>
            </section>"""
        elif tab == "accounts":
            acc_rows = "".join(
                f'<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;padding:12px 14px;border-radius:12px;background:rgba(2,6,23,.55);border:1px solid rgba(148,163,184,.18)">'
                f'<div><strong style="font-size:15px">✉️ {html.escape(a)}</strong><div class="muted">{"Aktiv ausgewählt" if a == active_addr else "Verknüpftes Postfach"}</div></div>'
                f'<div style="display:flex;gap:8px;flex-wrap:wrap">'
                f'<a class="btn" href="/sso/mail?tab=webmail&account={urllib.parse.quote(a)}">📥 Postfach öffnen</a>'
                f'<a class="btn btn-secondary" href="/sso/mail?tab=filters&account={urllib.parse.quote(a)}">🔀 Filter</a>'
                f'</div></div>'
                for a in mailboxes
            ) or '<div class="muted">Keine Mail-Postfächer verknüpft.</div>'
            body_html = f"""
            <section class="sso-card">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px">
                <div>
                  <h2 style="margin:0">👤 Verknüpfte Mail-Accounts</h2>
                  <div class="muted">Wechsle zwischen allen verknüpften E-Mail-Konten oder verwalte eigene Postfächer &amp; App-Passwörter.</div>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <a class="btn" href="{html.escape(backend_origin() + '/agency/sal-mail?section=claim', quote=True)}">➕ Eigene Mailbox anlegen</a>
                  <a class="btn btn-secondary" href="{html.escape(backend_origin() + '/agency/sal-mail?section=tokens', quote=True)}">🔑 App-Zugriffe</a>
                </div>
              </div>
              <div class="stack">{acc_rows}</div>
            </section>"""
        elif tab == "admin" and is_adm:
            import socket as _sock
            srv_checks = []
            for lbl, h, p in [
                ("SMTP (Posteingang)", cfg.get("mail_srv_smtp_host") or "sal-mail", int(cfg.get("mail_srv_smtp_port") or 25)),
                ("Submission (Ausgang)", cfg.get("mail_srv_smtp_host") or "sal-mail", int(cfg.get("mail_srv_sub_port") or 587)),
                ("IMAPS (Webmail/Clients)", cfg.get("mail_srv_imap_host") or "sal-mail", int(cfg.get("mail_srv_imap_port") or 993)),
                ("ManageSieve (Filter)", cfg.get("mail_srv_sieve_host") or "sal-mail", int(cfg.get("mail_srv_sieve_port") or 4190)),
            ]:
                ok = False
                try:
                    with _sock.create_connection((h, p), timeout=1.0):
                        ok = True
                except OSError:
                    ok = False
                badge_col = "#34d399" if ok else "#f87171"
                srv_checks.append(
                    f'<div style="display:flex;justify-content:space-between;padding:8px 12px;border-radius:10px;background:rgba(2,6,23,.55);border:1px solid rgba(148,163,184,.18)">'
                    f'<span><strong>{html.escape(lbl)}</strong> <span class="muted">({html.escape(h)}:{p})</span></span>'
                    f'<strong style="color:{badge_col}">{"✅ Erreichbar" if ok else "❌ Nicht erreichbar"}</strong></div>'
                )
            body_html = f"""
            <div class="grid-two">
              <section class="sso-card">
                <h2>🛠️ Mailserver-Einstellungen (Admin)</h2>
                <form class="stack" method="post" action="/sso/mail/admin/settings">
                  <label class="field">Öffentlicher Mail-Hostname <input name="mail_srv_hostname" value="{html.escape(cfg.get('mail_srv_hostname') or 'mail.sal-sys.de', quote=True)}"></label>
                  <label class="field">Standard-Mail-Domain <input name="mail_srv_default_domain" value="{html.escape(cfg.get('mail_srv_default_domain') or 'sal-sys.de', quote=True)}"></label>
                  <div class="row-two">
                    <label class="field">IMAP Host <input name="mail_srv_imap_host" value="{html.escape(cfg.get('mail_srv_imap_host') or 'sal-mail', quote=True)}"></label>
                    <label class="field">IMAP Port <input name="mail_srv_imap_port" type="number" value="{html.escape(str(cfg.get('mail_srv_imap_port') or '993'), quote=True)}"></label>
                  </div>
                  <div class="row-two">
                    <label class="field">SMTP Host <input name="mail_srv_smtp_host" value="{html.escape(cfg.get('mail_srv_smtp_host') or 'sal-mail', quote=True)}"></label>
                    <label class="field">Submission Port <input name="mail_srv_sub_port" type="number" value="{html.escape(str(cfg.get('mail_srv_sub_port') or '587'), quote=True)}"></label>
                  </div>
                  <div class="row-two">
                    <label class="field">ManageSieve Host <input name="mail_srv_sieve_host" value="{html.escape(cfg.get('mail_srv_sieve_host') or 'sal-mail', quote=True)}"></label>
                    <label class="field">ManageSieve Port <input name="mail_srv_sieve_port" type="number" value="{html.escape(str(cfg.get('mail_srv_sieve_port') or '4190'), quote=True)}"></label>
                  </div>
                  <label class="field">Max. Anhangsgröße (MB) <input name="mail_srv_max_mb" type="number" min="5" max="200" value="{html.escape(str(cfg.get('mail_srv_max_mb') or '25'), quote=True)}"></label>
                  <label class="check"><input type="checkbox" name="mail_srv_allow_claim" value="1" {"checked" if (cfg.get('mail_srv_allow_claim') or '1') == '1' else ""}> Benutzer dürfen eigene Mailboxen anlegen / beanspruchen</label>
                  <button class="btn" type="submit">💾 Mailserver-Einstellungen speichern</button>
                </form>
              </section>
              <section class="sso-card">
                <h2>📡 Live-Status &amp; Verwaltung</h2>
                <div class="stack" style="margin-bottom:16px">{"".join(srv_checks)}</div>
                <hr class="sep">
                <h3>Schnellzugriff Mailserver-Verwaltung</h3>
                <div class="stack">
                  <a class="btn" href="{html.escape(backend_origin() + '/agency/sal-mail?section=mailboxes', quote=True)}">📬 Alle Mailboxen &amp; Verknüpfungen verwalten</a>
                  <a class="btn btn-secondary" href="{html.escape(backend_origin() + '/agency/sal-mail?section=domains', quote=True)}">🌐 E-Mail-Domains &amp; DNS / DKIM / SPF</a>
                  <a class="btn btn-secondary" href="{html.escape(backend_origin() + '/agency/sal-mail?section=usage', quote=True)}">💾 Speicher &amp; Quotas</a>
                  <a class="btn btn-secondary" href="{html.escape(backend_origin() + '/agency/sal-mail?section=spam', quote=True)}">🛡️ Spamfilter (Rspamd)</a>
                  <a class="btn btn-secondary" href="{html.escape(backend_origin() + '/agency/sal-mail?section=migration', quote=True)}">🔄 Mailcow-Import &amp; Sync</a>
                </div>
              </section>
            </div>"""

        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(site_title)} · SAL Mail</title>{SSO_STYLE}</head>
<body>
  <div class="sso-main">
    <div class="sso-shell">
      <header class="topbar" style="margin-top:0">
        <div style="display:flex;align-items:center;gap:12px">
          <span style="font-size:32px">✉️</span>
          <div>
            <strong style="font-size:21px">SAL Mail Plattform</strong>
            <div class="muted">Angemeldet als @{html.escape(user.username)} · {len(mailboxes)} verknüpfte(s) Postfach/Postfächer</div>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <a class="btn btn-secondary" href="{html.escape(_sso_home_path(request), quote=True)}">← Zurück zum SSO Portal</a>
          <a class="btn btn-danger" href="/sso/logout">Abmelden</a>
        </div>
      </header>
      {notice_html}
      <section class="sso-card" style="padding:14px 18px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">
          <div style="display:flex;gap:8px;flex-wrap:wrap">{tabs_nav}</div>
        </div>
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding-top:10px;border-top:1px solid rgba(148,163,184,.16)">
          <span class="muted" style="font-size:12px;font-weight:700">MAIL-ACCOUNT (NACH DOMAIN):</span>
          {switcher_select_html}
        </div>
      </section>
      {body_html}
    </div>
  </div>
  {_footer_html(cfg)}
</body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.post("/sso/mail/admin/settings")
    def sso_mail_admin_settings(
        request: Request,
        mail_srv_hostname: str = Form("mail.sal-sys.de"),
        mail_srv_default_domain: str = Form("sal-sys.de"),
        mail_srv_imap_host: str = Form("sal-mail"),
        mail_srv_imap_port: str = Form("993"),
        mail_srv_smtp_host: str = Form("sal-mail"),
        mail_srv_sub_port: str = Form("587"),
        mail_srv_sieve_host: str = Form("sal-mail"),
        mail_srv_sieve_port: str = Form("4190"),
        mail_srv_max_mb: str = Form("25"),
        mail_srv_allow_claim: str = Form(""),
        db=Depends(get_db),
    ):
        if not _same_origin(request) or not _is_sso_admin(get_current_user(request, db)):
            raise HTTPException(403)
        cfg = load_sso_config(db, Setting)
        cfg["mail_srv_hostname"] = mail_srv_hostname.strip()[:200]
        cfg["mail_srv_default_domain"] = mail_srv_default_domain.strip()[:200]
        cfg["mail_srv_imap_host"] = mail_srv_imap_host.strip()[:200]
        cfg["mail_srv_imap_port"] = mail_srv_imap_port.strip()[:10]
        cfg["mail_srv_smtp_host"] = mail_srv_smtp_host.strip()[:200]
        cfg["mail_srv_sub_port"] = mail_srv_sub_port.strip()[:10]
        cfg["mail_srv_sieve_host"] = mail_srv_sieve_host.strip()[:200]
        cfg["mail_srv_sieve_port"] = mail_srv_sieve_port.strip()[:10]
        cfg["mail_srv_max_mb"] = mail_srv_max_mb.strip()[:10]
        cfg["mail_srv_allow_claim"] = "1" if mail_srv_allow_claim == "1" else "0"
        save_sso_config(db, Setting, cfg)
        return RedirectResponse("/sso/mail?tab=admin&" + urllib.parse.urlencode({"msg": "Mailserver-Einstellungen gespeichert."}), status_code=303)

    return render_sso_page
