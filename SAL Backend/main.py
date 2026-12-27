# ==============================================================================
# SAL Backend – Zentrale Plattform-Administration der SAL Suite
# ==============================================================================
# Zweck dieser Datei:
#   Eigenständige, aufgeräumte Administrations-Oberfläche nur für den
#   Plattform-Administrator der gesamten SAL Suite (eigenständiger Docker-Container,
#   erreichbar per Subdomain `backend.<domain>` oder Pfad `/SALBackend/`):
#     1. SAL SSO Login (/sso/start & /sso/callback) + Profil- & Plattform-Wechsler
#     2. Plattform-Steuerung (Start, Stop, Neustart, Rebuild, Update, Deaktivieren)
#     3. Plattformübergreifende Benutzerübersicht (inkl. "Registriert über")
#     4. SAL Login (SSO) global auf allen Seiten erzwingen
#     5. SEO, Seitentitel, Startseiten, Social-Media-Metadaten & Logos
#     6. Lizenz-, Update- & Lizenzserver-Verbindungsstatus (für alle Betreiber)
#     7. Plattformweiter Wartungsmodus (lokal für Admins) + Globaler
#        Software-Sicherheits-Wartungsmodus (nur bei SAL_LICENSE_SERVER_ENABLED=true)
#     8. Instanzen- & Lizenz-Server-Statistiken (nur auf dem eigenen Server aktiv)
# ==============================================================================

from __future__ import annotations

import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

def _read_central_version(fallback: str = "2.0.0") -> str:
    cands = []
    cdir = os.getenv("SAL_COMPOSE_DIR", "/workspace").strip()
    if cdir:
        cands.append(str(Path(cdir) / "VERSION"))
    cands.extend(["/workspace/VERSION", "/stack-root/VERSION", "/app/VERSION", str(Path(__file__).resolve().parent.parent / "VERSION")])
    for cand in cands:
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

DATA_DIR = Path(os.getenv("SAL_BACKEND_DATA_DIR", "/app/data")).resolve()
LOGOS_DIR = DATA_DIR / "logos"
STATE_FILE = DATA_DIR / "backend_state.json"
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGOS_DIR.mkdir(parents=True, exist_ok=True)

ADMIN_USERNAME = (os.getenv("SAL_ADMIN_USERNAME", "admin") or "admin").strip()
ADMIN_PASSWORD = (os.getenv("SAL_INITIAL_ADMIN_PASSWORD", "") or "").strip()
SESSION_SECRET = (
    os.getenv("SAL_SESSION_SECRET")
    or os.getenv("SAL_SSO_SHARED_SECRET")
    or os.getenv("SECRET_SALT")
    or secrets.token_hex(32)
).strip()
SSO_SHARED_SECRET = (
    os.getenv("SAL_SSO_SHARED_SECRET")
    or os.getenv("SAL_SESSION_SECRET")
    or os.getenv("SECRET_SALT")
    or SESSION_SECRET
).strip()
VIDEO_SSO_SECRET = (
    os.getenv("SAL_VIDEO_SSO_SECRET")
    or SSO_SHARED_SECRET
).strip()
SOCIAL_SSO_SECRET = SSO_SHARED_SECRET
MUSIC_API_KEY = (os.getenv("SAL_MUSIC_API_KEY", "") or "").strip()

AGENCY_INTERNAL_URL = os.getenv("SAL_AGENCY_INTERNAL_URL", "http://suite:8081").rstrip("/")
AGENCY_INTERNAL_CANDIDATES = [
    u.rstrip("/")
    for u in [
        AGENCY_INTERNAL_URL,
        "http://suite:8081",
        "http://sal-agency-suite-1:8081",
        "http://sal-suite-suite-1:8081",
        "http://127.0.0.1:8081",
    ]
    if u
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
MUSIC_INTERNAL_CANDIDATES = [
    u.rstrip("/") for u in [
        os.getenv("SAL_MUSIC_INTERNAL_URL", ""),
        "http://sal-music:8000",
        "http://sal-agency-sal-music-1:8000",
    ] if u.strip()
]
SOCIAL_INTERNAL_CANDIDATES = [
    u.rstrip("/") for u in [
        os.getenv("SAL_SOCIAL_INTERNAL_URL", ""),
        "http://sal-social:5000",
        "http://sal-agency-sal-social-1:5000",
    ] if u.strip()
]

PUBLIC_BASE_URL = (os.getenv("SAL_PUBLIC_URL", "https://sal-suite") or "https://sal-suite").rstrip("/")
SSO_PUBLIC_URL = (os.getenv("SAL_SSO_URL", f"{PUBLIC_BASE_URL}/sso") or f"{PUBLIC_BASE_URL}/sso").rstrip("/")
VIDEO_PUBLIC_URL = (os.getenv("SAL_VIDEO_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALVideos") or f"{PUBLIC_BASE_URL}/SALVideos").rstrip("/")
MUSIC_PUBLIC_URL = (os.getenv("SAL_MUSIC_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALMUSIC") or f"{PUBLIC_BASE_URL}/SALMUSIC").rstrip("/")
SOCIAL_PUBLIC_URL = (os.getenv("SAL_SOCIAL_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALSocial") or f"{PUBLIC_BASE_URL}/SALSocial").rstrip("/")
CHAT_PUBLIC_URL = (os.getenv("CHAT_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALChat") or f"{PUBLIC_BASE_URL}/SALChat").rstrip("/")
CLOUD_PUBLIC_URL = (os.getenv("SAL_CLOUD_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALCloud") or f"{PUBLIC_BASE_URL}/SALCloud").rstrip("/")
PHOTOS_PUBLIC_URL = (os.getenv("SAL_PHOTOS_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALPhotos") or f"{PUBLIC_BASE_URL}/SALPhotos").rstrip("/")
ARTIST_PUBLIC_URL = (os.getenv("SAL_ARTIST_PUBLIC_URL", f"{PUBLIC_BASE_URL}/SALArtist") or f"{PUBLIC_BASE_URL}/SALArtist").rstrip("/")
GIT_PUBLIC_URL = (os.getenv("SAL_GIT_PUBLIC_URL", f"{PUBLIC_BASE_URL}/GIT") or f"{PUBLIC_BASE_URL}/GIT").rstrip("/")
GIT_INTERNAL_URL = (os.getenv("SAL_GIT_INTERNAL_URL", "http://sal-git:8000") or "http://sal-git:8000").rstrip("/")

COMPOSE_DIR = Path(os.getenv("SAL_COMPOSE_DIR", "/workspace")).resolve()
COMPOSE_FILE = os.getenv("SAL_COMPOSE_FILE", "docker-compose.yml").strip()

LICENSE_SERVER_ENABLED = os.getenv("SAL_LICENSE_SERVER_ENABLED", "false").strip().lower() in {
    "1", "true", "yes", "on"
}

DEFAULT_GITHUB_URL = "https://github.com/xXSandro1994Xx/SAL-SUITE/"
DEFAULT_DONATE_URL = "https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY"

PLATFORMS: list[dict[str, Any]] = [
    {"key": "agency", "service": "suite", "name": "SAL Agency & SSO", "icon": "🏢", "description": "Zentrale Suite, SSO-Portal & Nginx-Gateway", "public_url": f"{PUBLIC_BASE_URL}/", "core": True},
    {"key": "videos", "service": "sal-videos", "name": "SAL Videos", "icon": "🎬", "description": "Video-Hosting, Channels & Livestreams (inkl. MediaMTX & Restreamer)", "public_url": f"{VIDEO_PUBLIC_URL}/", "core": False},
    {"key": "music", "service": "sal-music", "name": "SAL Music", "icon": "🎵", "description": "Musik-Streaming, Alben, Releases & Künstlerprofile", "public_url": f"{MUSIC_PUBLIC_URL}/", "core": False},
    {"key": "social", "service": "sal-social", "name": "SAL Social", "icon": "🌐", "description": "Soziales Netzwerk mit Profilen, Gruppen & Fanpages", "public_url": f"{SOCIAL_PUBLIC_URL}/", "core": False},
    {"key": "chat", "service": "sal-chat", "name": "SAL Chat", "icon": "💬", "description": "Echtzeit-Chat, Gruppen & Direktnachrichten", "public_url": f"{CHAT_PUBLIC_URL}/", "core": False},
    {"key": "cloud", "service": "sal-cloud", "name": "SAL Cloud", "icon": "☁️", "description": "Cloud-Dateien, Freigaben & integrierter CalDAV/CardDAV-Kalender", "public_url": f"{CLOUD_PUBLIC_URL}/", "core": False},
    {"key": "pictures", "service": "sal-pictures", "name": "SAL Photos", "icon": "🖼️", "description": "Foto- & Galerie-Plattform", "public_url": f"{PHOTOS_PUBLIC_URL}/", "core": False},
    {"key": "artist", "service": "sal-artist", "name": "SAL Artist", "icon": "🎤", "description": "Künstler- & Label-Portal (Websites, Musik & Videos via API)", "public_url": f"{ARTIST_PUBLIC_URL}/", "core": False},
    {"key": "git", "service": "sal-git", "name": "SAL GitHub", "icon": "🐙", "description": "Eigener Git-Server mit PostgreSQL, SAL SSO & GitHub-Spiegelung", "public_url": f"{GIT_PUBLIC_URL}/", "core": False},
]
PLATFORM_BY_KEY = {p["key"]: p for p in PLATFORMS}
ALLOWED_SERVICES = {p["service"] for p in PLATFORMS}

app = FastAPI(title="SAL Backend", version=APP_VERSION)
app.mount("/logos", StaticFiles(directory=str(LOGOS_DIR)), name="logos")


def _base(request: Request) -> str:
    prefix = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    return prefix if prefix.startswith("/") else ""


def _url(request: Request, path: str) -> str:
    return f"{_base(request)}{path}"


def _default_state() -> dict[str, Any]:
    branding = {}
    for p in PLATFORMS:
        if p["key"] in {"mediamtx", "restreamer", "calendar"}:
            continue
        branding[p["key"]] = {
            "site_title": p["name"],
            "home_headline": f"Willkommen bei {p['name']}",
            "home_description": p["description"],
            "seo_title": f"{p['name']} – Self-Hosted SAL Suite",
            "seo_description": p["description"],
            "og_title": p["name"],
            "og_description": p["description"],
            "og_image_url": "",
            "twitter_card": "summary_large_image",
            "logo_url": "",
        }
    return {
        "disabled_services": [],
        "sso_policy": {
            "enforce_all": False,
            "allow_local_admin_fallback": True,
            "platforms": {p["key"]: False for p in PLATFORMS if not p["core"]},
        },
        "maintenance": {
            "enabled_all": False,
            "message": "Geplante Wartungsarbeiten aktiv. Wir sind in Kürze wieder für dich da.",
            "platforms": {p["key"]: False for p in PLATFORMS if not p["core"] and p["key"] not in {"mediamtx", "restreamer", "calendar"}},
        },
        "announcement": {
            "enabled": False,
            "style": "banner",       # banner | floating_left
            "audience": "all",       # all | admins
            "title": "Wichtiger Hinweis",
            "message": "",
            "link_url": "",
            "link_label": "Mehr Infos",
            "color": "info",
        },
        "federation": {
            "enabled": False,
            "instance_domain": (os.getenv("SAL_MAIN_DOMAIN") or "sal-suite").strip().lower(),
            "channel_mode": "live_proxy",  # live_proxy | cached
            "peers": [],
            "messages": [],
            "cached_channels": {},
        },
        "branding": branding,
        "last_action_log": [],
    }


def load_state() -> dict[str, Any]:
    state = _default_state()
    if STATE_FILE.exists():
        try:
            saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                state["disabled_services"] = list(saved.get("disabled_services", []))
                if isinstance(saved.get("sso_policy"), dict):
                    state["sso_policy"].update(saved["sso_policy"])
                if isinstance(saved.get("maintenance"), dict):
                    state["maintenance"].update(saved["maintenance"])
                if isinstance(saved.get("announcement"), dict):
                    state["announcement"].update(saved["announcement"])
                if isinstance(saved.get("federation"), dict):
                    state["federation"].update(saved["federation"])
                if isinstance(saved.get("branding"), dict):
                    for k, v in saved["branding"].items():
                        if k in state["branding"] and isinstance(v, dict):
                            state["branding"][k].update(v)
                        elif isinstance(v, dict):
                            state["branding"][k] = v
                if isinstance(saved.get("last_action_log"), list):
                    state["last_action_log"] = saved["last_action_log"][-30:]
                if isinstance(saved.get("linked_accounts"), list):
                    state["linked_accounts"] = list(saved["linked_accounts"])
                if isinstance(saved.get("entity_links"), list):
                    state["entity_links"] = list(saved["entity_links"])
                if isinstance(saved.get("entity_link_overrides"), dict):
                    state["entity_link_overrides"] = dict(saved["entity_link_overrides"])
                if isinstance(saved.get("patch_git_config"), dict):
                    state["patch_git_config"] = dict(saved["patch_git_config"])
                if isinstance(saved.get("system_update"), dict):
                    state["system_update"] = dict(saved["system_update"])
        except Exception:
            pass
    return state


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


def append_action_log(state: dict[str, Any], message: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    logs = list(state.get("last_action_log", []))
    logs.append(f"[{ts}] {message}")
    state["last_action_log"] = logs[-30:]
    save_state(state)


# ==============================================================================
# Session & SAL SSO Login
# ==============================================================================
COOKIE_NAME = "sal_backend_session"
SSO_STATE_COOKIE = "sal_backend_sso_state"


def _sign_session(username: str) -> str:
    return jwt.encode(
        {"sub": username, "role": "admin", "iss": "sal-backend", "iat": int(time.time()), "exp": int(time.time()) + 43200},
        SESSION_SECRET,
        algorithm="HS256",
    )


def get_current_admin(request: Request) -> str | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = jwt.decode(token, SESSION_SECRET, algorithms=["HS256"])
        if data.get("role") == "admin" and data.get("sub"):
            return str(data["sub"])
    except Exception:
        return None
    return None


def _require_admin(request: Request) -> str | RedirectResponse:
    admin = get_current_admin(request)
    if not admin:
        return RedirectResponse(_url(request, "/login"), status_code=303)
    return admin


# ==============================================================================
# Interne Plattform-API-Clients (mit automatischem Hostname-Fallback)
# ==============================================================================
def _video_admin_headers() -> dict[str, str]:
    token = jwt.encode(
        {"sub": "1", "role": "admin", "iss": "sal-agency", "aud": "sal-videos-admin", "exp": int(time.time()) + 120},
        VIDEO_SSO_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _social_admin_headers() -> dict[str, str]:
    token = jwt.encode(
        {"sub": "1", "role": "admin", "iss": "sal-agency", "aud": "sal-social-admin", "exp": int(time.time()) + 120},
        SOCIAL_SSO_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _music_admin_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {MUSIC_API_KEY}"} if MUSIC_API_KEY else {}


def _probe_get(client: httpx.Client, candidates: list[str], path: str, headers: dict[str, str]) -> tuple[httpx.Response | None, str]:
    last_err = "nicht erreichbar"
    for base in candidates:
        try:
            r = client.get(f"{base}{path}", headers=headers)
            if r.status_code == 200:
                return r, ""
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
    return None, last_err


def _probe_request(method: str, candidates: list[str], path: str, headers: dict[str, str], json_body: dict[str, Any] | None = None) -> bool:
    with httpx.Client(timeout=5.0) as client:
        for base in candidates:
            try:
                r = client.request(method, f"{base}{path}", headers=headers, json=json_body)
                if r.status_code < 400:
                    return True
            except Exception:
                continue
    return False


def fetch_platform_overviews() -> dict[str, Any]:
    result: dict[str, Any] = {
        "videos": {"ok": False, "users": [], "channels": [], "videos": [], "error": ""},
        "music": {"ok": False, "users": [], "artists": [], "albums": [], "tracks": [], "error": ""},
        "social": {"ok": False, "users": [], "fanpages": [], "posts_count": 0, "error": ""},
    }
    with httpx.Client(timeout=3.5) as client:
        r, err = _probe_get(client, VIDEO_INTERNAL_CANDIDATES, "/internal/agency/overview", _video_admin_headers())
        if r is not None:
            d = r.json()
            result["videos"] = {"ok": True, "users": d.get("users", []), "channels": d.get("channels", []), "videos": d.get("videos", []), "error": ""}
        else:
            result["videos"]["error"] = err

        r, err = _probe_get(client, MUSIC_INTERNAL_CANDIDATES, "/api/agency/v1/admin/overview", _music_admin_headers())
        if r is not None:
            d = r.json()
            result["music"] = {"ok": True, "users": d.get("users", []), "artists": d.get("artists", []), "albums": d.get("albums", []), "tracks": d.get("tracks", []), "error": ""}
        else:
            result["music"]["error"] = err

        r, err = _probe_get(client, SOCIAL_INTERNAL_CANDIDATES, "/internal/agency/overview", _social_admin_headers())
        if r is not None:
            d = r.json()
            result["social"] = {"ok": True, "users": d.get("users", []), "fanpages": d.get("fanpages", []), "posts_count": int(d.get("posts_count", 0) or 0), "error": ""}
        else:
            result["social"]["error"] = err
    return result


_LIC_CLIENT_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_LIC_SERVER_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _invalidate_lic_caches() -> None:
    _LIC_CLIENT_CACHE["ts"] = 0.0
    _LIC_SERVER_CACHE["ts"] = 0.0


def fetch_license_client_info(force: bool = False) -> dict[str, Any]:
    """Liest Lizenzstatus, Lizenzserver-Verbindung, Update-Status & Footer (mit 10s-Cache gegen Lastspitzen)."""
    if not force and _LIC_CLIENT_CACHE["data"] and (time.time() - _LIC_CLIENT_CACHE["ts"] < 10.0):
        return _LIC_CLIENT_CACHE["data"]
    fallback = {
        "show_footer": True,
        "licensed": False,
        "license_valid": False,
        "license_key_masked": "",
        "holder_name": "",
        "expires_at": "",
        "contact_email": "",
        "blocked": False,
        "security_maintenance": False,
        "min_safe_version": "",
        "security_message": "",
        "last_checkin_ok": False,
        "last_checkin_at": "",
        "last_error": "Keine Verbindung zu SAL Agency",
        "server_url": "https://sal-sys.de",
        "app_version": _read_central_version(),
        "update_available": False,
        "html": (
            '<div style="margin-top:32px;padding:14px 18px;border-top:1px solid #e2e8f0;'
            'display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;'
            'gap:10px;font-size:13px;color:#475569;">'
            '<span>Powered by <strong>SAL Suite</strong> v' + html.escape(_read_central_version()) + ' (Open-Source Self-Hosted)</span>'
            '<span style="display:flex;gap:14px;flex-wrap:wrap;">'
            f'<a href="{DEFAULT_GITHUB_URL}" target="_blank" rel="noopener" style="color:#0f172a;font-weight:600;text-decoration:none;">GitHub Repository</a>'
            f'<a href="{DEFAULT_DONATE_URL}" target="_blank" rel="noopener" style="color:#2563eb;font-weight:600;text-decoration:none;">Projekt unterstützen (PayPal)</a>'
            "</span></div>"
        ),
    }
    try:
        with httpx.Client(timeout=1.8, trust_env=False) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/internal/license/footer")
            if r.status_code == 200:
                fallback.update(r.json())
                _LIC_CLIENT_CACHE["data"] = fallback
                _LIC_CLIENT_CACHE["ts"] = time.time()
    except Exception:
        pass
    return fallback


def fetch_license_server_summary(force: bool = False) -> dict[str, Any] | None:
    if not LICENSE_SERVER_ENABLED:
        return None
    if not force and _LIC_SERVER_CACHE["data"] and (time.time() - _LIC_SERVER_CACHE["ts"] < 8.0):
        return _LIC_SERVER_CACHE["data"]
    try:
        with httpx.Client(timeout=2.5, trust_env=False) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/internal/license-server/summary")
            if r.status_code == 200:
                data = r.json()
                _LIC_SERVER_CACHE["data"] = data
                _LIC_SERVER_CACHE["ts"] = time.time()
                return data
    except Exception:
        pass
    return _LIC_SERVER_CACHE["data"]


# ==============================================================================
# Docker Compose Steuerung
# ==============================================================================
def _resolve_compose_file() -> Path | None:
    for candidate in [COMPOSE_FILE, "docker-compose.yml", "compose.agency.yml"]:
        if candidate:
            p = COMPOSE_DIR / candidate
            if p.exists():
                return p
    return None


def _compose_base_cmd() -> list[str] | None:
    if shutil.which("docker"):
        probe = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, check=False)
        if probe.returncode == 0:
            return ["docker", "compose"]
    if shutil.which("docker-compose"):
        return ["docker-compose"]
    return None


def _docker_available() -> bool:
    return Path("/var/run/docker.sock").exists() and _compose_base_cmd() is not None and _resolve_compose_file() is not None


def _run_compose(args: list[str], timeout: int = 180) -> tuple[bool, str]:
    if not Path("/var/run/docker.sock").exists():
        return False, "Docker-Socket (/var/run/docker.sock) ist nicht in den Container gemountet."
    base_cmd = _compose_base_cmd()
    cfile = _resolve_compose_file()
    if not base_cmd or not cfile:
        return False, f"Docker-Compose oder Compose-Datei fehlt (gesucht in {COMPOSE_DIR})."
    cmd = [*base_cmd, "-f", str(cfile), *args]
    try:
        proc = subprocess.run(cmd, cwd=str(COMPOSE_DIR), capture_output=True, text=True, timeout=timeout, check=False)
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return proc.returncode == 0, out[-2500:]
    except Exception as exc:
        return False, str(exc)


def _docker_uds_containers() -> list[dict[str, Any]]:
    """Liest alle Container direkt über die Docker Engine Unix-Socket-API (/var/run/docker.sock)."""
    if not Path("/var/run/docker.sock").exists():
        return []
    try:
        transport = httpx.HTTPTransport(uds="/var/run/docker.sock")
        with httpx.Client(transport=transport, base_url="http://docker", timeout=5.0) as client:
            r = client.get("/containers/json", params={"all": "1"})
            if r.status_code == 200 and isinstance(r.json(), list):
                return r.json()
    except Exception:
        pass
    return []


def _docker_uds_action(service: str, action: str) -> tuple[bool, str]:
    """Führt start/stop/restart direkt über die Docker Engine Unix-Socket-API aus."""
    if action not in {"start", "stop", "restart"} or not Path("/var/run/docker.sock").exists():
        return False, "Aktion nicht verfügbar."
    containers = _docker_uds_containers()
    target_id = ""
    for c in containers:
        labels = c.get("Labels") or {}
        svc = str(labels.get("com.docker.compose.service") or "")
        names = [str(n).lstrip("/") for n in (c.get("Names") or [])]
        if svc == service or any(f"-{service}-" in n or n == service for n in names):
            target_id = str(c.get("Id") or "")
            break
    if not target_id:
        return False, f"Container für Service '{service}' nicht gefunden."
    try:
        transport = httpx.HTTPTransport(uds="/var/run/docker.sock")
        with httpx.Client(transport=transport, base_url="http://docker", timeout=30.0) as client:
            r = client.post(f"/containers/{target_id}/{action}")
            if r.status_code in (200, 204, 304):
                return True, f"Container '{service}' → {action} erfolgreich (Docker API)."
            return False, f"Docker API HTTP {r.status_code}: {r.text[:200]}"
    except Exception as exc:
        return False, str(exc)


def get_compose_statuses() -> dict[str, str]:
    statuses: dict[str, str] = {}
    if not Path("/var/run/docker.sock").exists():
        return statuses
    # 1. Primär: Direkte Docker Engine Unix-Socket-API (matcht Service-Label, Container-Name & Image!)
    alias_map = {
        "suite": ("suite", "agency"),
        "sal-videos": ("sal-videos", "sal-video"),
        "sal-music": ("sal-music",),
        "sal-social": ("sal-social",),
        "sal-chat": ("sal-chat",),
        "sal-cloud": ("sal-cloud", "cloud"),
        "sal-pictures": ("sal-pictures", "pictures", "photos"),
        "sal-artist": ("sal-artist", "artist"),
        "sal-git": ("sal-git", "git"),
        "sal-backend": ("sal-backend", "backend"),
        "sal-calendar": ("sal-calendar", "calendar", "radicale"),
        "mediamtx": ("mediamtx", "media-mtx"),
        "restreamer": ("restreamer", "datarhei"),
    }
    for c in _docker_uds_containers():
        labels = c.get("Labels") or {}
        svc = str(labels.get("com.docker.compose.service") or "").strip().lower()
        state_str = str(c.get("State") or c.get("Status") or "").strip().lower()
        img = str(c.get("Image") or "").lower()
        names = [str(nm).lstrip("/").lower() for nm in (c.get("Names") or [])]
        if svc:
            statuses[svc] = state_str
        for canonical, aliases in alias_map.items():
            if canonical in statuses and statuses[canonical] == "running":
                continue
            if (
                svc in aliases
                or any(any(a == n or f"-{a}-" in n or n.endswith(f"-{a}") or n.startswith(f"{a}-") for n in names) for a in aliases)
                or any(a in img for a in aliases if len(a) >= 6)
            ):
                statuses[canonical] = state_str
    if statuses:
        return statuses
    # 2. Fallback: docker ps CLI
    if shutil.which("docker"):
        try:
            proc = subprocess.run(
                ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}\t{{.Label \"com.docker.compose.service\"}}"],
                capture_output=True, text=True, timeout=10, check=False,
            )
            if proc.returncode == 0:
                for line in (proc.stdout or "").splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 3 and parts[2].strip():
                        statuses[parts[2].strip()] = parts[1].strip()
        except Exception:
            pass
    return statuses


# ==============================================================================
# Modernes Design + Profil- & Plattform-Wechsler oben rechts
# ==============================================================================
BASE_CSS = """
:root {
  --bg: #f1f5f9; --surface: #ffffff; --surface-alt: #f8fafc; --border: #e2e8f0;
  --text: #0f172a; --muted: #64748b; --primary: #2563eb; --primary-hover: #1d4ed8;
  --danger: #dc2626; --success: #16a34a; --radius: 14px;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }
.layout { display: flex; min-height: 100vh; }
.sidebar { width: 265px; background: #0f172a; color: #e2e8f0; padding: 22px 16px; display: flex; flex-direction: column; gap: 8px; flex-shrink: 0; }
.brand { font-size: 18px; font-weight: 800; color: #fff; padding: 6px 10px 14px; border-bottom: 1px solid rgba(255,255,255,0.1); margin-bottom: 8px; }
.brand small { display: block; font-size: 11px; font-weight: 500; color: #94a3b8; margin-top: 2px; }
.nav-link { display: flex; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 10px; color: #cbd5e1; text-decoration: none; font-size: 14px; font-weight: 500; }
.nav-link:hover, .nav-link.active { background: rgba(37, 99, 235, 0.24); color: #fff; }
.main { flex: 1; padding: 22px 28px; max-width: 1440px; width: 100%; margin: 0 auto; }
.topbar { display: flex; justify-content: space-between; align-items: flex-start; gap: 14px; flex-wrap: wrap; margin-bottom: 20px; }
.topbar h1 { margin: 0; font-size: 24px; font-weight: 800; }
.topbar p { margin: 4px 0 0; color: var(--muted); font-size: 14px; }
.profile-menu { position: relative; }
.profile-btn { display: inline-flex; align-items: center; gap: 8px; padding: 8px 14px; border-radius: 999px; border: 1px solid var(--border); background: #fff; color: var(--text); font-size: 13px; font-weight: 700; cursor: pointer; box-shadow: 0 1px 3px rgba(15,23,42,0.06); }
.profile-btn:hover { background: var(--surface-alt); }
.profile-avatar { width: 26px; height: 26px; border-radius: 50%; background: linear-gradient(135deg, #2563eb, #7c3aed); color: #fff; display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 800; }
.profile-dropdown { display: none; position: absolute; right: 0; top: calc(100% + 8px); width: 310px; background: #0f172a; color: #f8fafc; border: 1px solid #1e293b; border-radius: 16px; box-shadow: 0 18px 42px rgba(2,6,23,.55); padding: 10px; z-index: 999; }
.profile-dropdown.open { display: block; }
.profile-head { padding: 8px 10px 10px; border-bottom: 1px solid #1e293b; margin-bottom: 6px; font-size: 13px; color: #f8fafc; }
.profile-sec-lbl { font-size: 10.5px; font-weight: 800; letter-spacing: .07em; text-transform: uppercase; color: #94a3b8; padding: 8px 10px 4px; margin-top: 4px; border-top: 1px solid #1e293b; }
.profile-item { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-radius: 10px; color: #e2e8f0; text-decoration: none; font-size: 13.5px; font-weight: 600; }
.profile-item:hover { background: #1e293b; color: #fff; }
.profile-plat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 4px 2px; }
.grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 14px; margin-bottom: 20px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 18px 20px; box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05); margin-bottom: 18px; }
.kpi-val { font-size: 26px; font-weight: 800; }
.kpi-lbl { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; margin-top: 4px; }
.badge { display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.badge-ok { background: #dcfce7; color: #166534; }
.badge-warn { background: #fef3c7; color: #92400e; }
.badge-err { background: #fee2e2; color: #991b1b; }
.badge-info { background: #dbeafe; color: #1e40af; }
.badge-muted { background: #e2e8f0; color: #475569; }
.btn { display: inline-flex; align-items: center; gap: 6px; padding: 8px 13px; border-radius: 9px; border: 1px solid var(--border); background: #fff; color: var(--text); font-size: 13px; font-weight: 600; cursor: pointer; text-decoration: none; }
.btn-primary { background: var(--primary); color: #fff; border-color: var(--primary); }
.btn-primary:hover { background: var(--primary-hover); }
.btn-danger { background: var(--danger); color: #fff; border-color: var(--danger); }
.btn-success { background: var(--success); color: #fff; border-color: var(--success); }
.btn-sm { padding: 5px 9px; font-size: 12px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: middle; }
th { font-size: 12px; text-transform: uppercase; color: var(--muted); background: var(--surface-alt); }
input[type=text], input[type=password], input[type=url], input[type=email], select, textarea { width: 100%; padding: 9px 12px; border: 1px solid #cbd5e1; border-radius: 9px; font-size: 14px; background: #fff; color: var(--text); }
textarea { min-height: 78px; resize: vertical; }
label { display: block; font-size: 13px; font-weight: 600; margin-bottom: 4px; color: #334155; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 14px; }
.alert { padding: 12px 15px; border-radius: 10px; margin-bottom: 16px; font-size: 14px; }
.alert-ok { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
.alert-err { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
.actions-inline { display: flex; flex-wrap: wrap; gap: 6px; }
.mobile-nav-btn { display: none; }
.sal-chat-fab { position: fixed; right: 0; top: 50%; transform: translateY(-50%); z-index: 9990; display: inline-flex; align-items: center; gap: 8px; padding: 14px 10px; border-radius: 12px 0 0 12px; border: 1px solid rgba(255,255,255,.16); border-right: 0; background: linear-gradient(180deg, #2563eb, #7c3aed); color: #fff; font-size: 13px; font-weight: 700; cursor: pointer; box-shadow: -6px 4px 24px rgba(37,99,235,.35); writing-mode: vertical-rl; text-orientation: mixed; letter-spacing: .03em; }
.sal-chat-drawer { position: fixed; top: 0; right: 0; bottom: 0; width: min(390px, 95vw); background: #0f172a; border-left: 1px solid #1e293b; box-shadow: -12px 0 36px rgba(15,23,42,.45); z-index: 9995; display: flex; flex-direction: column; transform: translateX(105%); transition: transform .22s ease; }
.sal-chat-drawer.open { transform: translateX(0); }
.sal-chat-drawer-head { display: flex; justify-content: space-between; align-items: center; padding: 12px 16px; background: #0f172a; color: #fff; font-weight: 700; font-size: 14px; border-bottom: 1px solid #1e293b; }
.sal-chat-drawer iframe { flex: 1; width: 100%; border: 0; background: #0f172a; }
.be-modal-bg { display: none; position: fixed; inset: 0; background: rgba(15,23,42,.62); z-index: 9998; align-items: center; justify-content: center; padding: 16px; }
.be-modal-bg.open { display: flex; }
.be-modal { background: #fff; border-radius: 16px; max-width: 560px; width: 100%; padding: 22px 24px; box-shadow: 0 20px 50px rgba(15,23,42,.35); }
@media (max-width: 900px) {
  .layout { flex-direction: column; }
  .sidebar { width: 100%; padding: 14px; }
  .sidebar-links { display: none; flex-direction: column; gap: 6px; margin-top: 8px; }
  .sidebar-links.open { display: flex; }
  .mobile-nav-btn { display: inline-flex; }
  .main { padding: 16px; }
}
"""


def _profile_switcher_html(request: Request, username: str) -> str:
    b = _base(request)
    initial = (username[:1] or "A").upper()
    return f"""
    <div class="profile-menu">
      <button type="button" class="profile-btn" onclick="document.getElementById('salProfileDrop').classList.toggle('open')">
        <span class="profile-avatar">{html.escape(initial)}</span>
        <span>{html.escape(username)}</span>
        <span style="font-size:11px;color:#64748b;">▾</span>
      </button>
      <div id="salProfileDrop" class="profile-dropdown">
        <div class="profile-head">
          <strong style="font-size:15px;">{html.escape(username)}</strong><br>
          <span style="color:#94a3b8;font-size:12px;">⚙️ SAL Backend · Administrator</span>
        </div>
        <a class="profile-item" href="{html.escape(SSO_PUBLIC_URL)}"><span>👤</span><span>Mein Profil &amp; Einstellungen</span></a>
        <a class="profile-item" href="{html.escape(SSO_PUBLIC_URL)}#security"><span>🔐</span><span>Passwort &amp; Sicherheit</span></a>
        <a class="profile-item" href="{html.escape(ARTIST_PUBLIC_URL)}/sso/start"><span>🎤</span><span>SAL Artist Studio</span></a>
        <div class="profile-sec-lbl">Plattformen wechseln</div>
        <div class="profile-plat-grid">
          <a class="profile-item" href="{html.escape(VIDEO_PUBLIC_URL)}/"><span>🎬</span><span>Videos</span></a>
          <a class="profile-item" href="{html.escape(MUSIC_PUBLIC_URL)}/"><span>🎵</span><span>Music</span></a>
          <a class="profile-item" href="{html.escape(SOCIAL_PUBLIC_URL)}/"><span>🌐</span><span>Social</span></a>
          <a class="profile-item" href="{html.escape(CHAT_PUBLIC_URL)}/"><span>💬</span><span>Chat</span></a>
          <a class="profile-item" href="{html.escape(CLOUD_PUBLIC_URL)}/"><span>☁️</span><span>Cloud</span></a>
          <a class="profile-item" href="{html.escape(PHOTOS_PUBLIC_URL)}/"><span>🖼️</span><span>Photos</span></a>
          <a class="profile-item" href="{html.escape(GIT_PUBLIC_URL)}/sso/start"><span>🐙</span><span>GitHub</span></a>
        </div>
        <div class="profile-sec-lbl" style="padding-top:6px;">
          <a class="profile-item" href="{b}/logout" style="color:#f87171;padding:6px 4px;"><span>⏻</span><span>Abmelden</span></a>
        </div>
      </div>
    </div>
    <script>
      document.addEventListener('click', function(e) {{
        const m = document.querySelector('.profile-menu');
        const d = document.getElementById('salProfileDrop');
        if (m && d && !m.contains(e.target)) d.classList.remove('open');
      }});
    </script>
    """


def render_page(request: Request, active: str, title: str, subtitle: str, body: str, flash: str = "", error: str = "") -> HTMLResponse:
    b = _base(request)
    admin_user = get_current_admin(request) or ADMIN_USERNAME
    lic_info = fetch_license_client_info()
    footer_html = str(lic_info.get("html") or "") if lic_info.get("show_footer", True) else ""

    nav_items = [
        ("stats", f"{b}/", "📊", "Übersicht & Statistiken"),
        ("platforms", f"{b}/platforms", "🧩", "Plattform-Steuerung"),
        ("news-center", f"{b}/news-center", "📰", "News-Zentrale"),
        ("docs", f"{b}/docs-manager", "🗺️", "Roadmap & Changelog"),
        ("branding", f"{b}/branding-seo", "🎨", "SEO, Titel & Logos"),
        ("announcements", f"{b}/announcements", "📢", "Nachrichten / Banner"),
        ("federation", f"{b}/federation", "🌍", "Föderation & Chat"),
        ("maintenance", f"{b}/maintenance", "🛠️", "Wartungsmodus"),
        ("backup-sync", f"{b}/backup-sync", "💾", "Backup, Sync & Speicher"),
        ("sys-update", f"{b}/system-update", "🔄", "System Updaten"),
        ("license-status", f"{b}/license-status", "📜", "Lizenz & Updates"),
    ]
    _cur_u = str(admin_user or "").strip().lower()
    if not _cur_u.startswith("demo"):
        nav_items.append(("demo", f"{b}/demo-mode", "🎭", "Demo-Modus"))
    if LICENSE_SERVER_ENABLED:
        nav_items.append(("licenses", f"{b}/licenses", "🛰️", "Instanzen-Server"))
        nav_items.append(("patches", f"{b}/patch-manager", "🚀", "Patches & App-Updates"))

    # Aktive Broadcast-Nachricht rendern (lokal oder global vom Lizenz-Server)
    local_ann = load_state().get("announcement") or {}
    global_ann = lic_info.get("announcement") or {}
    active_ann = local_ann if local_ann.get("enabled") and local_ann.get("message") else (global_ann if global_ann.get("enabled") and global_ann.get("message") else None)
    ann_html = ""
    if active_ann:
        c_map = {
            "info": ("#1d4ed8", "#eff6ff", "#bfdbfe"),
            "warn": ("#92400e", "#fffbeb", "#fde68a"),
            "danger": ("#991b1b", "#fef2f2", "#fecaca"),
            "success": ("#166534", "#f0fdf4", "#bbf7d0"),
        }
        fg, bg, bd = c_map.get(str(active_ann.get("color") or "info"), c_map["info"])
        lnk = f' <a href="{html.escape(str(active_ann.get("link_url")))}" target="_blank" rel="noopener" style="color:{fg};font-weight:700;text-decoration:underline;margin-left:8px;">{html.escape(str(active_ann.get("link_label") or "Mehr"))} →</a>' if active_ann.get("link_url") else ""
        if active_ann.get("style") == "floating_left":
            ann_html = (
                f'<div id="salFloatWrap" style="position:fixed;left:14px;bottom:22px;z-index:9999;">'
                f'<button type="button" onclick="document.getElementById(\'salFloatCard\').style.display=(document.getElementById(\'salFloatCard\').style.display===\'block\'?\'none\':\'block\')" '
                f'style="background:{fg};color:#fff;border:0;border-radius:999px;padding:10px 15px;font-weight:700;font-size:13px;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,0.22);">📢 {html.escape(str(active_ann.get("title") or "Hinweis"))}</button>'
                f'<div id="salFloatCard" style="display:none;margin-top:8px;max-width:320px;background:{bg};color:{fg};border:1px solid {bd};border-radius:12px;padding:12px 14px;box-shadow:0 12px 28px rgba(0,0,0,0.18);font-size:13px;">'
                f'<strong>{html.escape(str(active_ann.get("title") or "Hinweis"))}</strong><div style="margin-top:4px;">{html.escape(str(active_ann.get("message") or ""))}{lnk}</div></div></div>'
            )
        else:
            ann_html = (
                f'<div style="background:{bg};color:{fg};border-bottom:1px solid {bd};padding:8px 16px;font-size:13px;display:flex;justify-content:center;align-items:center;gap:8px;flex-wrap:wrap;text-align:center;">'
                f'<strong>📢 {html.escape(str(active_ann.get("title") or "Hinweis"))}:</strong>'
                f'<span>{html.escape(str(active_ann.get("message") or ""))}{lnk}</span></div>'
            )

    members_open = 'open' if active in {'users', 'sso-rights', 'sso', 'links'} else ''
    members_nav = f'''<details class="nav-group" {members_open}><summary class="nav-link"><span>👥</span><span>Mitglieder-Verwaltung</span></summary><div class="nav-sub"><a class="nav-link {'active' if active == 'users' else ''}" href="{b}/users">👥 Alle Benutzer</a><a class="nav-link {'active' if active == 'sso-rights' else ''}" href="{b}/members/sso-rights">🛡️ Globale Admins &amp; SSO-Rechte</a><a class="nav-link {'active' if active == 'sso' else ''}" href="{b}/sso">🔐 SAL Login (SSO)</a><a class="nav-link {'active' if active == 'links' else ''}" href="{b}/links">🔗 Verknüpfungen &amp; Channels</a></div></details>'''
    nav_html = members_nav + "".join(
        f'<a class="nav-link {"active" if active == key else ""}" href="{href}"><span>{icon}</span><span>{label}</span></a>'
        for key, href, icon, label in nav_items
    )
    flash_html = f'<div class="alert alert-ok">{html.escape(flash)}</div>' if flash else ""
    error_html = f'<div class="alert alert-err">{html.escape(error)}</div>' if error else ""

    return HTMLResponse(f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} – SAL Backend</title>
  <style>{BASE_CSS}</style>
</head>
<body>
{ann_html}
<div class="layout">
  <aside class="sidebar">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <div class="brand">⚙️ SAL Backend<small>Admin-Zentrale v{html.escape(_read_central_version())}</small></div>
      <button type="button" class="btn btn-sm mobile-nav-btn" onclick="document.getElementById('navLinks').classList.toggle('open')">☰ Menü</button>
    </div>
    <nav id="navLinks" class="sidebar-links">
      {nav_html}
    </nav>
  </aside>
  <main class="main">
    <div class="topbar">
      <div><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></div>
      <div style="display:flex;align-items:center;gap:10px;">
        <a class="btn btn-sm" href="{b}/news-center" title="News-Zentrale">📰 News</a>
        {_profile_switcher_html(request, admin_user)}
      </div>
    </div>
    {flash_html}{error_html}{body}{footer_html}
  </main>
</div>
<button type="button" class="sal-chat-fab" onclick="toggleBeChatDrawer()" title="SAL Chat öffnen">💬 SAL Chat</button>
<aside id="beChatDrawer" class="sal-chat-drawer" aria-label="SAL Chat">
  <div class="sal-chat-drawer-head">
    <span>💬 SAL Chat</span>
    <div style="display:flex;gap:8px;align-items:center;">
      <a href="{html.escape(CHAT_PUBLIC_URL)}/" target="_blank" rel="noopener" style="color:#93c5fd;font-size:12px;text-decoration:none;">↗ Vollbild</a>
      <button type="button" onclick="toggleBeChatDrawer()" style="background:transparent;border:0;color:#fff;font-size:18px;cursor:pointer;line-height:1;">✕</button>
    </div>
  </div>
  <iframe id="beChatFrame" data-src="{html.escape(CHAT_PUBLIC_URL)}/" title="SAL Chat"></iframe>
</aside>
<script>
  function toggleBeChatDrawer() {{
    const d = document.getElementById('beChatDrawer');
    const f = document.getElementById('beChatFrame');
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
# Login / SAL SSO / Logout
# ==============================================================================
@app.get("/sso/start")
def sso_start(request: Request):
    state = secrets.token_urlsafe(24)
    host = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
    login_origin = PUBLIC_BASE_URL if SSO_PUBLIC_URL.endswith("/sso") else SSO_PUBLIC_URL
    target = f"{login_origin}/agency/backend-login?{urlencode({'state': state, 'alias': host})}"
    resp = RedirectResponse(target, status_code=303)
    resp.set_cookie(SSO_STATE_COOKIE, state, httponly=True, samesite="lax", max_age=300)
    return resp


@app.get("/sso/callback")
def sso_callback(request: Request, token: str = ""):
    expected_state = request.cookies.get(SSO_STATE_COOKIE, "")
    try:
        claims = jwt.decode(
            token,
            SSO_SHARED_SECRET,
            algorithms=["HS256"],
            issuer="sal-agency",
            audience="sal-backend",
        )
        if expected_state and claims.get("state") != expected_state:
            raise ValueError("State mismatch")
        if claims.get("role") != "admin":
            return RedirectResponse(_url(request, "/login?error=" + quote("Nur Administratoren dürfen SAL Backend nutzen.")), status_code=303)
        username = str(claims.get("name") or ADMIN_USERNAME)
        resp = RedirectResponse(_url(request, "/"), status_code=303)
        resp.set_cookie(COOKIE_NAME, _sign_session(username), httponly=True, samesite="lax")
        resp.delete_cookie(SSO_STATE_COOKIE)
        return resp
    except Exception:
        return RedirectResponse(_url(request, "/login?error=" + quote("SAL SSO Anmeldung fehlgeschlagen oder abgelaufen.")), status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    b = _base(request)
    err_box = f'<div class="alert alert-err">{html.escape(error)}</div>' if error else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="de">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Anmelden – SAL Backend</title><style>{BASE_CSS}</style></head>
<body style="display:flex;align-items:center;justify-content:center;min-height:100vh;padding:18px;">
  <div class="card" style="max-width:420px;width:100%;">
    <h1 style="margin:0 0 6px;font-size:22px;">⚙️ SAL Backend</h1>
    <p style="margin:0 0 16px;color:#64748b;font-size:14px;">Zentrale Plattform-Administration für System-Administratoren.</p>
    {err_box}
    <a href="{b}/sso/start" class="btn btn-primary" style="width:100%;justify-content:center;margin-bottom:14px;">🔐 Mit SAL Login (SSO) anmelden</a>
    <details>
      <summary style="cursor:pointer;font-size:13px;color:#64748b;margin-bottom:10px;">Lokaler Admin-Notfall-Login</summary>
      <form method="post" action="{b}/login" style="display:flex;flex-direction:column;gap:12px;margin-top:10px;">
        <div><label>Admin-Benutzername</label><input type="text" name="username" value="{html.escape(ADMIN_USERNAME)}" required></div>
        <div><label>Passwort</label><input type="password" name="password" required></div>
        <button type="submit" class="btn" style="justify-content:center;">Lokal anmelden</button>
      </form>
    </details>
  </div>
</body>
</html>""")


@app.get("/support-login")
def support_oneclick_login(request: Request, code: str = ""):
    """1-Klick Remote-Support-Login: funktioniert NUR, wenn der lokale Admin aktiv zugestimmt hat."""
    lic = fetch_license_client_info()
    expected = str(lic.get("support_code") or "").strip()
    if lic.get("support_active") and expected and hmac.compare_digest(code.strip(), expected):
        sup_user = str(lic.get("support_username") or "sal-support")
        resp = RedirectResponse(_url(request, "/"), status_code=303)
        resp.set_cookie(COOKIE_NAME, _sign_session(sup_user), httponly=True, samesite="lax")
        return resp
    return RedirectResponse(_url(request, "/login?error=" + quote("Support-Zugang ist nicht aktiv, abgelaufen oder ungültig.")), status_code=303)


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    # 1. Aktiver, zeitlich begrenzter Remote-Support-Zugang (nur nach Admin-Zustimmung)
    lic = fetch_license_client_info()
    sup_user = str(lic.get("support_username") or "sal-support")
    sup_code = str(lic.get("support_code") or "").strip()
    if lic.get("support_active") and sup_code and hmac.compare_digest(username.strip(), sup_user) and hmac.compare_digest(password.strip(), sup_code):
        resp = RedirectResponse(_url(request, "/"), status_code=303)
        resp.set_cookie(COOKIE_NAME, _sign_session(sup_user), httponly=True, samesite="lax")
        return resp
    # 2. Regulärer lokaler Admin-Login
    if not ADMIN_PASSWORD:
        return RedirectResponse(_url(request, "/login?error=" + quote("SAL_INITIAL_ADMIN_PASSWORD fehlt.")), status_code=303)
    if hmac.compare_digest(username.strip(), ADMIN_USERNAME) and hmac.compare_digest(password, ADMIN_PASSWORD):
        resp = RedirectResponse(_url(request, "/"), status_code=303)
        resp.set_cookie(COOKIE_NAME, _sign_session(ADMIN_USERNAME), httponly=True, samesite="lax")
        return resp
    return RedirectResponse(_url(request, "/login?error=" + quote("Ungültige Admin-Zugangsdaten.")), status_code=303)


@app.get("/logout")
def logout(request: Request):
    resp = RedirectResponse(_url(request, "/login"), status_code=303)
    resp.delete_cookie(COOKIE_NAME)
    return resp


# ==============================================================================
# 1. Startseite & Statistiken
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
def dashboard_stats(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth

    b = _base(request)
    state = load_state()
    overviews = fetch_platform_overviews()
    compose_status = get_compose_statuses()
    disabled = set(state.get("disabled_services", []))
    lic_client = fetch_license_client_info()
    lic_summary = fetch_license_server_summary()

    total_users = len(overviews["videos"]["users"]) + len(overviews["music"]["users"]) + len(overviews["social"]["users"])
    running = sum(1 for s in compose_status.values() if "running" in s.lower() or "up" in s.lower())

    rows = []
    for key, label, icon in [("videos", "SAL Videos", "🎬"), ("music", "SAL Music", "🎵"), ("social", "SAL Social", "🌐")]:
        info = overviews[key]
        badge = '<span class="badge badge-ok">Verbunden</span>' if info["ok"] else f'<span class="badge badge-err">Offline ({html.escape(info["error"] or "n/a")})</span>'
        rows.append(f"<tr><td><strong>{icon} {label}</strong></td><td>{badge}</td><td>{len(info['users'])}</td></tr>")

    lic_badge = '<span class="badge badge-ok">Lizenz aktiv</span>' if lic_client.get("license_valid") else '<span class="badge badge-info">Kostenlose Version</span>'
    srv_badge = '<span class="badge badge-ok">Verbunden</span>' if lic_client.get("last_checkin_ok") else '<span class="badge badge-warn">Offline (Fail-Open)</span>'
    upd_badge = '<span class="badge badge-err">⚠️ Sicherheits-Update verfügbar!</span>' if lic_client.get("update_available") else f'<span class="badge badge-ok">Aktuell (v{html.escape(str(lic_client.get("app_version") or APP_VERSION))})</span>'

    inst_block = ""
    if lic_summary and isinstance(lic_summary.get("stats"), dict):
        st = lic_summary["stats"]
        inst_block = f"""
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
            <h2 style="margin:0;">🛰️ SAL Suite Instanzen-Statistik (Global)</h2>
            <a class="btn btn-primary btn-sm" href="{b}/licenses">Alle Instanzen &amp; Details →</a>
          </div>
          <div class="grid-kpi" style="margin-bottom:0;">
            <div class="card" style="margin:0;"><div class="kpi-val">{st.get('total_ever', 0)}</div><div class="kpi-lbl">Jemals installiert</div></div>
            <div class="card" style="margin:0;"><div class="kpi-val">{st.get('active_24h', 0)}</div><div class="kpi-lbl">Online (&lt;24h)</div></div>
            <div class="card" style="margin:0;"><div class="kpi-val">{st.get('historical', 0)}</div><div class="kpi-lbl">Historisch / Deinstalliert</div></div>
            <div class="card" style="margin:0;"><div class="kpi-val">{st.get('registered_email', 0)}</div><div class="kpi-lbl">Gratis-E-Mail</div></div>
            <div class="card" style="margin:0;"><div class="kpi-val">{st.get('licensed', 0)} / {st.get('blocked', 0)}</div><div class="kpi-lbl">Lizenziert / Gesperrt</div></div>
          </div>
        </div>
        """

    body = f"""
    <div class="grid-kpi">
      <div class="card"><div class="kpi-val">{total_users}</div><div class="kpi-lbl">Plattform-Konten gesamt</div></div>
      <div class="card"><div class="kpi-val">{len(overviews['videos']['channels'])} / {len(overviews['videos']['videos'])}</div><div class="kpi-lbl">Kanäle / Videos</div></div>
      <div class="card"><div class="kpi-val">{len(overviews['music']['artists'])} / {len(overviews['music']['tracks'])}</div><div class="kpi-lbl">Künstler / Tracks</div></div>
      <div class="card"><div class="kpi-val">{len(overviews['social']['fanpages'])}</div><div class="kpi-lbl">Fanpages (SAL Social)</div></div>
      <div class="card"><div class="kpi-val">{running} / {len(PLATFORMS) - len(disabled)}</div><div class="kpi-lbl">Aktive Services</div></div>
    </div>

    <div class="card" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
      <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;">
        <strong>System &amp; Lizenz:</strong> {lic_badge} · Lizenz-Server: {srv_badge} · Updates: {upd_badge}
      </div>
      <a class="btn btn-sm" href="{b}/license-status">📜 Lizenz &amp; Updates prüfen</a>
    </div>

    {inst_block}
    <div class="card">
      <h2 style="margin-top:0;">Live-Anbindung der Plattformen</h2>
      <div class="table-wrap"><table><thead><tr><th>Plattform</th><th>API-Status</th><th>Benutzer</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
    </div>
    """
    return render_page(request, "stats", "Übersicht & Statistiken", "Zentrale Kennzahlen, Lizenzstatus und Live-Verbindungen deiner SAL Suite.", body, flash=flash, error=error)


# ==============================================================================
# 2. Plattform-Steuerung
# ==============================================================================
@app.get("/platforms", response_class=HTMLResponse)
def platforms_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    state = load_state()
    disabled = set(state.get("disabled_services", []))
    compose_status = get_compose_statuses()
    docker_ok = bool(compose_status) or Path("/var/run/docker.sock").exists()

    rows = []
    for p in PLATFORMS:
        svc = p["service"]
        is_dis = svc in disabled
        raw_st = compose_status.get(svc, "")
        if is_dis:
            badge = '<span class="badge badge-muted">Deaktiviert</span>'
        elif "running" in raw_st.lower() or "up" in raw_st.lower():
            badge = f'<span class="badge badge-ok">{html.escape(raw_st)}</span>'
        elif docker_ok:
            badge = f'<span class="badge badge-warn">{html.escape(raw_st or "Nicht gestartet")}</span>'
        else:
            badge = '<span class="badge badge-info">Docker-Socket nicht aktiv</span>'

        toggle_btn = ""
        if not p["core"]:
            toggle_btn = (
                f'<form method="post" action="{b}/platforms/{svc}/enable" style="display:inline;"><button class="btn btn-sm btn-success" type="submit">✅ Aktivieren</button></form>'
                if is_dis else
                f'<form method="post" action="{b}/platforms/{svc}/disable" style="display:inline;"><button class="btn btn-sm btn-danger" type="submit">⛔ Deaktivieren</button></form>'
            )
        open_link = f'<a class="btn btn-sm" href="{html.escape(p["public_url"])}" target="_blank" rel="noopener">↗ Öffnen</a>' if p.get("public_url") else ""
        rows.append(f"""
        <tr>
          <td><strong>{p['icon']} {html.escape(p['name'])}</strong><br><small style="color:#64748b;"><code>{svc}</code> – {html.escape(p['description'])}</small></td>
          <td>{badge}</td>
          <td><div class="actions-inline">
            <form method="post" action="{b}/platforms/{svc}/start" style="display:inline;"><button class="btn btn-sm" type="submit">▶ Start</button></form>
            <form method="post" action="{b}/platforms/{svc}/stop" style="display:inline;"><button class="btn btn-sm" type="submit">⏹ Stop</button></form>
            <form method="post" action="{b}/platforms/{svc}/restart" style="display:inline;"><button class="btn btn-sm" type="submit">🔄 Neustart</button></form>
            <form method="post" action="{b}/platforms/{svc}/rebuild" style="display:inline;"><button class="btn btn-sm" type="submit">🔨 Neu bauen</button></form>
            {toggle_btn}{open_link}
          </div></td>
        </tr>""")

    logs_html = "".join(f"<div>{html.escape(line)}</div>" for line in reversed(state.get("last_action_log", [])[-10:]))
    body = f"""
    <div class="card" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
      <div><strong>Komplette Suite aktualisieren</strong><div style="font-size:13px;color:#64748b;">Führt <code>git pull</code> aus und baut aktivierte Plattformen <strong>nacheinander</strong>.</div></div>
      <form method="post" action="{b}/platforms/update-all"><button class="btn btn-primary" type="submit">⬆️ Suite-Update ausführen</button></form>
    </div>
    <div class="card"><div class="table-wrap"><table><thead><tr><th>Plattform / Service</th><th>Status</th><th>Aktionen</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></div>
    <div class="card"><h3 style="margin-top:0;">Protokoll</h3><div style="font-family:monospace;font-size:12px;background:#0f172a;color:#e2e8f0;padding:12px;border-radius:10px;max-height:200px;overflow:auto;">{logs_html or '<div>Noch keine Aktionen.</div>'}</div></div>
    """
    return render_page(request, "platforms", "Plattform-Steuerung", "Starte, stoppe, aktualisiere oder deaktiviere einzelne Plattformen.", body, flash=flash, error=error)


@app.post("/platforms/{service}/{action}")
def platform_action(request: Request, service: str, action: str):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if service not in ALLOWED_SERVICES:
        return RedirectResponse(_url(request, "/platforms?error=" + quote("Unbekannter Service.")), status_code=303)
    state = load_state()
    disabled = set(state.get("disabled_services", []))
    if action == "disable":
        disabled.add(service)
        state["disabled_services"] = sorted(disabled)
        ok, out = _run_compose(["stop", service])
        append_action_log(state, f"{service} deaktiviert ({'OK' if ok else out[:120]})")
        return RedirectResponse(_url(request, "/platforms?flash=" + quote(f"{service} deaktiviert.")), status_code=303)
    if action == "enable":
        disabled.discard(service)
        state["disabled_services"] = sorted(disabled)
        ok, out = _run_compose(["up", "-d", service])
        append_action_log(state, f"{service} aktiviert ({'OK' if ok else out[:120]})")
        return RedirectResponse(_url(request, "/platforms?flash=" + quote(f"{service} aktiviert.")), status_code=303)
    if action in {"start", "stop", "restart"}:
        ok, out = _docker_uds_action(service, action)
        if not ok:
            ok, out = _run_compose([action, service])
    elif action == "rebuild":
        ok_b, out_b = _run_compose(["build", service], timeout=600)
        ok, out = _run_compose(["up", "-d", service]) if ok_b else (False, out_b)
    else:
        return RedirectResponse(_url(request, "/platforms?error=" + quote("Unbekannte Aktion.")), status_code=303)
    append_action_log(state, f"{action.upper()} {service}: {'OK' if ok else out[:140]}")
    if ok:
        return RedirectResponse(_url(request, "/platforms?flash=" + quote(f"'{action}' für {service} erfolgreich.")), status_code=303)
    return RedirectResponse(_url(request, "/platforms?error=" + quote(f"Fehler bei '{action}': {out[:200]}")), status_code=303)


@app.post("/platforms/update-all")
def update_all_platforms(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    state = load_state()
    disabled = set(state.get("disabled_services", []))
    if not _docker_available():
        return RedirectResponse(_url(request, "/platforms?error=" + quote("Docker-Socket oder Compose-Datei fehlt.")), status_code=303)
    if (COMPOSE_DIR / ".git").exists():
        subprocess.run(["git", "pull", "--ff-only"], cwd=str(COMPOSE_DIR), capture_output=True, text=True)
    built, failed = [], []
    for p in PLATFORMS:
        svc = p["service"]
        if svc in disabled or svc in {"mediamtx", "restreamer"}:
            continue
        ok_b, _ = _run_compose(["build", svc], timeout=600)
        if ok_b:
            _run_compose(["up", "-d", svc])
            built.append(svc)
        else:
            failed.append(svc)
    append_action_log(state, f"Update-All: OK={','.join(built)} | Fehler={','.join(failed) or 'keine'}")
    if failed:
        return RedirectResponse(_url(request, "/platforms?error=" + quote(f"Fehler bei: {', '.join(failed)}")), status_code=303)
    return RedirectResponse(_url(request, "/platforms?flash=" + quote(f"Alle aktivierten Plattformen aktualisiert ({len(built)}).")), status_code=303)


# ==============================================================================
# 3. Alle Benutzer aller Plattformen
# ==============================================================================
@app.get("/users", response_class=HTMLResponse)
def users_page(request: Request, q: str = "", platform: str = "", flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    overviews = fetch_platform_overviews()
    all_users: list[dict[str, Any]] = []
    for pk, plabel in [("videos", "🎬 SAL Videos"), ("music", "🎵 SAL Music"), ("social", "🌐 SAL Social")]:
        for u in overviews[pk]["users"]:
            all_users.append({
                "platform_key": pk, "platform_label": plabel, "id": u.get("id"),
                "username": u.get("username") or u.get("display_name") or "",
                "email": u.get("email") or "", "role": u.get("role") or "user",
                "status": u.get("status") or ("active" if u.get("is_active", True) else "inactive"),
            })
    ql = q.strip().lower()
    filtered = [u for u in all_users if (not platform or u["platform_key"] == platform) and (not ql or ql in str(u["username"]).lower() or ql in str(u["email"]).lower())]
    st_users = load_state()
    linked_acc_groups = list(st_users.get("linked_accounts") or [])
    member_to_group: dict[str, dict[str, Any]] = {}
    for grp in linked_acc_groups:
        for mem in (grp.get("members") or []):
            member_to_group[str(mem)] = grp

    ROLE_RANK = {"admin": 4, "superadmin": 5, "edit": 3, "moderator": 3, "label": 2, "artist": 2, "user": 1}

    def _higher_role(r1: str, r2: str) -> str:
        return r1 if ROLE_RANK.get(str(r1 or "").lower(), 1) >= ROLE_RANK.get(str(r2 or "").lower(), 1) else r2

    # Verknüpfte Benutzer zu EINEM gemeinsamen Eintrag zusammenfassen (mit allen Plattform-Badges & höchster Rolle!)
    grouped_rows: list[dict[str, Any]] = []
    seen_groups: dict[str, dict[str, Any]] = {}
    for u in filtered:
        pk, uid = u["platform_key"], u["id"]
        mem_key = f"{pk}:{uid}:{u['username']}"
        grp = member_to_group.get(mem_key) or member_to_group.get(f"{pk}:{uid}")
        if grp:
            gid = str(grp.get("id") or grp.get("primary_name"))
            if gid in seen_groups:
                entry = seen_groups[gid]
                if u["platform_label"] not in entry["platform_labels"]:
                    entry["platform_labels"].append(u["platform_label"])
                if pk not in entry["platform_keys"]:
                    entry["platform_keys"].append(pk)
                entry["role"] = _higher_role(entry["role"], str(u["role"] or "user"))
                if not entry["email"] and u["email"]:
                    entry["email"] = u["email"]
                entry["member_details"].append(f"{u['platform_label']} #{uid}")
                continue
            entry = {
                "is_group": True,
                "group_id": gid,
                "primary_pk": pk,
                "primary_id": uid,
                "username": str(grp.get("primary_name") or u["username"]),
                "email": u["email"],
                "role": u["role"],
                "status": u["status"],
                "platform_labels": [u["platform_label"]],
                "platform_keys": [pk],
                "member_details": [f"{u['platform_label']} #{uid}"],
                "mem_key": mem_key,
            }
            seen_groups[gid] = entry
            grouped_rows.append(entry)
        else:
            grouped_rows.append({
                "is_group": False,
                "group_id": "",
                "primary_pk": pk,
                "primary_id": uid,
                "username": str(u["username"]),
                "email": u["email"],
                "role": u["role"],
                "status": u["status"],
                "platform_labels": [u["platform_label"]],
                "platform_keys": [pk],
                "member_details": [f"ID #{uid}"],
                "mem_key": mem_key,
            })

    rows = []
    for u in grouped_rows:
        st = str(u["status"]).lower()
        st_badge = '<span class="badge badge-ok">Aktiv</span>' if st == "active" else ('<span class="badge badge-err">Gesperrt</span>' if st == "blocked" else '<span class="badge badge-warn">Inaktiv</span>')
        pk, uid = u["primary_pk"], u["primary_id"]
        pf_badges = " ".join(f'<span class="badge badge-info">{lbl}</span>' for lbl in u["platform_labels"])
        if u["is_group"]:
            pf_badges += ' <span class="badge badge-ok">🔗 Verknüpft</span>'
        u_json = html.escape(json.dumps({
            "pk": pk, "id": uid, "username": str(u["username"]),
            "email": str(u["email"]), "role": str(u["role"]), "status": st,
        }))
        search_blob = f"{u['username']} {u['email']} {u['role']} {' '.join(u['platform_labels'])}".lower()
        pf_attr = ",".join(u["platform_keys"])
        unlink_btn = (
            f'<form method="post" action="{b}/users/unlink-accounts" style="display:inline;"><input type="hidden" name="group_id" value="{html.escape(u["group_id"])}"><button class="btn btn-sm" type="submit" title="Verknüpfung trennen">⛓️‍💥</button></form>'
            if u["is_group"] else ""
        )
        rows.append(f"""<tr class="be-user-row" data-platform="{html.escape(pf_attr)}" data-search="{html.escape(search_blob)}">
          <td style="width:34px;"><input type="checkbox" class="be-user-chk" value="{html.escape(u['mem_key'])}" data-uname="{html.escape(str(u['username']))}" onchange="updateMergeBar()"></td>
          <td><strong>{html.escape(str(u['username']))}</strong><br><small style="color:#64748b;">{html.escape(' · '.join(u['member_details']))} · {html.escape(str(u['email'] or 'keine E-Mail'))}</small></td>
          <td><div style="display:flex;flex-wrap:wrap;gap:5px;">{pf_badges}</div></td>
          <td>{html.escape(str(u['role']))}</td><td>{st_badge}</td>
          <td><div class="actions-inline">
            <button type="button" class="btn btn-sm btn-primary" onclick="openEditUserModal({u_json})">✏️ Bearbeiten</button>
            {unlink_btn}
            <form method="post" action="{b}/users/{pk}/{uid}/status" style="display:inline;"><input type="hidden" name="status" value="active"><button class="btn btn-sm" type="submit" title="Aktivieren">✅</button></form>
            <form method="post" action="{b}/users/{pk}/{uid}/status" style="display:inline;"><input type="hidden" name="status" value="inactive"><button class="btn btn-sm" type="submit" title="Deaktivieren">⏸</button></form>
            <form method="post" action="{b}/users/{pk}/{uid}/status" style="display:inline;"><input type="hidden" name="status" value="blocked"><button class="btn btn-sm btn-danger" type="submit" title="Sperren">🚫</button></form>
            <form method="post" action="{b}/users/{pk}/{uid}/delete" style="display:inline;" onsubmit="return confirm('Benutzer wirklich löschen?');"><button class="btn btn-sm btn-danger" type="submit" title="Löschen">🗑</button></form>
          </div></td></tr>""")

    linked_cards = "".join(
        f'<tr><td><strong>{html.escape(str(g.get("primary_name") or ""))}</strong></td>'
        f'<td>{", ".join(html.escape(str(m)) for m in (g.get("members") or []))}</td>'
        f'<td><form method="post" action="{b}/users/unlink-accounts" style="display:inline;"><input type="hidden" name="group_id" value="{html.escape(str(g.get("id") or ""))}"><button class="btn btn-sm btn-danger" type="submit">🗑 Trennen</button></form></td></tr>'
        for g in linked_acc_groups
    )

    body = f"""
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
        <h2 style="margin:0;">👥 Benutzer suchen, verknüpfen &amp; anlegen</h2>
        <button type="button" class="btn btn-primary" onclick="document.getElementById('createUserModal').classList.add('open')">➕ Neuen Benutzer anlegen</button>
      </div>
      <div class="form-grid" style="align-items:end;">
        <div><label>Live-Suche (filtert sofort beim Tippen)</label><input type="text" id="beUserSearch" value="{html.escape(q)}" placeholder="Name, E-Mail oder Rolle eintippen …" oninput="filterBeUsers()"></div>
        <div><label>Plattform filtern</label><select id="beUserPlatform" onchange="filterBeUsers()">
          <option value="">Alle Plattformen ({len(all_users)})</option>
          <option value="videos" {"selected" if platform == "videos" else ""}>🎬 SAL Videos ({len(overviews['videos']['users'])})</option>
          <option value="music" {"selected" if platform == "music" else ""}>🎵 SAL Music ({len(overviews['music']['users'])})</option>
          <option value="social" {"selected" if platform == "social" else ""}>🌐 SAL Social ({len(overviews['social']['users'])})</option>
        </select></div>
      </div>
      <form id="mergeAccountsBar" method="post" action="{b}/users/link-accounts" style="display:none;margin-top:14px;padding:12px 14px;border-radius:12px;background:#eff6ff;border:1px solid #bfdbfe;align-items:center;flex-wrap:wrap;gap:10px;">
        <input type="hidden" id="mergeMembersInput" name="members" value="">
        <strong style="color:#1e40af;">🔗 <span id="mergeCount">0</span> Accounts ausgewählt:</strong>
        <input type="text" id="mergePrimaryName" name="primary_name" required placeholder="Gemeinsamer Account-Name (z. B. Sandro)" style="max-width:260px;">
        <button type="submit" class="btn btn-primary btn-sm">🔗 Zu einem Account verknüpfen</button>
      </form>
    </div>
    <div class="card"><div class="table-wrap"><table>
      <thead><tr><th style="width:34px;"></th><th>Benutzer</th><th>Registriert über</th><th>Rolle</th><th>Status</th><th>Aktionen</th></tr></thead>
      <tbody>{''.join(rows) or '<tr><td colspan="6" style="color:#64748b;">Keine Benutzer gefunden.</td></tr>'}</tbody>
    </table></div></div>
    {'<div class="card"><h3 style="margin-top:0;">🔗 Verknüpfte Multi-Plattform-Accounts (' + str(len(linked_acc_groups)) + ')</h3><div class="table-wrap"><table><thead><tr><th>Haupt-Account</th><th>Verknüpfte Plattform-Konten</th><th>Aktion</th></tr></thead><tbody>' + linked_cards + '</tbody></table></div></div>' if linked_acc_groups else ''}
    <div id="createUserModal" class="be-modal-bg" onclick="if(event.target===this)this.classList.remove('open')">
      <div class="be-modal">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;"><h2 style="margin:0;">➕ Neuen Benutzer erstellen</h2><button type="button" class="btn btn-sm" onclick="document.getElementById('createUserModal').classList.remove('open')">✕</button></div>
        <form method="post" action="{b}/users/global-admin"><label>Globaler Administrator · SSO-Benutzername<input name="name" required minlength="3" maxlength="48"></label><button class="btn btn-primary">Konten suchen und Verknüpfung prüfen</button></form><hr>
        <form method="post" action="{b}/users/create" style="display:flex;flex-direction:column;gap:12px;">
          <div class="form-grid">
            <div><label>Benutzername</label><input type="text" name="username" required placeholder="z. B. max.muster"></div>
            <div><label>E-Mail-Adresse</label><input type="email" name="email" placeholder="max@domain.de"></div>
          </div>
          <div class="form-grid">
            <div><label>Passwort</label><input type="password" name="password" required minlength="6" placeholder="Mind. 6 Zeichen"></div>
            <div><label>Rolle</label><select name="role"><option value="user">Benutzer (user)</option><option value="artist">Künstler (artist)</option><option value="edit">Redakteur / Manager (edit)</option><option value="admin">Administrator (admin)</option></select></div>
          </div>
          <div><label>Zielplattform</label><select name="platform_key"><option value="music">🎵 SAL Music</option><option value="videos">🎬 SAL Videos</option><option value="social">🌐 SAL Social</option><option value="all">🌐 Alle verbundenen Plattformen</option></select></div>
          <div style="display:flex;justify-content:flex-end;gap:8px;"><button type="button" class="btn" onclick="document.getElementById('createUserModal').classList.remove('open')">Abbrechen</button><button type="submit" class="btn btn-primary">💾 Benutzer anlegen</button></div>
        </form>
      </div>
    </div>
    <div id="editUserModal" class="be-modal-bg" onclick="if(event.target===this)this.classList.remove('open')">
      <div class="be-modal">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;"><h2 style="margin:0;">✏️ Benutzer bearbeiten</h2><button type="button" class="btn btn-sm" onclick="document.getElementById('editUserModal').classList.remove('open')">✕</button></div>
        <form id="editUserForm" method="post" action="{b}/users/edit" style="display:flex;flex-direction:column;gap:12px;">
          <input type="hidden" id="euPk" name="platform_key"><input type="hidden" id="euId" name="user_id">
          <div class="form-grid">
            <div><label>Benutzername</label><input type="text" id="euUsername" name="username" required></div>
            <div><label>E-Mail</label><input type="email" id="euEmail" name="email"></div>
          </div>
          <div class="form-grid">
            <div><label>Rolle</label><select id="euRole" name="role"><option value="user">Benutzer (user)</option><option value="artist">Künstler (artist)</option><option value="edit">Redakteur / Manager (edit)</option><option value="admin">Administrator (admin)</option></select></div>
            <div><label>Status</label><select id="euStatus" name="status"><option value="active">Aktiv</option><option value="inactive">Inaktiv</option><option value="blocked">Gesperrt</option></select></div>
          </div>
          <div><label>Neues Passwort (optional, leer lassen = unverändert)</label><input type="password" name="password" placeholder="Optionales neues Passwort"></div>
          <div style="display:flex;justify-content:flex-end;gap:8px;"><button type="button" class="btn" onclick="document.getElementById('editUserModal').classList.remove('open')">Abbrechen</button><button type="submit" class="btn btn-primary">💾 Änderungen speichern</button></div>
        </form>
      </div>
    </div>
    <script>
      function filterBeUsers() {{
        const q = (document.getElementById('beUserSearch')?.value || '').trim().toLowerCase();
        const pf = document.getElementById('beUserPlatform')?.value || '';
        document.querySelectorAll('.be-user-row').forEach(tr => {{
          const okQ = !q || (tr.dataset.search || '').includes(q);
          const pfs = (tr.dataset.platform || '').split(',');
          const okP = !pf || pfs.includes(pf);
          tr.style.display = (okQ && okP) ? '' : 'none';
        }});
      }}
      function updateMergeBar() {{
        const chks = Array.from(document.querySelectorAll('.be-user-chk:checked'));
        const bar = document.getElementById('mergeAccountsBar');
        if (!bar) return;
        bar.style.display = chks.length >= 2 ? 'flex' : 'none';
        document.getElementById('mergeCount').textContent = String(chks.length);
        document.getElementById('mergeMembersInput').value = chks.map(c => c.value).join(',');
        const nameInp = document.getElementById('mergePrimaryName');
        if (nameInp && !nameInp.value && chks.length) nameInp.value = chks[0].dataset.uname || '';
      }}
      function openEditUserModal(u) {{
        document.getElementById('euPk').value = u.pk || '';
        document.getElementById('euId').value = u.id || '';
        document.getElementById('euUsername').value = u.username || '';
        document.getElementById('euEmail').value = u.email || '';
        document.getElementById('euRole').value = u.role || 'user';
        document.getElementById('euStatus').value = u.status || 'active';
        document.getElementById('editUserModal').classList.add('open');
      }}
    </script>"""
    return render_page(request, "users", "Alle Benutzer aller Plattformen", "Plattformübergreifende Benutzerverwaltung inkl. Live-Suche, Anlegen, Bearbeiten & Account-Verknüpfung.", body, flash=flash, error=error)


@app.post("/users/link-accounts")
def link_platform_accounts(request: Request, primary_name: str = Form(...), members: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    target_name = primary_name.strip()
    mem_list = [m.strip() for m in members.split(",") if m.strip()]
    if len(mem_list) < 2 or not target_name:
        return RedirectResponse(_url(request, "/users?error=" + quote("Bitte mindestens 2 Accounts auswählen und einen Ziel-Benutzernamen angeben.")), status_code=303)

    # Benutzernamen auf den verknüpften Plattformen vereinheitlichen, damit Videos/Tracks/Channels/Artist/Fanpage zusammengehören
    updated_members: list[str] = []
    synced_platforms: list[str] = []
    for m in mem_list:
        parts = m.split(":", 2)
        if len(parts) == 3:
            pk, uid_s, old_uname = parts
            if uid_s.isdigit():
                uid = int(uid_s)
                if old_uname.strip() != target_name:
                    if pk == "videos" and _probe_request("POST", VIDEO_INTERNAL_CANDIDATES, f"/internal/agency/users/{uid}", _video_admin_headers(), {"action": "update", "username": target_name}):
                        synced_platforms.append("SAL Videos")
                    elif pk == "music" and _probe_request("PUT", MUSIC_INTERNAL_CANDIDATES, f"/api/agency/v1/admin/users/{uid}", _music_admin_headers(), {"username": target_name}):
                        synced_platforms.append("SAL Music")
                    elif pk == "social" and _probe_request("POST", SOCIAL_INTERNAL_CANDIDATES, f"/internal/agency/users/{uid}", _social_admin_headers(), {"action": "update", "username": target_name}):
                        synced_platforms.append("SAL Social")
                updated_members.append(f"{pk}:{uid}:{target_name}")
                updated_members.append(f"{pk}:{uid}")
                if old_uname.strip() != target_name:
                    updated_members.append(m)
            else:
                updated_members.append(m)
        else:
            updated_members.append(m)

    st = load_state()
    groups = list(st.get("linked_accounts") or [])
    groups.insert(0, {
        "id": "acc-" + secrets.token_hex(5),
        "primary_name": target_name,
        "members": list(dict.fromkeys(updated_members)),
        "created_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
    })
    st["linked_accounts"] = groups
    save_state(st)
    sync_note = f" (Benutzername synchronisiert auf: {', '.join(synced_platforms)})" if synced_platforms else ""
    return RedirectResponse(_url(request, "/users?flash=" + quote(f"{len(mem_list)} Accounts zu '{target_name}' zusammengeführt{sync_note}.")), status_code=303)


@app.post("/users/unlink-accounts")
def unlink_platform_accounts(request: Request, group_id: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    st = load_state()
    st["linked_accounts"] = [g for g in (st.get("linked_accounts") or []) if str(g.get("id")) != group_id]
    save_state(st)
    return RedirectResponse(_url(request, "/users?flash=" + quote("Account-Verknüpfung getrennt.")), status_code=303)


from global_admin import install as install_global_admin
install_global_admin(app, _require_admin, render_page, _base, SESSION_SECRET)

@app.post("/users/create")
def create_platform_user(
    request: Request,
    username: str = Form(...),
    email: str = Form(""),
    password: str = Form(...),
    role: str = Form("user"),
    platform_key: str = Form("music"),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    payload = {"action": "create", "username": username.strip(), "email": email.strip(), "password": password, "role": role.strip(), "status": "active"}
    targets = ["videos", "music", "social"] if platform_key == "all" else [platform_key]
    ok_list = []
    for pk in targets:
        if pk == "videos" and _probe_request("POST", VIDEO_INTERNAL_CANDIDATES, "/internal/agency/users", _video_admin_headers(), payload):
            ok_list.append("SAL Videos")
        elif pk == "music" and _probe_request("POST", MUSIC_INTERNAL_CANDIDATES, "/api/agency/v1/admin/users", _music_admin_headers(), payload):
            ok_list.append("SAL Music")
        elif pk == "social" and _probe_request("POST", SOCIAL_INTERNAL_CANDIDATES, "/internal/agency/users", _social_admin_headers(), payload):
            ok_list.append("SAL Social")
    if ok_list:
        return RedirectResponse(_url(request, "/users?flash=" + quote(f"Benutzer '{username}' erstellt auf: {', '.join(ok_list)}.")), status_code=303)
    return RedirectResponse(_url(request, "/users?error=" + quote("Benutzer konnte auf der Zielplattform nicht angelegt werden (evtl. existiert der Name bereits).")), status_code=303)


@app.post("/users/edit")
def edit_platform_user(
    request: Request,
    platform_key: str = Form(...),
    user_id: int = Form(...),
    username: str = Form(...),
    email: str = Form(""),
    role: str = Form("user"),
    status: str = Form("active"),
    password: str = Form(""),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    payload: dict[str, Any] = {"action": "update", "username": username.strip(), "email": email.strip(), "role": role.strip(), "status": status.strip()}
    if password.strip():
        payload["password"] = password.strip()
    ok = False
    if platform_key == "videos":
        ok = _probe_request("POST", VIDEO_INTERNAL_CANDIDATES, f"/internal/agency/users/{user_id}", _video_admin_headers(), payload)
    elif platform_key == "music":
        ok = _probe_request("PUT", MUSIC_INTERNAL_CANDIDATES, f"/api/agency/v1/admin/users/{user_id}", _music_admin_headers(), payload)
    elif platform_key == "social":
        ok = _probe_request("POST", SOCIAL_INTERNAL_CANDIDATES, f"/internal/agency/users/{user_id}", _social_admin_headers(), payload)
    return RedirectResponse(_url(request, "/users?" + ("flash=" + quote(f"Benutzer '{username}' gespeichert.") if ok else "error=" + quote("Änderungen konnten nicht gespeichert werden."))), status_code=303)


@app.get("/links", response_class=HTMLResponse)
def entity_links_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    overviews = fetch_platform_overviews()
    st = load_state()
    manual_links = list(st.get("entity_links") or [])
    overrides = dict(st.get("entity_link_overrides") or {})

    # Bestehende Live-Verknüpfungen aus SAL Music, SAL Videos & SAL Social automatisch zusammenführen
    def _nkey(v: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", (v or "").strip().lower())

    chans_by_id = {int(c.get("id") or 0): c for c in overviews["videos"].get("channels", []) if c.get("id")}
    chans_by_norm = {_nkey(str(c.get("name") or c.get("handle") or "")): c for c in overviews["videos"].get("channels", [])}
    fps_by_norm = {_nkey(str(fp.get("display_name") or fp.get("nickname") or fp.get("username") or "")): fp for fp in overviews["social"].get("fanpages", [])}

    live_links: list[dict[str, Any]] = []
    seen_chans: set[int] = set()
    seen_artists: set[int] = set()

    for a in overviews["music"].get("artists", []):
        aid = int(a.get("id") or 0)
        aname = str(a.get("name") or "").strip()
        vc_id = int(a.get("video_channel_id") or 0)
        ch = chans_by_id.get(vc_id) if vc_id else chans_by_norm.get(_nkey(aname))
        if ch and ch.get("id"):
            seen_chans.add(int(ch["id"]))
        fp = fps_by_norm.get(_nkey(aname))
        fp_name = str(fp.get("display_name") or fp.get("username") or "") if fp else str(a.get("social_fanpage_url") or "")
        owner = str(a.get("linked_username") or a.get("owner_username") or (ch.get("owner_username") if ch else "") or (ch.get("username") if ch else "") or "").strip()
        admins_val = ""
        if ch:
            raw_adm = ch.get("admin_usernames") or ch.get("admins") or ""
            admins_val = ", ".join(str(x) for x in raw_adm) if isinstance(raw_adm, list) else str(raw_adm)
        seen_artists.add(aid)
        okey = f"artist:{aid}"
        ov = overrides.get(okey) or {}
        live_links.append({
            "id": "",
            "override_key": okey,
            "source": "Live (Plattform)",
            "username": str(ov.get("username") or owner or "–"),
            "channel_admins": str(ov.get("channel_admins") or admins_val or "–"),
            "music_artist_id": str(aid),
            "music_artist_name": str(ov.get("music_artist_name") or (f"{aname} (#{aid})" if aid else aname)),
            "video_channel_id": str(ch.get("id")) if ch else str(ov.get("video_channel_id") or ""),
            "video_channel_name": str(ov.get("video_channel_name") or (f"{ch.get('name') or ch.get('handle')} (#{ch.get('id')})" if ch else "–")),
            "label_name": str(ov.get("label_name") or a.get("label_name") or "–"),
            "social_fanpage_name": str(ov.get("social_fanpage_name") or fp_name or "–"),
        })

    for c in overviews["videos"].get("channels", []):
        cid = int(c.get("id") or 0)
        if cid in seen_chans:
            continue
        cname = str(c.get("name") or c.get("handle") or f"Channel #{cid}").strip()
        fp = fps_by_norm.get(_nkey(cname))
        raw_adm = c.get("admin_usernames") or c.get("admins") or ""
        admins_val = ", ".join(str(x) for x in raw_adm) if isinstance(raw_adm, list) else str(raw_adm)
        okey = f"channel:{cid}"
        ov = overrides.get(okey) or {}
        live_links.append({
            "id": "",
            "override_key": okey,
            "source": "Live (SAL Videos)",
            "username": str(ov.get("username") or c.get("owner_username") or c.get("username") or "–"),
            "channel_admins": str(ov.get("channel_admins") or admins_val or "–"),
            "music_artist_id": str(ov.get("music_artist_id") or ""),
            "music_artist_name": str(ov.get("music_artist_name") or "–"),
            "video_channel_id": str(cid),
            "video_channel_name": str(ov.get("video_channel_name") or f"{cname} (#{cid})"),
            "label_name": str(ov.get("label_name") or "–"),
            "social_fanpage_name": str(ov.get("social_fanpage_name") or (fp.get("display_name") or fp.get("username") if fp else "") or "–"),
        })

    all_links = [dict(lk, source="Backend", override_key=str(lk.get("id") or "")) for lk in manual_links] + live_links

    users_seen_map: dict[str, str] = {}
    for pk in ("videos", "music", "social"):
        for u in overviews[pk]["users"]:
            un = str(u.get("username") or u.get("display_name") or "").strip()
            if un and un.lower() not in users_seen_map:
                users_seen_map[un.lower()] = un
    users_list = sorted(users_seen_map.values(), key=str.lower)
    artists_list = [{"val": f"{a.get('id')}|{str(a.get('name') or '')}", "label": f"{str(a.get('name') or '')} (#{a.get('id')})"} for a in overviews["music"].get("artists", [])]
    chans_list = [{"val": f"{c.get('id')}|{str(c.get('name') or c.get('handle') or '')}", "label": f"{str(c.get('name') or c.get('handle') or '')} (#{c.get('id')})"} for c in overviews["videos"].get("channels", [])]
    fps_list = [{"val": f"{fp.get('id')}|{str(fp.get('display_name') or fp.get('nickname') or fp.get('username') or '')}", "label": str(fp.get("display_name") or fp.get("nickname") or fp.get("username") or "")} for fp in overviews["social"].get("fanpages", [])]
    labels_list = sorted({str(a.get("label_name") or "").strip() for a in overviews["music"].get("artists", []) if str(a.get("label_name") or "").strip()} | {str(lk.get("label_name") or "").strip() for lk in manual_links if str(lk.get("label_name") or "").strip()})

    picker_data_json = json.dumps({
        "users": [{"val": u, "label": u} for u in users_list],
        "artists": artists_list,
        "channels": chans_list,
        "labels": [{"val": l, "label": l} for l in labels_list],
        "fanpages": fps_list,
    }, ensure_ascii=False).replace("</", "<\\/")

    link_rows = []
    for lk in all_links:
        lk_search = f"{lk.get('username','')} {lk.get('channel_admins','')} {lk.get('music_artist_name','')} {lk.get('video_channel_name','')} {lk.get('label_name','')} {lk.get('social_fanpage_name','')}".lower()
        lk_json = html.escape(json.dumps({
            "override_key": str(lk.get("override_key") or ""),
            "id": str(lk.get("id") or ""),
            "username": "" if lk.get("username") in ("–", "-") else str(lk.get("username") or ""),
            "channel_admins": "" if lk.get("channel_admins") in ("–", "-") else str(lk.get("channel_admins") or ""),
            "music_artist_name": "" if lk.get("music_artist_name") in ("–", "-") else str(lk.get("music_artist_name") or ""),
            "video_channel_name": "" if lk.get("video_channel_name") in ("–", "-") else str(lk.get("video_channel_name") or ""),
            "label_name": "" if lk.get("label_name") in ("–", "-") else str(lk.get("label_name") or ""),
            "social_fanpage_name": "" if lk.get("social_fanpage_name") in ("–", "-") else str(lk.get("social_fanpage_name") or ""),
        }))
        del_or_badge = (
            f'<form method="post" action="{b}/links/delete" style="display:inline;"><input type="hidden" name="link_id" value="{html.escape(str(lk.get("id")))}"><button class="btn btn-sm btn-danger" type="submit">🗑</button></form>'
            if lk.get("id") else f'<span class="badge badge-ok">{html.escape(str(lk.get("source") or "Live"))}</span>'
        )
        link_rows.append(
            f'<tr class="be-link-row" data-search="{html.escape(lk_search)}">'
            f'<td><strong>{html.escape(str(lk.get("username") or "–"))}</strong><br><small style="color:#64748b;">Admins: {html.escape(str(lk.get("channel_admins") or "–"))}</small></td>'
            f'<td>{html.escape(str(lk.get("music_artist_name") or "–"))}</td>'
            f'<td>{html.escape(str(lk.get("video_channel_name") or "–"))}</td>'
            f'<td>{html.escape(str(lk.get("label_name") or "–"))}</td>'
            f'<td>{html.escape(str(lk.get("social_fanpage_name") or "–"))}</td>'
            f'<td><div class="actions-inline"><button type="button" class="btn btn-sm btn-primary" onclick="openEditLinkModal({lk_json})">✏️ Bearbeiten</button>{del_or_badge}</div></td></tr>'
        )
    link_rows = "".join(link_rows)

    body = f"""
    <style>
      .lnk-combo {{ position: relative; }}
      .lnk-drop {{ display: none; position: absolute; left: 0; right: 0; top: calc(100% + 4px); background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; box-shadow: 0 12px 28px rgba(15,23,42,.16); max-height: 220px; overflow-y: auto; z-index: 950; }}
      .lnk-drop.open {{ display: block; }}
      .lnk-opt {{ display: block; width: 100%; text-align: left; padding: 8px 11px; border: 0; border-bottom: 1px solid #f1f5f9; background: #fff; color: #0f172a; font-size: 13px; cursor: pointer; }}
      .lnk-opt:last-child {{ border-bottom: 0; }}
      .lnk-opt:hover {{ background: #eff6ff; color: #1d4ed8; font-weight: 600; }}
    </style>
    <div class="card">
      <h2 style="margin-top:0;">🔗 Neue Verknüpfung anlegen (Inhaber/Admins ↔ Artist ↔ Channel ↔ Label ↔ Fanpage)</h2>
      <p style="color:#64748b;margin-top:0;font-size:13px;">Tippe in jedes Feld – das Dropdown darunter zeigt dir sofort nur die passenden Einträge an.</p>
      <form method="post" action="{b}/links/add" autocomplete="off" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid">
          <div class="lnk-combo">
            <label>👤 Inhaber / Besitzer (Owner)</label>
            <input type="text" id="lnkUserInp" name="username" placeholder="Benutzer suchen …" data-combo="users" data-target="lnkUserInp">
            <div class="lnk-drop" id="drop-users"></div>
          </div>
          <div class="lnk-combo">
            <label>🛡️ Channel-Admins / Manager (mehrere kommagetrennt)</label>
            <input type="text" id="lnkAdminsInp" name="channel_admins" placeholder="Admin-Namen suchen …" data-combo="users" data-multi="1" data-target="lnkAdminsInp">
            <div class="lnk-drop" id="drop-admins"></div>
          </div>
          <div class="lnk-combo">
            <label>🎵 SAL Music Artist</label>
            <input type="hidden" id="lnkArtistVal" name="music_artist" value="">
            <input type="text" id="lnkArtistInp" placeholder="Artist suchen …" data-combo="artists" data-val-target="lnkArtistVal">
            <div class="lnk-drop" id="drop-artists"></div>
          </div>
          <div class="lnk-combo">
            <label>🎬 SAL Videos Channel</label>
            <input type="hidden" id="lnkChanVal" name="video_channel" value="">
            <input type="text" id="lnkChanInp" placeholder="Video-Channel suchen …" data-combo="channels" data-val-target="lnkChanVal">
            <div class="lnk-drop" id="drop-channels"></div>
          </div>
          <div class="lnk-combo">
            <label>🏷️ Label-Name</label>
            <input type="text" id="lnkLabelInp" name="label_name" placeholder="Label suchen oder neu eingeben …" data-combo="labels" data-target="lnkLabelInp">
            <div class="lnk-drop" id="drop-labels"></div>
          </div>
          <div class="lnk-combo">
            <label>🌐 SAL Social Fanpage</label>
            <input type="hidden" id="lnkFpVal" name="social_fanpage" value="">
            <input type="text" id="lnkFpInp" placeholder="Fanpage suchen …" data-combo="fanpages" data-val-target="lnkFpVal">
            <div class="lnk-drop" id="drop-fanpages"></div>
          </div>
        </div>
        <div><button class="btn btn-primary" type="submit">🔗 Verknüpfung speichern</button></div>
      </form>
    </div>
    <script>
    (() => {{
      const DATA = {picker_data_json};
      const esc = s => String(s || '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
      document.querySelectorAll('.lnk-combo').forEach(box => {{
        const inp = box.querySelector('input[type="text"]');
        const drop = box.querySelector('.lnk-drop');
        if (!inp || !drop) return;
        const srcKey = inp.dataset.combo || '';
        const isMulti = inp.dataset.multi === '1';
        const valTarget = inp.dataset.valTarget ? document.getElementById(inp.dataset.valTarget) : null;
        const list = DATA[srcKey] || [];
        function renderDrop() {{
          const raw = inp.value || '';
          const q = (isMulti ? raw.split(',').pop() : raw).trim().toLowerCase();
          const hits = list.filter(it => !q || it.label.toLowerCase().includes(q) || it.val.toLowerCase().includes(q)).slice(0, 20);
          drop.innerHTML = hits.length
            ? hits.map((it, i) => `<button type="button" class="lnk-opt" data-idx="${{i}}">${{esc(it.label)}}</button>`).join('')
            : '<div style="padding:9px 11px;font-size:12.5px;color:#64748b;">Keine passenden Einträge gefunden.</div>';
          drop.querySelectorAll('.lnk-opt').forEach(btn => btn.addEventListener('mousedown', (ev) => {{
            ev.preventDefault();
            const picked = hits[Number(btn.dataset.idx)];
            if (!picked) return;
            if (isMulti) {{
              const parts = raw.split(',').map(x => x.trim()).filter(Boolean);
              if (raw.trim() && !raw.trim().endsWith(',')) parts.pop();
              if (!parts.includes(picked.val)) parts.push(picked.val);
              inp.value = parts.join(', ');
            }} else if (valTarget) {{
              valTarget.value = picked.val;
              inp.value = picked.label;
            }} else {{
              inp.value = picked.val;
            }}
            drop.classList.remove('open');
          }}));
          drop.classList.add('open');
        }}
        inp.addEventListener('focus', renderDrop);
        inp.addEventListener('input', () => {{ if (valTarget) valTarget.value = ''; renderDrop(); }});
        inp.addEventListener('blur', () => setTimeout(() => drop.classList.remove('open'), 160));
      }});
    }})();
    </script>
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:12px;">
        <h2 style="margin:0;">Aktive Verknüpfungen (<span id="lnkVisibleCount">{len(all_links)}</span>)</h2>
        <input type="text" id="lnkTableFilter" placeholder="🔍 Liste filtern (Inhaber, Artist, Channel, Label, Fanpage) …" oninput="filterActiveLinks()" style="max-width:360px;">
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>Inhaber &amp; Channel-Admins</th><th>SAL Music Artist</th><th>SAL Videos Channel</th><th>Label</th><th>SAL Social Fanpage</th><th>Aktion</th></tr></thead>
        <tbody>{link_rows or '<tr><td colspan="6" style="color:#64748b;">Noch keine Verknüpfungen angelegt.</td></tr>'}</tbody>
      </table></div>
    </div>
    <div id="editLinkModal" class="be-modal-bg" onclick="if(event.target===this)this.classList.remove('open')">
      <div class="be-modal">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;"><h2 style="margin:0;">✏️ Verknüpfung bearbeiten</h2><button type="button" class="btn btn-sm" onclick="document.getElementById('editLinkModal').classList.remove('open')">✕</button></div>
        <form method="post" action="{b}/links/edit" style="display:flex;flex-direction:column;gap:12px;">
          <input type="hidden" id="elKey" name="override_key"><input type="hidden" id="elId" name="link_id">
          <div class="form-grid">
            <div><label>👤 Inhaber (Owner)</label><input type="text" id="elUser" name="username"></div>
            <div><label>🛡️ Channel-Admins (kommagetrennt)</label><input type="text" id="elAdmins" name="channel_admins"></div>
          </div>
          <div class="form-grid">
            <div><label>🎵 SAL Music Artist</label><input type="text" id="elArtist" name="music_artist_name"></div>
            <div><label>🎬 SAL Videos Channel</label><input type="text" id="elChannel" name="video_channel_name"></div>
          </div>
          <div class="form-grid">
            <div><label>🏷️ Label</label><input type="text" id="elLabel" name="label_name" placeholder="z. B. SAL Record"></div>
            <div><label>🌐 SAL Social Fanpage</label><input type="text" id="elFanpage" name="social_fanpage_name"></div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;"><button type="button" class="btn" onclick="document.getElementById('editLinkModal').classList.remove('open')">Abbrechen</button><button type="submit" class="btn btn-primary">💾 Verknüpfung speichern</button></div>
        </form>
      </div>
    </div>
    <script>
      function filterActiveLinks() {{
        const q = (document.getElementById('lnkTableFilter')?.value || '').trim().toLowerCase();
        let vis = 0;
        document.querySelectorAll('.be-link-row').forEach(tr => {{
          const ok = !q || (tr.dataset.search || '').includes(q);
          tr.style.display = ok ? '' : 'none';
          if (ok) vis++;
        }});
        const cnt = document.getElementById('lnkVisibleCount');
        if (cnt) cnt.textContent = String(vis);
      }}
      function openEditLinkModal(lk) {{
        document.getElementById('elKey').value = lk.override_key || '';
        document.getElementById('elId').value = lk.id || '';
        document.getElementById('elUser').value = lk.username || '';
        document.getElementById('elAdmins').value = lk.channel_admins || '';
        document.getElementById('elArtist').value = lk.music_artist_name || '';
        document.getElementById('elChannel').value = lk.video_channel_name || '';
        document.getElementById('elLabel').value = lk.label_name || '';
        document.getElementById('elFanpage').value = lk.social_fanpage_name || '';
        document.getElementById('editLinkModal').classList.add('open');
      }}
    </script>"""
    return render_page(request, "links", "Verknüpfungen (Benutzer, Channel, Label & Fanpage)", "Ordne Benutzer, Künstlerprofile, Video-Channels, Labels und Fanpages plattformübergreifend einander zu.", body, flash=flash, error=error)


@app.post("/links/add")
def add_entity_link(
    request: Request,
    username: str = Form(""),
    channel_admins: str = Form(""),
    music_artist: str = Form(""),
    video_channel: str = Form(""),
    label_name: str = Form(""),
    social_fanpage: str = Form(""),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    def _split(v: str) -> tuple[str, str]:
        if "|" in v:
            a, b_ = v.split("|", 1)
            return a.strip(), b_.strip()
        return "", v.strip()
    ma_id, ma_name = _split(music_artist)
    vc_id, vc_name = _split(video_channel)
    fp_id, fp_name = _split(social_fanpage)
    st = load_state()
    links = list(st.get("entity_links") or [])
    links.insert(0, {
        "id": "lnk-" + secrets.token_hex(5),
        "username": username.strip(),
        "channel_admins": channel_admins.strip(),
        "music_artist_id": ma_id,
        "music_artist_name": ma_name,
        "video_channel_id": vc_id,
        "video_channel_name": vc_name,
        "label_name": label_name.strip(),
        "social_fanpage_id": fp_id,
        "social_fanpage_name": fp_name,
        "created_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
    })
    st["entity_links"] = links
    save_state(st)
    if ma_id.isdigit() and vc_id.isdigit():
        _probe_request("PUT", MUSIC_INTERNAL_CANDIDATES, f"/api/agency/v1/admin/artists/{int(ma_id)}", _music_admin_headers(), {"video_channel_id": int(vc_id)})
    if vc_id.isdigit() and (username.strip() or channel_admins.strip()):
        _probe_request("POST", VIDEO_INTERNAL_CANDIDATES, f"/internal/agency/channels/{int(vc_id)}", _video_admin_headers(), {
            "action": "update", "owner_username": username.strip(), "admin_usernames": channel_admins.strip(),
        })
    return RedirectResponse(_url(request, "/links?flash=" + quote("Verknüpfung inkl. Inhaber & Channel-Admins gespeichert.")), status_code=303)


@app.post("/links/edit")
def edit_entity_link(
    request: Request,
    override_key: str = Form(""),
    link_id: str = Form(""),
    username: str = Form(""),
    channel_admins: str = Form(""),
    music_artist_name: str = Form(""),
    video_channel_name: str = Form(""),
    label_name: str = Form(""),
    social_fanpage_name: str = Form(""),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    st = load_state()
    data = {
        "username": username.strip(),
        "channel_admins": channel_admins.strip(),
        "music_artist_name": music_artist_name.strip(),
        "video_channel_name": video_channel_name.strip(),
        "label_name": label_name.strip(),
        "social_fanpage_name": social_fanpage_name.strip(),
    }
    if link_id.strip():
        for lk in (st.get("entity_links") or []):
            if str(lk.get("id")) == link_id.strip():
                lk.update(data)
                break
    elif override_key.strip():
        ovs = dict(st.get("entity_link_overrides") or {})
        ovs[override_key.strip()] = data
        st["entity_link_overrides"] = ovs
    save_state(st)
    return RedirectResponse(_url(request, "/links?flash=" + quote("Verknüpfung aktualisiert.")), status_code=303)


@app.post("/links/delete")
def delete_entity_link(request: Request, link_id: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    st = load_state()
    st["entity_links"] = [lk for lk in (st.get("entity_links") or []) if str(lk.get("id")) != link_id]
    save_state(st)
    return RedirectResponse(_url(request, "/links?flash=" + quote("Verknüpfung getrennt.")), status_code=303)


@app.post("/users/{platform_key}/{user_id}/status")
def update_platform_user_status(request: Request, platform_key: str, user_id: int, status: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok = False
    if platform_key == "videos":
        ok = _probe_request("POST", VIDEO_INTERNAL_CANDIDATES, f"/internal/agency/users/{user_id}", _video_admin_headers(), {"action": "update", "status": status})
    elif platform_key == "music":
        ok = _probe_request("PUT", MUSIC_INTERNAL_CANDIDATES, f"/api/agency/v1/admin/users/{user_id}", _music_admin_headers(), {"status": status})
    elif platform_key == "social":
        ok = _probe_request("POST", SOCIAL_INTERNAL_CANDIDATES, f"/internal/agency/users/{user_id}", _social_admin_headers(), {"action": "update", "status": status})
    return RedirectResponse(_url(request, "/users?" + ("flash=" + quote(f"Status auf '{status}' gesetzt.") if ok else "error=" + quote("Status konnte nicht geändert werden."))), status_code=303)


@app.post("/users/{platform_key}/{user_id}/delete")
def delete_platform_user(request: Request, platform_key: str, user_id: int):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok = False
    if platform_key == "videos":
        ok = _probe_request("POST", VIDEO_INTERNAL_CANDIDATES, f"/internal/agency/users/{user_id}", _video_admin_headers(), {"action": "delete"})
    elif platform_key == "music":
        ok = _probe_request("DELETE", MUSIC_INTERNAL_CANDIDATES, f"/api/agency/v1/admin/users/{user_id}", _music_admin_headers())
    elif platform_key == "social":
        ok = _probe_request("POST", SOCIAL_INTERNAL_CANDIDATES, f"/internal/agency/users/{user_id}", _social_admin_headers(), {"action": "delete"})
    return RedirectResponse(_url(request, "/users?" + ("flash=" + quote("Benutzer gelöscht.") if ok else "error=" + quote("Löschen fehlgeschlagen."))), status_code=303)


# ==============================================================================
# 4. SAL Login (SSO) erzwingen
# ==============================================================================
@app.get("/sso", response_class=HTMLResponse)
def sso_policy_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    pol = load_state().get("sso_policy", {})
    enforce_all = bool(pol.get("enforce_all", False))
    allow_fallback = bool(pol.get("allow_local_admin_fallback", True))
    plat_flags = pol.get("platforms", {})
    checks = []
    for p in PLATFORMS:
        if p["core"] or p["key"] in {"mediamtx", "restreamer", "calendar"}:
            continue
        chk = "checked" if (enforce_all or plat_flags.get(p["key"], False)) else ""
        checks.append(f'<label style="display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid #e2e8f0;border-radius:10px;font-weight:500;"><input type="checkbox" name="plat_{p["key"]}" value="1" {chk}><span>{p["icon"]} <strong>{html.escape(p["name"])}</strong> – Anmeldung nur über SAL Login (SSO)</span></label>')
    body = f"""
    <div class="card"><form method="post" action="{b}/sso" style="display:flex;flex-direction:column;gap:14px;">
      <label style="display:flex;align-items:center;gap:10px;font-size:15px;"><input type="checkbox" name="enforce_all" value="1" {"checked" if enforce_all else ""}><strong>SAL Login (SSO) global auf ALLEN Plattformen erzwingen</strong></label>
      <label style="display:flex;align-items:center;gap:10px;font-size:14px;color:#475569;"><input type="checkbox" name="allow_local_admin_fallback" value="1" {"checked" if allow_fallback else ""}>Lokalen Notfall-Admin-Login zulassen</label>
      <div style="display:grid;gap:8px;">{''.join(checks)}</div>
      <div class="actions-inline"><button class="btn btn-primary" type="submit">💾 SSO-Richtlinie speichern</button><a class="btn" href="{html.escape(SSO_PUBLIC_URL)}" target="_blank" rel="noopener">🔗 SAL SSO öffnen</a></div>
    </form></div>"""
    return render_page(request, "sso", "SAL Login (SSO) erzwingen", "Zentrale Anmelde-Richtlinie für alle Plattformen.", body, flash=flash, error=error)


@app.post("/sso")
async def sso_policy_save(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    form = await request.form()
    state = load_state()
    enforce_all = form.get("enforce_all") == "1"
    state["sso_policy"] = {
        "enforce_all": enforce_all,
        "allow_local_admin_fallback": form.get("allow_local_admin_fallback") == "1",
        "platforms": {p["key"]: (enforce_all or form.get(f"plat_{p['key']}") == "1") for p in PLATFORMS if not p["core"] and p["key"] not in {"mediamtx", "restreamer", "calendar"}},
    }
    append_action_log(state, f"SSO-Richtlinie gespeichert (enforce_all={enforce_all})")
    return RedirectResponse(_url(request, "/sso?flash=" + quote("SSO-Richtlinie gespeichert.")), status_code=303)


# ==============================================================================
# 5. SEO, Titel, Startseiten & Logos
# ==============================================================================
@app.get("/branding-seo", response_class=HTMLResponse)
def branding_seo_page(request: Request, platform: str = "agency", flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    branding_all = load_state().get("branding", {})
    if platform not in branding_all:
        platform = "agency"
    cfg = branding_all.get(platform, {})
    tabs = [f'<a class="{"btn btn-primary btn-sm" if p["key"] == platform else "btn btn-sm"}" href="{b}/branding-seo?platform={p["key"]}">{p["icon"]} {html.escape(p["name"])}</a>' for p in PLATFORMS if p["key"] in branding_all]
    logo_src = (f"{b}{cfg['logo_url']}" if str(cfg.get("logo_url", "")).startswith("/logos/") else cfg.get("logo_url", ""))
    logo_preview = f'<div style="margin-bottom:10px;"><img src="{html.escape(logo_src)}" alt="Logo" style="max-height:60px;border-radius:10px;border:1px solid #e2e8f0;padding:4px;background:#fff;"></div>' if logo_src else ""
    body = f"""
    <div class="card"><div class="actions-inline">{''.join(tabs)}</div></div>
    <div class="card"><h2 style="margin-top:0;">{html.escape(PLATFORM_BY_KEY.get(platform, {}).get('name', platform))}</h2>
      <form method="post" action="{b}/branding-seo/{platform}" enctype="multipart/form-data" style="display:flex;flex-direction:column;gap:14px;">
        <div class="form-grid">
          <div><label>Seitentitel</label><input type="text" name="site_title" value="{html.escape(cfg.get('site_title', ''))}"></div>
          <div><label>Startseiten-Überschrift</label><input type="text" name="home_headline" value="{html.escape(cfg.get('home_headline', ''))}"></div>
        </div>
        <div><label>Startseiten-Beschreibung</label><textarea name="home_description">{html.escape(cfg.get('home_description', ''))}</textarea></div>
        <div class="form-grid">
          <div><label>SEO-Titel</label><input type="text" name="seo_title" value="{html.escape(cfg.get('seo_title', ''))}"></div>
          <div><label>Social-Media-Titel (og:title)</label><input type="text" name="og_title" value="{html.escape(cfg.get('og_title', ''))}"></div>
        </div>
        <div class="form-grid">
          <div><label>SEO-Beschreibung</label><textarea name="seo_description">{html.escape(cfg.get('seo_description', ''))}</textarea></div>
          <div><label>Social-Media-Beschreibung (og:description)</label><textarea name="og_description">{html.escape(cfg.get('og_description', ''))}</textarea></div>
        </div>
        <div class="form-grid">
          <div><label>og:image URL</label><input type="url" name="og_image_url" value="{html.escape(cfg.get('og_image_url', ''))}"></div>
          <div><label>Twitter / X Card</label><select name="twitter_card">
            <option value="summary_large_image" {"selected" if cfg.get("twitter_card") == "summary_large_image" else ""}>summary_large_image</option>
            <option value="summary" {"selected" if cfg.get("twitter_card") == "summary" else ""}>summary</option>
          </select></div>
        </div>
        <div><label>Logo (URL oder Upload)</label>{logo_preview}<div class="form-grid"><input type="text" name="logo_url" value="{html.escape(cfg.get('logo_url', ''))}"><input type="file" name="logo_file" accept="image/*"></div></div>
        <div><button class="btn btn-primary" type="submit">💾 Branding &amp; SEO speichern</button></div>
      </form>
    </div>"""
    return render_page(request, "branding", "SEO, Titel, Startseiten & Logos", "Zentrale Pflege von Branding und Metadaten für alle Plattformen.", body, flash=flash, error=error)


@app.post("/branding-seo/{platform}")
async def branding_seo_save(
    request: Request, platform: str, site_title: str = Form(""), home_headline: str = Form(""),
    home_description: str = Form(""), seo_title: str = Form(""), seo_description: str = Form(""),
    og_title: str = Form(""), og_description: str = Form(""), og_image_url: str = Form(""),
    twitter_card: str = Form("summary_large_image"), logo_url: str = Form(""), logo_file: UploadFile | None = File(None),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    state = load_state()
    final_logo = logo_url.strip()
    if logo_file and logo_file.filename:
        ext = Path(logo_file.filename).suffix.lower()
        if ext in {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}:
            safe = f"{platform}_logo_{int(time.time())}{ext}"
            (LOGOS_DIR / safe).write_bytes(await logo_file.read())
            final_logo = f"/logos/{safe}"
    state.setdefault("branding", {})[platform] = {
        "site_title": site_title.strip(), "home_headline": home_headline.strip(), "home_description": home_description.strip(),
        "seo_title": seo_title.strip(), "seo_description": seo_description.strip(), "og_title": og_title.strip(),
        "og_description": og_description.strip(), "og_image_url": og_image_url.strip(),
        "twitter_card": twitter_card.strip() or "summary_large_image", "logo_url": final_logo,
    }
    append_action_log(state, f"Branding & SEO für '{platform}' aktualisiert.")
    return RedirectResponse(_url(request, f"/branding-seo?platform={quote(platform)}&flash=" + quote("Gespeichert.")), status_code=303)


# ==============================================================================
# 6. Plattformweiter Wartungsmodus (+ Globaler Software-Sicherheits-Wartungsmodus)
# ==============================================================================
@app.get("/maintenance", response_class=HTMLResponse)
def maintenance_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    state = load_state()
    maint = state.get("maintenance", {})
    enabled_all = bool(maint.get("enabled_all", False))
    msg = str(maint.get("message") or "Geplante Wartungsarbeiten aktiv.")
    plat_flags = maint.get("platforms", {})

    checks = []
    for p in PLATFORMS:
        if p["core"] or p["key"] in {"mediamtx", "restreamer", "calendar"}:
            continue
        chk = "checked" if (enabled_all or plat_flags.get(p["key"], False)) else ""
        checks.append(f'<label style="display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid #e2e8f0;border-radius:10px;font-weight:500;"><input type="checkbox" name="m_{p["key"]}" value="1" {chk}><span>{p["icon"]} <strong>{html.escape(p["name"])}</strong> in den Wartungsmodus setzen</span></label>')

    global_sec_html = ""
    if LICENSE_SERVER_ENABLED:
        summary = fetch_license_server_summary() or {}
        sp = summary.get("security_policy") or {}
        sec_en = bool(sp.get("enforce_min_version", False))
        ucfg_m = state.get("system_update") or {}
        git_repo_m = str(ucfg_m.get("repo_url") or DEFAULT_UPDATE_GIT_URL)
        git_branch_m = str(ucfg_m.get("branch") or DEFAULT_UPDATE_GIT_BRANCH)
        latest_git_ver = _check_remote_git_version(git_repo_m, git_branch_m) or _read_central_version()
        saved_min_ver = str(sp.get("min_safe_version") or "").strip()
        sec_ver = latest_git_ver or saved_min_ver or _read_central_version()
        sec_msg = str(sp.get("security_message") or "Wichtige Sicherheitslücke erkannt. Bitte führe das System-Update aus.")
        git_ver_hint = f'<span class="badge badge-info" style="margin-left:8px;">🐙 Neueste Version laut Git: v{html.escape(latest_git_ver)}</span>' if latest_git_ver else ""
        global_sec_html = f"""
        <div class="card" style="border:2px solid #dc2626;background:#fff5f5;">
          <h2 style="margin-top:0;color:#991b1b;">🛡️ Globaler Software-Sicherheits-Wartungsmodus (Alle Instanzen weltweit)</h2>
          <p style="color:#7f1d1d;margin-top:0;">
            Nur in deinem Haupt-Backend aktiv: Wenn eine Sicherheitslücke bekannt wird, schickt dieser Schalter automatisch
            <strong>alle SAL-Suite-Installationen mit veralteter Version</strong> in den Sicherheits-Wartungsmodus (HTTP 503),
            bis sie <code>./update.sh</code> bzw. das System-Update auf die neueste Version ausführen.{git_ver_hint}
          </p>
          <form method="post" action="{b}/maintenance/global-security" style="display:flex;flex-direction:column;gap:12px;">
            <label style="display:flex;align-items:center;gap:10px;font-size:15px;color:#991b1b;">
              <input type="checkbox" name="enforce_min_version" value="1" {"checked" if sec_en else ""}>
              <strong>Globalen Sicherheits-Wartungsmodus für veraltete Instanzen AKTIVIEREN</strong>
            </label>
            <div class="form-grid">
              <div><label>Erforderliche sichere Mindestversion (automatisch neueste Git-Version)</label><input type="text" name="min_safe_version" value="{html.escape(sec_ver)}" placeholder="z. B. {html.escape(latest_git_ver)}" required></div>
            </div>
            <div><label>Sicherheits-Meldung für betroffene Instanzen</label><textarea name="security_message">{html.escape(sec_msg)}</textarea></div>
            <div><button class="btn btn-danger" type="submit">🛡️ Globale Sicherheits-Richtlinie speichern</button></div>
          </form>
        </div>
        """

    body = f"""
    <div class="card">
      <h2 style="margin-top:0;">🛠️ Lokaler Plattform-Wartungsmodus (Diese Instanz)</h2>
      <p style="color:#475569;margin-top:0;">Schalte einzelne oder alle Plattformen deiner eigenen SAL Suite während geplanter Arbeiten in den Wartungsmodus.</p>
      <form method="post" action="{b}/maintenance/local" style="display:flex;flex-direction:column;gap:14px;">
        <label style="display:flex;align-items:center;gap:10px;font-size:15px;">
          <input type="checkbox" name="enabled_all" value="1" {"checked" if enabled_all else ""}>
          <strong>Wartungsmodus plattformweit auf ALLEN Plattformen aktivieren</strong>
        </label>
        <div><label>Wartungsmeldung für Besucher</label><textarea name="message">{html.escape(msg)}</textarea></div>
        <div style="display:grid;gap:8px;">{''.join(checks)}</div>
        <div><button class="btn btn-primary" type="submit">💾 Wartungsmodus speichern</button></div>
      </form>
    </div>
    {global_sec_html}
    """
    return render_page(request, "maintenance", "Wartungsmodus", "Steuere geplante Wartungen für deine Plattformen und Sicherheits-Sperren.", body, flash=flash, error=error)


@app.post("/maintenance/local")
async def maintenance_local_save(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    form = await request.form()
    state = load_state()
    en_all = form.get("enabled_all") == "1"
    state["maintenance"] = {
        "enabled_all": en_all,
        "message": str(form.get("message") or "Geplante Wartungsarbeiten aktiv.").strip(),
        "platforms": {p["key"]: (en_all or form.get(f"m_{p['key']}") == "1") for p in PLATFORMS if not p["core"] and p["key"] not in {"mediamtx", "restreamer", "calendar"}},
    }
    append_action_log(state, f"Lokaler Wartungsmodus aktualisiert (enabled_all={en_all})")
    return RedirectResponse(_url(request, "/maintenance?flash=" + quote("Lokaler Wartungsmodus gespeichert.")), status_code=303)


@app.post("/maintenance/global-security")
async def maintenance_global_security_save(
    request: Request,
    enforce_min_version: str = Form(""),
    min_safe_version: str = Form(""),
    security_message: str = Form(""),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/maintenance"), status_code=303)
    st_m = load_state()
    ucfg_m = st_m.get("system_update") or {}
    git_latest = _check_remote_git_version(
        str(ucfg_m.get("repo_url") or DEFAULT_UPDATE_GIT_URL),
        str(ucfg_m.get("branch") or DEFAULT_UPDATE_GIT_BRANCH),
    )
    resolved_min = min_safe_version.strip()
    if not resolved_min or resolved_min.lower() == "auto":
        resolved_min = git_latest or _read_central_version()
    elif git_latest:
        # Immer mindestens auf die neueste Version aus dem Git-Repository anheben
        resolved_min = git_latest
    try:
        with httpx.Client(timeout=5.0) as client:
            r = client.post(
                f"{AGENCY_INTERNAL_URL}/internal/license-server/security-policy",
                json={
                    "enforce_min_version": enforce_min_version == "1",
                    "min_safe_version": resolved_min,
                    "security_message": security_message.strip(),
                },
            )
            if r.status_code < 400:
                append_action_log(st_m, f"Globaler Sicherheits-Wartungsmodus aktualisiert (aktiv={enforce_min_version == '1'}, min={resolved_min})")
                return RedirectResponse(_url(request, "/maintenance?flash=" + quote(f"Globaler Software-Sicherheits-Wartungsmodus gespeichert (Mindestversion: v{resolved_min}).")), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/maintenance?error=" + quote(f"Fehler beim Speichern: {exc}")), status_code=303)
    return RedirectResponse(_url(request, "/maintenance?error=" + quote("Lizenz-Server nicht erreichbar.")), status_code=303)


# ==============================================================================
# 7. Lizenz-, Update- & Lizenzserver-Status (direkt im Backend, KEIN Redirect!)
# ==============================================================================
@app.get("/license-status", response_class=HTMLResponse)
def license_status_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    lic = fetch_license_client_info()
    lic_valid = bool(lic.get("license_valid"))
    srv_ok = bool(lic.get("last_checkin_ok"))
    upd_avail = bool(lic.get("update_available"))

    cur_ver = _read_central_version()
    st_lic = load_state()
    ucfg_lic = st_lic.get("system_update") or {}
    remote_git_ver = _check_remote_git_version(
        str(ucfg_lic.get("repo_url") or DEFAULT_UPDATE_GIT_URL),
        str(ucfg_lic.get("branch") or DEFAULT_UPDATE_GIT_BRANCH),
    )
    lic_badge = '<span class="badge badge-ok">✅ Gültige Lizenz aktiv</span>' if lic_valid else ('<span class="badge badge-err">🚫 Instanz gesperrt</span>' if lic.get("blocked") else '<span class="badge badge-info">🆓 Kostenlose Open-Source-Version</span>')
    srv_badge = '<span class="badge badge-ok">✅ Verbindung erfolgreich</span>' if srv_ok else '<span class="badge badge-warn">⚠️ Nicht erreichbar (Fail-Open aktiv – Software läuft weiter)</span>'
    upd_badge = (
        f'<span class="badge badge-err">⚠️ Sicherheits-Update auf v{html.escape(str(lic.get("min_safe_version") or remote_git_ver or "neu"))} erforderlich!</span>'
        if upd_avail
        else (
            f'<span class="badge badge-warn">🆕 Update verfügbar: v{html.escape(remote_git_ver)} (installiert: v{html.escape(cur_ver)})</span>'
            if remote_git_ver and remote_git_ver != cur_ver
            else f'<span class="badge badge-ok">✅ Software ist aktuell (v{html.escape(cur_ver)})</span>'
        )
    )

    sup_req = bool(lic.get("support_requested"))
    sup_act = bool(lic.get("support_active"))
    if sup_act:
        support_card = f"""
        <div class="card" style="border:2px solid #16a34a;background:#f0fdf4;">
          <h2 style="margin-top:0;color:#166534;">🆘 Temporärer Remote-Support-Zugang AKTIV</h2>
          <p style="margin-top:0;color:#14532d;">Du hast dem SAL-Support einen zeitlich begrenzten Zugang freigegeben (gültig bis <code>{html.escape(str(lic.get('support_active_until') or '')[:19])} UTC</code>).</p>
          <p style="margin:0 0 12px;">Support-Benutzer: <code>{html.escape(str(lic.get('support_username') or 'sal-support'))}</code> · Einmal-Code: <code>{html.escape(str(lic.get('support_code') or ''))}</code></p>
          <form method="post" action="{b}/license-status/support/revoke"><button class="btn btn-danger" type="submit">🛑 Support-Zugang sofort beenden &amp; Konto löschen</button></form>
        </div>"""
    else:
        req_banner = (
            f'<div class="alert alert-ok" style="background:#fef3c7;color:#92400e;border-color:#fde68a;">'
            f'<strong>📩 Offene Support-Anfrage vom SAL-Team:</strong> {html.escape(str(lic.get("support_request_reason") or "Support angefragt"))} – '
            f'Nur wenn du unten ausdrücklich zustimmst, wird ein temporärer Zugang erstellt.</div>'
            if sup_req else ""
        )
        support_card = f"""
        <div class="card">
          <h2 style="margin-top:0;">🆘 Remote-Support-Zugang (Opt-in · Nur mit deiner Zustimmung)</h2>
          <p style="color:#475569;margin-top:0;">Standardmäßig hat niemand von außen Zugriff auf deine Instanz. Wenn du Hilfe vom SAL-Support benötigst, kannst du hier einen <strong>zeitlich begrenzten Support-Zugang</strong> freigeben und jederzeit mit einem Klick wieder beenden.</p>
          {req_banner}
          <form method="post" action="{b}/license-status/support/grant" class="form-grid" style="align-items:end;">
            <div><label>Gültigkeitsdauer</label><select name="minutes">
              <option value="30">30 Minuten</option>
              <option value="60" selected>60 Minuten (Empfohlen)</option>
              <option value="240">4 Stunden</option>
            </select></div>
            <div><button class="btn btn-primary" type="submit">✅ Temporären Support-Zugang freigeben</button></div>
          </form>
        </div>"""

    # Support-Chat Nachrichten vom Lizenz-Server laden (für den Plattform-Admin)
    chat_msgs = []
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get(f"{AGENCY_INTERNAL_URL}/internal/license/support-chat")
            if r.status_code == 200:
                chat_msgs = r.json().get("messages") or []
    except Exception:
        pass
    chat_rows = "".join(
        f'<div style="padding:8px 12px;border-radius:10px;margin-bottom:8px;background:{"#eff6ff;border:1px solid #bfdbfe" if m.get("sender") == "support" else "#f8fafc;border:1px solid #e2e8f0"};">'
        f'<strong>{"🛰️ SAL Support" if m.get("sender") == "support" else "👤 Du (Admin)"}</strong> '
        f'<small style="color:#64748b;">{html.escape(str(m.get("created_at") or "")[:19])}</small>'
        f'<div style="margin-top:4px;">{html.escape(str(m.get("message") or ""))}</div></div>'
        for m in chat_msgs
    )
    support_chat_card = f"""
    <div class="card">
      <h2 style="margin-top:0;">💬 Direkter Support-Chat mit dem SAL-Team</h2>
      <div style="max-height:260px;overflow:auto;margin-bottom:12px;">{chat_rows or '<p style="color:#64748b;margin:0;">Noch keine Nachrichten. Schreibe uns hier direkt bei Fragen zur Lizenz oder bei einer Sperre.</p>'}</div>
      <form method="post" action="{b}/license-status/support-chat" style="display:flex;gap:8px;flex-wrap:wrap;">
        <input type="text" name="message" required placeholder="Nachricht an den SAL-Support..." style="flex:1 1 260px;">
        <button class="btn btn-primary" type="submit">📨 Senden</button>
      </form>
    </div>"""

    custom_f = lic.get("custom_footer") if isinstance(lic.get("custom_footer"), dict) else {}
    hide_req = bool(lic.get("hide_footer_requested"))
    grace_note = (
        f'<div class="alert alert-warn" style="background:#fef3c7;color:#92400e;border-color:#fde68a;margin-bottom:12px;">'
        f'⏳ Deine Lizenz befindet sich in der Kulanzzeit (bis <code>{html.escape(str(lic.get("grace_until") or "")[:10])}</code>). Bitte verlängere rechtzeitig.</div>'
        if lic.get("in_grace_period") else ""
    )
    paypal_btn = (
        f'<form method="post" action="{b}/license-status/paypal/start" style="display:inline;">'
        f'<button class="btn btn-primary" type="submit" style="background:#0070ba;border-color:#0070ba;">💳 White-Label-Lizenz über PayPal buchen</button></form>'
        if lic.get("paypal_checkout_enabled") else ""
    )
    body = f"""
    {grace_note}
    <div class="grid-kpi">
      <div class="card"><div class="kpi-lbl">Lizenz-Status</div><div style="margin-top:8px;">{lic_badge}</div></div>
      <div class="card"><div class="kpi-lbl">Lizenz-Server ({html.escape(str(lic.get('server_url') or 'sal-sys.de'))})</div><div style="margin-top:8px;">{srv_badge}</div></div>
      <div class="card"><div class="kpi-lbl">Update-Status</div><div style="margin-top:8px;">{upd_badge}</div></div>
    </div>
    {support_card}
    {support_chat_card}

    <div class="card">
      <h2 style="margin-top:0;">🔑 Lizenzschlüssel &amp; White-Label-Footer</h2>
      <form method="post" action="{b}/license-status/save" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid">
          <div><label>E-Mail-Adresse (für kostenlose Registrierung &amp; Sicherheits-Hinweise)</label><input type="email" name="contact_email" value="{html.escape(str(lic.get('contact_email') or ''))}" placeholder="admin@deine-domain.de"></div>
          <div><label>Lizenzschlüssel (signierter Key oder Lizenz-ID)</label><input type="text" name="license_key" value="" placeholder="{html.escape(str(lic.get('license_key_masked') or 'SAL1.... oder SAL-XXXX-XXXX-XXXX-XXXX'))}"></div>
        </div>
        <label style="display:flex;align-items:center;gap:8px;cursor:{'pointer' if lic_valid else 'not-allowed'};opacity:{'1' if lic_valid else '0.65'};">
          <input type="checkbox" name="hide_footer_requested" value="1" {'checked' if hide_req else ''} {'' if lic_valid else 'disabled'} style="width:auto;">
          <span>Standard-Footer ausblenden &amp; eigenes White-Label-Branding aktivieren {'' if lic_valid else '(gültige Lizenz erforderlich)'}</span>
        </label>
        <div class="form-grid">
          <div><label>Eigener Markenname (White-Label-Footer, optional)</label><input type="text" name="custom_brand_name" value="{html.escape(str(custom_f.get('brand_name') or ''))}" placeholder="z. B. Meine Firma GmbH"></div>
          <div><label>Eigener Footer-Text (optional)</label><input type="text" name="custom_text" value="{html.escape(str(custom_f.get('text') or ''))}" placeholder="© 2026 Meine Firma"></div>
          <div><label>Website-URL (optional)</label><input type="url" name="custom_brand_url" value="{html.escape(str(custom_f.get('brand_url') or ''))}" placeholder="https://meine-domain.de"></div>
          <div><label>Impressum-URL (optional)</label><input type="url" name="custom_imprint_url" value="{html.escape(str(custom_f.get('imprint_url') or ''))}" placeholder="https://meine-domain.de/impressum"></div>
          <div><label>Datenschutz-URL (optional)</label><input type="url" name="custom_privacy_url" value="{html.escape(str(custom_f.get('privacy_url') or ''))}" placeholder="https://meine-domain.de/datenschutz"></div>
        </div>
        <div class="actions-inline">
          <button class="btn btn-primary" type="submit">💾 Speichern &amp; mit Lizenz-Server abgleichen</button>
        </div>
      </form>
      <div class="actions-inline" style="margin-top:10px;">
        {paypal_btn}
        <form method="post" action="{b}/license-status/checkin" style="display:inline;"><button class="btn" type="submit">🔄 Jetzt mit Lizenz-Server abgleichen</button></form>
        <form method="post" action="{b}/platforms/update-all" style="display:inline;"><button class="btn" type="submit">⬆️ Nach Updates suchen &amp; aktualisieren</button></form>
      </div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">Verbindungs- &amp; Installations-Details</h2>
      <div class="table-wrap"><table><tbody>
        <tr><th>Installierte Version (VERSION-Datei)</th><td><code>v{html.escape(cur_ver)}</code></td></tr>
        <tr><th>Neueste Server-Version (git.sal-sys.de)</th><td><code>{('v' + html.escape(remote_git_ver)) if remote_git_ver else '—'}</code></td></tr>
        <tr><th>Lizenzschlüssel</th><td><code>{html.escape(str(lic.get('license_key_masked') or 'Keiner (Gratis-Version)'))}</code></td></tr>
        <tr><th>Lizenznehmer</th><td>{html.escape(str(lic.get('holder_name') or '-'))}</td></tr>
        <tr><th>Registrierte E-Mail</th><td>{html.escape(str(lic.get('contact_email') or 'Noch nicht eingetragen'))}</td></tr>
        <tr><th>Letzter Check-in</th><td>{html.escape(str(lic.get('last_checkin_at') or 'Noch kein Check-in'))}</td></tr>
        <tr><th>Letzte Server-Meldung</th><td>{html.escape(str(lic.get('last_error') or 'Keine Fehler'))}</td></tr>
      </tbody></table></div>
    </div>
    """
    return render_page(request, "license-status", "Lizenz- & Update-Status", "Verwalte deine Lizenz, kostenlose E-Mail-Registrierung und Update-Prüfung direkt hier im Backend.", body, flash=flash, error=error)


@app.post("/license-status/save")
def license_status_save(
    request: Request,
    contact_email: str = Form(""),
    license_key: str = Form(""),
    hide_footer_requested: str = Form(""),
    custom_brand_name: str = Form(""),
    custom_text: str = Form(""),
    custom_brand_url: str = Form(""),
    custom_imprint_url: str = Form(""),
    custom_privacy_url: str = Form(""),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    payload: dict[str, Any] = {
        "contact_email": contact_email.strip(),
        "hide_footer_requested": hide_footer_requested in {"1", "true", "on"},
        "custom_footer": {
            "brand_name": custom_brand_name.strip(),
            "text": custom_text.strip(),
            "brand_url": custom_brand_url.strip(),
            "imprint_url": custom_imprint_url.strip(),
            "privacy_url": custom_privacy_url.strip(),
        },
    }
    if license_key.strip():
        payload["license_key"] = license_key.strip()
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.post(f"{AGENCY_INTERNAL_URL}/internal/license/save", json=payload)
            if r.status_code < 400:
                d = r.json()
                _invalidate_lic_caches()
                err = d.get("last_error") or ""
                if err:
                    return RedirectResponse(_url(request, "/license-status?error=" + quote(f"Gespeichert, aber Check-in meldete: {err}")), status_code=303)
                return RedirectResponse(_url(request, "/license-status?flash=" + quote("Lizenz- & Branding-Einstellungen gespeichert und erfolgreich abgeglichen.")), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/license-status?error=" + quote(f"Fehler: {exc}")), status_code=303)
    return RedirectResponse(_url(request, "/license-status?error=" + quote("Interner Lizenz-Client nicht erreichbar.")), status_code=303)


@app.post("/license-status/paypal/start")
def license_status_paypal_start(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    pub = (os.getenv("SAL_PUBLIC_URL") or str(request.base_url)).strip().rstrip("/")
    b = _base(request)
    return_url = f"{pub}{b}/license-status/paypal-return"
    cancel_url = f"{pub}{b}/license-status"
    try:
        with httpx.Client(timeout=12.0) as client:
            r = client.post(
                f"{AGENCY_INTERNAL_URL}/internal/license/checkout/start",
                json={"return_url": return_url, "cancel_url": cancel_url},
            )
            if r.status_code < 400:
                approve_url = str(r.json().get("approve_url") or "")
                if approve_url.startswith("https://"):
                    return RedirectResponse(approve_url, status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/license-status?error=" + quote(f"PayPal-Start fehlgeschlagen: {exc}")), status_code=303)
    return RedirectResponse(_url(request, "/license-status?error=" + quote("PayPal-Checkout ist derzeit nicht verfügbar.")), status_code=303)


@app.get("/license-status/paypal-return")
def license_status_paypal_return(request: Request, token: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not token.strip():
        return RedirectResponse(_url(request, "/license-status?error=" + quote("PayPal-Buchung wurde abgebrochen.")), status_code=303)
    try:
        with httpx.Client(timeout=14.0) as client:
            r = client.post(
                f"{AGENCY_INTERNAL_URL}/internal/license/checkout/complete",
                json={"order_id": token.strip()},
            )
            if r.status_code < 400 and r.json().get("ok"):
                _invalidate_lic_caches()
                return RedirectResponse(_url(request, "/license-status?flash=" + quote("Zahlung bestätigt! Lizenzschlüssel wurde automatisch aktiviert und der Standard-Footer ausgeblendet.")), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/license-status?error=" + quote(f"Fehler bei PayPal-Bestätigung: {exc}")), status_code=303)
    return RedirectResponse(_url(request, "/license-status?error=" + quote("Zahlung konnte noch nicht bestätigt werden.")), status_code=303)


@app.post("/license-status/support/grant")
def license_status_support_grant(request: Request, minutes: int = Form(60)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.post(f"{AGENCY_INTERNAL_URL}/internal/license/support/grant", json={"minutes": minutes})
            if r.status_code < 400 and r.json().get("ok"):
                return RedirectResponse(_url(request, "/license-status?flash=" + quote(f"Temporärer Support-Zugang für {minutes} Min. freigegeben.")), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/license-status?error=" + quote(f"Fehler: {exc}")), status_code=303)
    return RedirectResponse(_url(request, "/license-status?error=" + quote("Support-Zugang konnte nicht aktiviert werden.")), status_code=303)


@app.post("/license-status/support/revoke")
def license_status_support_revoke(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    try:
        with httpx.Client(timeout=8.0) as client:
            client.post(f"{AGENCY_INTERNAL_URL}/internal/license/support/revoke")
    except Exception:
        pass
    return RedirectResponse(_url(request, "/license-status?flash=" + quote("Support-Zugang wurde sofort beendet und das temporäre Konto gelöscht.")), status_code=303)


@app.post("/license-status/support-chat")
def license_status_support_chat_send(request: Request, message: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    try:
        with httpx.Client(timeout=6.0) as client:
            r = client.post(f"{AGENCY_INTERNAL_URL}/internal/license/support-chat", json={"message": message.strip()})
            if r.status_code < 400 and r.json().get("ok"):
                return RedirectResponse(_url(request, "/license-status?flash=" + quote("Nachricht an den SAL-Support gesendet.")), status_code=303)
    except Exception:
        pass
    return RedirectResponse(_url(request, "/license-status?error=" + quote("Nachricht konnte nicht gesendet werden.")), status_code=303)


@app.post("/license-status/checkin")
def license_status_checkin(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.post(f"{AGENCY_INTERNAL_URL}/internal/license/checkin")
            if r.status_code < 400:
                d = r.json()
                err = d.get("last_error") or ""
                if err:
                    return RedirectResponse(_url(request, "/license-status?error=" + quote(f"Check-in-Hinweis: {err}")), status_code=303)
                return RedirectResponse(_url(request, "/license-status?flash=" + quote("Abgleich mit Lizenz-Server erfolgreich!")), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/license-status?error=" + quote(f"Fehler: {exc}")), status_code=303)
    return RedirectResponse(_url(request, "/license-status?error=" + quote("Check-in fehlgeschlagen.")), status_code=303)


# ==============================================================================
# 8. Privater Instanzen- & Lizenz-Server (komplett direkt im Backend!)
# ==============================================================================
_INSTANCE_LIVE_CACHE: dict[str, tuple[float, bool, str]] = {}


def _probe_instance_push_api(inst: dict[str, Any]) -> tuple[bool, str]:
    """Prüft live die echte Push-/Wartungs-API (/api/license/v1/push) der Instanz (20s Cache)."""
    pub = str(inst.get("public_url") or inst.get("domain") or "").strip().rstrip("/")
    if not pub:
        return False, "Keine URL"
    if not pub.startswith(("http://", "https://")):
        pub = f"https://{pub}"
    now = time.time()
    cached = _INSTANCE_LIVE_CACHE.get(pub)
    if cached and (now - cached[0]) < 20.0:
        return cached[1], cached[2]
    ok, detail = False, "Nicht erreichbar"
    try:
        with httpx.Client(timeout=2.5, verify=False, follow_redirects=False) as client:
            r = client.post(
                f"{pub}/api/license/v1/push",
                json={"ping": True},
                headers={"X-SAL-Push-Secret": str(inst.get("push_secret") or "")},
            )
            # 200 (pong), 401/403 (Push-Endpunkt aktiv, Token geschützt), 405/422 -> API lebt!
            # 502/503/504/404 -> Container/Instanz offline!
            if r.status_code in (200, 401, 403, 405, 422):
                ok, detail = True, f"API aktiv (HTTP {r.status_code})"
            else:
                ok, detail = False, f"Offline (HTTP {r.status_code})"
    except Exception:
        ok, detail = False, "Offline (keine Antwort)"
    _INSTANCE_LIVE_CACHE[pub] = (now, ok, detail)
    return ok, detail


@app.get("/licenses", response_class=HTMLResponse)
def licenses_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)

    b = _base(request)
    summary = fetch_license_server_summary() or {"stats": {}, "instances": [], "keys": [], "blocked_ips": []}
    st = summary.get("stats", {})
    instances = summary.get("instances", [])
    keys = summary.get("keys", [])
    blocked_ips = summary.get("blocked_ips", [])
    ver_badges = " ".join(f'<span class="badge badge-info">v{html.escape(str(k))}: {v}</span>' for k, v in (st.get("versions") or {}).items())

    # Paralleler Live-API-Check für alle Instanzen (max. 2.5s Gesamtdauer)
    live_map: dict[str, tuple[bool, str]] = {}
    if instances:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(instances))) as pool:
            futs = {str(inst.get("instance_id") or ""): pool.submit(_probe_instance_push_api, inst) for inst in instances}
            for k_iid, fut in futs.items():
                try:
                    live_map[k_iid] = fut.result(timeout=3.0)
                except Exception:
                    live_map[k_iid] = (False, "Offline (Timeout)")
    live_online_count = sum(1 for ok, _ in live_map.values() if ok)

    inst_rows = []
    for inst in instances:
        iid = str(inst.get("instance_id") or "")
        is_live, live_detail = live_map.get(iid, (False, "Offline"))
        act = "🟢 Online (API)" if is_live else "🔴 Offline"
        act_cls = "badge-ok" if is_live else "badge-err"
        act_title = f' title="{html.escape(live_detail)}"'
        blk = '<span class="badge badge-err">Gesperrt</span>' if inst.get("is_blocked") else '<span class="badge badge-ok">OK</span>'
        blk_btn = (
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="unblock"><button class="btn btn-sm btn-success" type="submit">Entsperren</button></form>'
            if inst.get("is_blocked") else
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="block"><button class="btn btn-sm btn-danger" type="submit">Sperren</button></form>'
        )
        mnt_btn = (
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="unforce_maint"><button class="btn btn-sm" type="submit">Wartung aus</button></form>'
            if inst.get("force_maintenance") else
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="force_maint"><button class="btn btn-sm btn-danger" type="submit">Wartung an</button></form>'
        )
        sup_info = ""
        if inst.get("support_code") and inst.get("support_active_until"):
            pub_u = str(inst.get("public_url") or "").strip().rstrip("/")
            scode = str(inst.get("support_code") or "").strip()
            direct_btn = (
                f' <a class="btn btn-sm btn-success" href="{html.escape(pub_u)}/SALBackend/support-login?code={quote(scode)}" target="_blank" rel="noopener">🚀 Direkt ins Backend einloggen ↗</a>'
                if pub_u.startswith("http") else ""
            )
            sup_info = f'<br><span class="badge badge-ok">🆘 Support aktiv: <code>{html.escape(str(inst.get("support_username") or "sal-support"))}</code> / <code>{html.escape(scode)}</code></span>{direct_btn}'
        elif inst.get("support_requested"):
            sup_info = '<br><span class="badge badge-warn">📩 Support angefragt (wartet auf Admin-Zustimmung)</span>'
        sup_btn = f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="request_support"><button class="btn btn-sm" type="submit">🆘 Support anfragen</button></form>'
        be_allow = bool(inst.get("allow_admin_backend", True))
        be_btn = (
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="block_backend"><button class="btn btn-sm" type="submit">🔓 Backend erlaubt</button></form>'
            if be_allow else
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;"><input type="hidden" name="action" value="allow_backend"><button class="btn btn-sm btn-danger" type="submit">🔒 Backend gesperrt</button></form>'
        )
        del_btn = (
            f'<form method="post" action="{b}/licenses/instance/{quote(iid)}" style="display:inline;">'
            f'<input type="hidden" name="action" value="delete">'
            f'<button class="btn btn-sm btn-danger" type="submit" onclick="return confirm(\'Instanz dauerhaft aus der Übersicht löschen?\');">🗑️ Löschen</button></form>'
        )
        search_blob = f"{inst.get('domain') or ''} {inst.get('netbios_name') or ''} {iid} {inst.get('last_ip') or ''} {inst.get('app_version') or ''} {inst.get('contact_email') or ''} {inst.get('license_key') or 'Gratis'}".lower()
        inst_rows.append(f"""<tr class="lic-inst-row" data-search="{html.escape(search_blob)}" data-online="{'1' if is_live else '0'}" data-blocked="{'1' if inst.get('is_blocked') else '0'}">
          <td><strong>{html.escape(str(inst.get('domain') or inst.get('netbios_name') or iid))}</strong><br><small style="color:#64748b;">ID: <code>{html.escape(iid)}</code></small>{sup_info}</td>
          <td><span class="badge {act_cls}"{act_title}>{html.escape(act)}</span> {blk}<br><small style="color:#64748b;">{html.escape(live_detail)}</small></td>
          <td><code>{html.escape(str(inst.get('last_ip') or '-'))}</code></td>
          <td>v{html.escape(str(inst.get('app_version') or '-'))}</td>
          <td>{html.escape(str(inst.get('contact_email') or '-'))}</td>
          <td>{html.escape(str(inst.get('license_key') or 'Gratis'))}</td>
          <td><small>Erst: {html.escape(str(inst.get('first_seen_at') or '')[:16])}<br>Letzt: {html.escape(str(inst.get('last_seen_at') or '')[:16])} ({inst.get('checkins_count', 0)}×)</small></td>
          <td><div class="actions-inline">{sup_btn}{blk_btn}{be_btn}{mnt_btn}{del_btn}</div></td>
        </tr>""")

    key_rows = []
    for k in keys:
        kv = str(k.get("key") or "")
        st_b = '<span class="badge badge-ok">Aktiv</span>' if k.get("is_active") else '<span class="badge badge-err">Deaktiviert</span>'
        key_rows.append(f"""<tr>
          <td><code>{html.escape(kv)}</code></td>
          <td>{html.escape(str(k.get('holder_name') or '-'))}</td>
          <td>{st_b}</td>
          <td>{html.escape(str(k.get('expires_at') or 'Unbegrenzt')[:10])}</td>
          <td><div class="actions-inline">
            <form method="post" action="{b}/licenses/key/toggle" style="display:inline;"><input type="hidden" name="key" value="{html.escape(kv)}"><input type="hidden" name="field" value="is_active"><button class="btn btn-sm" type="submit">{'Deaktivieren' if k.get('is_active') else 'Aktivieren'}</button></form>
          </div></td>
        </tr>""")

    ip_rows = []
    for ip in blocked_ips:
        pat = str(ip.get("ip_pattern") or "")
        ip_rows.append(f"""<tr>
          <td><code>{html.escape(pat)}</code></td>
          <td>{html.escape(str(ip.get('reason') or '-'))}</td>
          <td>{html.escape(str(ip.get('created_at') or '')[:16])}</td>
          <td><form method="post" action="{b}/licenses/ip/unblock" style="display:inline;"><input type="hidden" name="ip_pattern" value="{html.escape(pat)}"><button class="btn btn-sm btn-success" type="submit">Entsperren</button></form></td>
        </tr>""")

    sup_email = str((summary.get("security_policy") or {}).get("support_email") or "info@sal-sys.de")
    sup_msgs = summary.get("support_messages") or []
    inst_opts = "".join(f'<option value="{html.escape(str(i.get("instance_id")))}">{html.escape(str(i.get("domain") or i.get("instance_id")))}</option>' for i in instances)
    sup_msg_rows = "".join(
        f'<tr><td><code>{html.escape(str(m.get("instance_id") or "")[:12])}</code></td>'
        f'<td><span class="badge {"badge-info" if m.get("sender") == "support" else "badge-warn"}">{"Du (Support)" if m.get("sender") == "support" else "Instanz-Admin"}</span></td>'
        f'<td>{html.escape(str(m.get("message") or ""))}</td>'
        f'<td><small>{html.escape(str(m.get("created_at") or "")[:19])}</small></td></tr>'
        for m in sup_msgs[:30]
    )

    body = f"""
    <div class="grid-kpi">
      <div class="card"><div class="kpi-val">{st.get('total_ever', 0)}</div><div class="kpi-lbl">Jemals installiert</div></div>
      <div class="card"><div class="kpi-val">{live_online_count}</div><div class="kpi-lbl">Online (Live-API)</div></div>
      <div class="card"><div class="kpi-val">{st.get('active_7d', 0)}</div><div class="kpi-lbl">Aktiv (&lt;7 Tage)</div></div>
      <div class="card"><div class="kpi-val">{st.get('historical', 0)}</div><div class="kpi-lbl">Historisch / Deinstalliert</div></div>
      <div class="card"><div class="kpi-val">{st.get('registered_email', 0)}</div><div class="kpi-lbl">Gratis-E-Mail</div></div>
      <div class="card"><div class="kpi-val">{st.get('licensed', 0)} / {st.get('blocked', 0)}</div><div class="kpi-lbl">Lizenziert / Gesperrt</div></div>
    </div>

    <div class="card" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
      <div><strong>Installierte Versionen:</strong> {ver_badges or '<span style="color:#64748b;">Noch keine Check-ins</span>'}</div>
      <form method="post" action="{b}/licenses/support-email" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <label style="margin:0;">Support-E-Mail auf Sperrseiten:</label>
        <input type="email" name="support_email" value="{html.escape(sup_email)}" style="width:220px;" required>
        <button class="btn btn-sm btn-primary" type="submit">💾 Speichern</button>
      </form>
    </div>

    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
        <h2 style="margin:0;">Alle registrierten &amp; historischen SAL-Suite-Instanzen</h2>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <input type="text" id="licInstSearch" placeholder="🔍 Live filtern (Domain, IP, Version, E-Mail, ID)..." style="width:290px;" oninput="filterLicInstances()">
          <select id="licInstStatus" style="width:165px;" onchange="filterLicInstances()">
            <option value="all">Alle Status</option>
            <option value="online">🟢 Nur Online</option>
            <option value="offline">🔴 Nur Offline</option>
            <option value="blocked">🚫 Nur Gesperrt</option>
          </select>
        </div>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>Instanz / URL</th><th>Status</th><th>IP</th><th>Version</th><th>E-Mail</th><th>Lizenz</th><th>Aktivität</th><th>Aktionen</th></tr></thead>
        <tbody id="licInstTbody">{''.join(inst_rows) or '<tr><td colspan="8" style="color:#64748b;">Noch keine Instanzen gemeldet.</td></tr>'}</tbody>
      </table></div>
    </div>
    <script>
      function filterLicInstances() {{
        var q = (document.getElementById('licInstSearch')?.value || '').toLowerCase();
        var st = document.getElementById('licInstStatus')?.value || 'all';
        document.querySelectorAll('#licInstTbody tr.lic-inst-row').forEach(function(tr) {{
          var okQ = (tr.getAttribute('data-search') || '').indexOf(q) !== -1;
          var okS = st === 'all'
            || (st === 'online' && tr.getAttribute('data-online') === '1')
            || (st === 'offline' && tr.getAttribute('data-online') === '0')
            || (st === 'blocked' && tr.getAttribute('data-blocked') === '1');
          tr.style.display = (okQ && okS) ? '' : 'none';
        }});
      }}
    </script>

    <div class="card">
      <h2 style="margin-top:0;">🔑 Lizenzschlüssel erzeugen &amp; verwalten</h2>
      <form method="post" action="{b}/licenses/key/create" class="form-grid" style="align-items:end;margin-bottom:14px;">
        <div><label>Lizenznehmer / Name</label><input type="text" name="holder_name" required placeholder="z. B. Max Mustermann"></div>
        <div><label>Gültigkeit (Tage, 0 = unbegrenzt)</label><input type="text" name="valid_days" value="365"></div>
        <div><label>Notiz</label><input type="text" name="notes" placeholder="Optional"></div>
        <div><button class="btn btn-primary" type="submit">➕ Schlüssel erstellen</button></div>
      </form>
      <div class="table-wrap"><table>
        <thead><tr><th>Schlüssel</th><th>Inhaber</th><th>Status</th><th>Ablauf</th><th>Aktionen</th></tr></thead>
        <tbody>{''.join(key_rows) or '<tr><td colspan="5" style="color:#64748b;">Noch keine Lizenzschlüssel erstellt.</td></tr>'}</tbody>
      </table></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">💬 Support-Chat mit Plattform-Admins</h2>
      <form method="post" action="{b}/licenses/support-chat/reply" class="form-grid" style="align-items:end;margin-bottom:14px;">
        <div><label>Ziel-Instanz</label><select name="instance_id" required>{inst_opts or '<option value="">Keine Instanz</option>'}</select></div>
        <div><label>Antwort / Nachricht</label><input type="text" name="message" required placeholder="Antwort an den Plattform-Admin..."></div>
        <div><button class="btn btn-primary" type="submit">📨 Antworten</button></div>
      </form>
      <div class="table-wrap"><table>
        <thead><tr><th>Instanz</th><th>Absender</th><th>Nachricht</th><th>Zeit</th></tr></thead>
        <tbody>{sup_msg_rows or '<tr><td colspan="4" style="color:#64748b;">Noch keine Support-Chat-Nachrichten.</td></tr>'}</tbody>
      </table></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">🚫 IP-Sperrliste</h2>
      <form method="post" action="{b}/licenses/ip/block" class="form-grid" style="align-items:end;margin-bottom:14px;">
        <div><label>IP-Adresse oder Präfix</label><input type="text" name="ip_pattern" required placeholder="z. B. 203.0.113.5 oder 203.0.113."></div>
        <div><label>Grund</label><input type="text" name="reason" value="Missbrauch"></div>
        <div><button class="btn btn-danger" type="submit">🚫 IP sperren</button></div>
      </form>
      <div class="table-wrap"><table>
        <thead><tr><th>IP / Präfix</th><th>Grund</th><th>Seit</th><th>Aktion</th></tr></thead>
        <tbody>{''.join(ip_rows) or '<tr><td colspan="4" style="color:#64748b;">Keine IPs gesperrt.</td></tr>'}</tbody>
      </table></div>
    </div>
    """
    return render_page(request, "licenses", "Instanzen- & Lizenz-Server", "Direkte Verwaltung aller Instanzen, Lizenzschlüssel & IP-Sperren – komplett im SAL Backend.", body, flash=flash, error=error)


def _post_license_server_action(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    _invalidate_lic_caches()
    try:
        with httpx.Client(timeout=4.0, trust_env=False) as client:
            r = client.post(f"{AGENCY_INTERNAL_URL}/internal/license-server/action", json=payload)
            if r.status_code < 400:
                return True, r.json()
    except Exception:
        pass
    return False, {}


@app.post("/licenses/instance/{instance_id}")
def licenses_instance_action(request: Request, instance_id: str, action: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, _ = _post_license_server_action({"op": "instance", "instance_id": instance_id, "action": action})
    return RedirectResponse(_url(request, "/licenses?" + ("flash=" + quote("Instanz aktualisiert.") if ok else "error=" + quote("Aktion fehlgeschlagen."))), status_code=303)


@app.post("/licenses/key/create")
def licenses_key_create(request: Request, holder_name: str = Form(...), valid_days: int = Form(365), notes: str = Form("")):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, data = _post_license_server_action({"op": "create_key", "holder_name": holder_name, "valid_days": valid_days, "notes": notes})
    if ok:
        return RedirectResponse(_url(request, "/licenses?flash=" + quote(f"Neuer Lizenzschlüssel erstellt: {data.get('key', '')}")), status_code=303)
    return RedirectResponse(_url(request, "/licenses?error=" + quote("Schlüssel konnte nicht erstellt werden.")), status_code=303)


@app.post("/licenses/key/toggle")
def licenses_key_toggle(request: Request, key: str = Form(...), field: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, _ = _post_license_server_action({"op": "toggle_key", "key": key, "field": field})
    return RedirectResponse(_url(request, "/licenses?" + ("flash=" + quote("Schlüssel aktualisiert.") if ok else "error=" + quote("Fehler."))), status_code=303)


@app.post("/licenses/ip/block")
def licenses_ip_block(request: Request, ip_pattern: str = Form(...), reason: str = Form("Missbrauch")):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, _ = _post_license_server_action({"op": "block_ip", "ip_pattern": ip_pattern, "reason": reason})
    return RedirectResponse(_url(request, "/licenses?" + ("flash=" + quote(f"IP {ip_pattern} gesperrt.") if ok else "error=" + quote("Fehler."))), status_code=303)


@app.post("/licenses/support-email")
def licenses_set_support_email(request: Request, support_email: str = Form("info@sal-sys.de")):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, _ = _post_license_server_action({"op": "set_support_email", "support_email": support_email.strip()})
    return RedirectResponse(_url(request, "/licenses?" + ("flash=" + quote(f"Support-E-Mail auf {support_email.strip()} gesetzt und gepusht.") if ok else "error=" + quote("Fehler."))), status_code=303)


@app.post("/licenses/support-chat/reply")
def licenses_support_chat_reply(request: Request, instance_id: str = Form(...), message: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, _ = _post_license_server_action({"op": "support_chat_reply", "instance_id": instance_id.strip(), "message": message.strip()})
    return RedirectResponse(_url(request, "/licenses?" + ("flash=" + quote("Antwort im Support-Chat gesendet.") if ok else "error=" + quote("Fehler."))), status_code=303)


@app.post("/licenses/ip/unblock")
def licenses_ip_unblock(request: Request, ip_pattern: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    ok, _ = _post_license_server_action({"op": "unblock_ip", "ip_pattern": ip_pattern})
    return RedirectResponse(_url(request, "/licenses?" + ("flash=" + quote(f"IP {ip_pattern} entsperrt.") if ok else "error=" + quote("Fehler."))), status_code=303)


# ==============================================================================
# 9. Nachrichten / Broadcast-Banner (oben) oder Fliegender Button (links)
# ==============================================================================
@app.get("/announcements", response_class=HTMLResponse)
def announcements_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    ann = load_state().get("announcement") or {}

    global_card = ""
    if LICENSE_SERVER_ENABLED:
        summary = fetch_license_server_summary() or {}
        g = summary.get("announcement") or {}
        global_card = f"""
        <div class="card" style="border:2px solid #2563eb;background:#f8faff;">
          <h2 style="margin-top:0;color:#1e40af;">🛰️ Globaler Broadcast an ALLE SAL-Suite-Instanzen weltweit</h2>
          <p style="color:#475569;margin-top:0;">Wird über deinen Lizenz-Server an alle verbundenen Instanzen ausgespielt (als schmaler Banner oben oder fliegender Button links).</p>
          <form method="post" action="{b}/announcements/global" style="display:flex;flex-direction:column;gap:12px;">
            <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="enabled" value="1" {"checked" if g.get("enabled") else ""}><strong>Globalen Broadcast aktivieren</strong></label>
            <div class="form-grid">
              <div><label>Darstellung</label><select name="style">
                <option value="banner" {"selected" if g.get("style") == "banner" else ""}>Schmaler Banner am oberen Seitenrand</option>
                <option value="floating_left" {"selected" if g.get("style") == "floating_left" else ""}>Fliegender Button am linken Rand</option>
              </select></div>
              <div><label>Sichtbar für</label><select name="audience">
                <option value="all" {"selected" if g.get("audience") == "all" else ""}>Alle Besucher &amp; Nutzer</option>
                <option value="admins" {"selected" if g.get("audience") == "admins" else ""}>Nur Administratoren</option>
              </select></div>
              <div><label>Farbe</label><select name="color">
                <option value="info" {"selected" if g.get("color") == "info" else ""}>Blau (Info)</option>
                <option value="warn" {"selected" if g.get("color") == "warn" else ""}>Gelb (Hinweis)</option>
                <option value="danger" {"selected" if g.get("color") == "danger" else ""}>Rot (Wichtig / Sicherheit)</option>
                <option value="success" {"selected" if g.get("color") == "success" else ""}>Grün (Neuigkeit)</option>
              </select></div>
            </div>
            <div class="form-grid">
              <div><label>Titel</label><input type="text" name="title" value="{html.escape(str(g.get('title') or 'Hinweis'))}"></div>
              <div><label>Optionaler Link</label><input type="url" name="link_url" value="{html.escape(str(g.get('link_url') or ''))}" placeholder="https://..."></div>
              <div><label>Link-Text</label><input type="text" name="link_label" value="{html.escape(str(g.get('link_label') or 'Mehr erfahren'))}"></div>
            </div>
            <div><label>Nachricht</label><textarea name="message">{html.escape(str(g.get('message') or ''))}</textarea></div>
            <div><button class="btn btn-primary" type="submit">🛰️ Globalen Broadcast senden</button></div>
          </form>
        </div>"""

    body = f"""
    <div class="card">
      <h2 style="margin-top:0;">📢 Lokaler Hinweis / Banner (Diese Instanz)</h2>
      <form method="post" action="{b}/announcements/local" style="display:flex;flex-direction:column;gap:12px;">
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="enabled" value="1" {"checked" if ann.get("enabled") else ""}><strong>Nachricht auf den Seiten dieser Instanz anzeigen</strong></label>
        <div class="form-grid">
          <div><label>Darstellung</label><select name="style">
            <option value="banner" {"selected" if ann.get("style") == "banner" else ""}>Schmaler Banner am oberen Seitenrand</option>
            <option value="floating_left" {"selected" if ann.get("style") == "floating_left" else ""}>Fliegender Button am linken Rand</option>
          </select></div>
          <div><label>Sichtbar für</label><select name="audience">
            <option value="all" {"selected" if ann.get("audience") == "all" else ""}>Alle Besucher &amp; Nutzer</option>
            <option value="admins" {"selected" if ann.get("audience") == "admins" else ""}>Nur Administratoren</option>
          </select></div>
          <div><label>Farbe</label><select name="color">
            <option value="info" {"selected" if ann.get("color") == "info" else ""}>Blau (Info)</option>
            <option value="warn" {"selected" if ann.get("color") == "warn" else ""}>Gelb (Hinweis)</option>
            <option value="danger" {"selected" if ann.get("color") == "danger" else ""}>Rot (Wichtig)</option>
            <option value="success" {"selected" if ann.get("color") == "success" else ""}>Grün (Neuigkeit)</option>
          </select></div>
        </div>
        <div class="form-grid">
          <div><label>Titel</label><input type="text" name="title" value="{html.escape(str(ann.get('title') or 'Hinweis'))}"></div>
          <div><label>Optionaler Link</label><input type="url" name="link_url" value="{html.escape(str(ann.get('link_url') or ''))}"></div>
          <div><label>Link-Text</label><input type="text" name="link_label" value="{html.escape(str(ann.get('link_label') or 'Mehr Infos'))}"></div>
        </div>
        <div><label>Nachricht</label><textarea name="message">{html.escape(str(ann.get('message') or ''))}</textarea></div>
        <div><button class="btn btn-primary" type="submit">💾 Lokale Nachricht speichern</button></div>
      </form>
    </div>
    {global_card}"""
    return render_page(request, "announcements", "Nachrichten, Banner & Info-Button", "Schicke Hinweise als schmalen oberen Banner oder fliegenden Button links (für Admins oder alle).", body, flash=flash, error=error)


@app.post("/announcements/local")
def announcements_local_save(
    request: Request, enabled: str = Form(""), style: str = Form("banner"), audience: str = Form("all"),
    color: str = Form("info"), title: str = Form("Hinweis"), message: str = Form(""),
    link_url: str = Form(""), link_label: str = Form("Mehr Infos"),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    state = load_state()
    state["announcement"] = {
        "enabled": enabled == "1",
        "style": style if style in {"banner", "floating_left"} else "banner",
        "audience": audience if audience in {"all", "admins"} else "all",
        "color": color if color in {"info", "warn", "danger", "success"} else "info",
        "title": title.strip()[:120],
        "message": message.strip()[:600],
        "link_url": link_url.strip()[:300],
        "link_label": link_label.strip()[:60],
    }
    append_action_log(state, f"Lokale Broadcast-Nachricht gespeichert (aktiv={enabled == '1'}, style={style})")
    return RedirectResponse(_url(request, "/announcements?flash=" + quote("Lokale Nachricht gespeichert.")), status_code=303)


@app.post("/announcements/global")
def announcements_global_save(
    request: Request, enabled: str = Form(""), style: str = Form("banner"), audience: str = Form("all"),
    color: str = Form("info"), title: str = Form("Hinweis"), message: str = Form(""),
    link_url: str = Form(""), link_label: str = Form("Mehr erfahren"),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/announcements"), status_code=303)
    ok, _ = _post_license_server_action({
        "op": "set_announcement",
        "enabled": enabled == "1",
        "style": style,
        "audience": audience,
        "color": color,
        "title": title,
        "message": message,
        "link_url": link_url,
        "link_label": link_label,
    })
    return RedirectResponse(_url(request, "/announcements?" + ("flash=" + quote("Globaler Broadcast gespeichert.") if ok else "error=" + quote("Lizenz-Server nicht erreichbar."))), status_code=303)


# ==============================================================================
# 10. Instanzübergreifendes Chat-Netzwerk (name@instanz) & Channel-Föderation
# ==============================================================================
@app.get("/federation", response_class=HTMLResponse)
def federation_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    fed = load_state().get("federation") or {}
    my_domain = str(fed.get("instance_domain") or "sal-suite").strip()
    peers = list(fed.get("peers") or [])
    msgs = list(fed.get("messages") or [])[-25:]
    mode = str(fed.get("channel_mode") or "live_proxy")

    msg_rows = "".join(
        f'<tr><td><span class="badge {"badge-info" if m.get("direction") == "out" else "badge-ok"}">{"Gesendet" if m.get("direction") == "out" else "Empfangen"}</span></td>'
        f'<td><code>{html.escape(str(m.get("from") or ""))}</code> → <code>{html.escape(str(m.get("to") or ""))}</code></td>'
        f'<td>{html.escape(str(m.get("body") or ""))}</td>'
        f'<td><small>{html.escape(str(m.get("ts") or "")[:19])}</small></td></tr>'
        for m in reversed(msgs)
    )

    remote_cat = fetch_remote_federation_catalog(load_state()) if fed.get("enabled") else {"peers_status": [], "music_artists": [], "music_tracks": [], "video_channels": [], "video_items": [], "chat_users": []}
    peer_status_html = " ".join(
        f'<span class="badge {"badge-ok" if ps.get("ok") else "badge-err"}">{html.escape(str(ps.get("peer")))}: {"Verbunden" if ps.get("ok") else html.escape(str(ps.get("error") or "Offline"))}</span>'
        for ps in remote_cat.get("peers_status", [])
    )
    fed_chan_rows = "".join(
        f'<tr><td><strong>{html.escape(str(c.get("name") or ""))}</strong><br><small style="color:#64748b;">{html.escape(str(c.get("handle") or ""))}@{html.escape(str(c.get("instance") or ""))}</small></td>'
        f'<td><span class="badge badge-info">{html.escape(str(c.get("instance") or ""))}</span></td>'
        f'<td>{html.escape(str(c.get("description") or "-")[:100])}</td></tr>'
        for c in remote_cat.get("video_channels", [])
    )
    fed_track_rows = "".join(
        f'<tr><td><strong>{html.escape(str(t.get("title") or ""))}</strong><br><small style="color:#64748b;">{html.escape(str(t.get("artist_name") or ""))}@{html.escape(str(t.get("instance") or ""))}</small></td>'
        f'<td><audio controls preload="none" src="{b}{html.escape(str(t.get("proxy_stream_url") or ""))}" style="height:32px;max-width:260px;"></audio></td></tr>'
        for t in remote_cat.get("music_tracks", [])[:25]
    )
    fed_user_badges = " ".join(
        f'<span class="badge badge-info">{html.escape(str(u.get("federated_address") or ""))}</span>'
        for u in remote_cat.get("chat_users", [])[:40]
    )

    body = f"""
    <div class="card">
      <h2 style="margin-top:0;">🌍 Föderations-Einstellungen (Chat, Musik &amp; Video-Channels)</h2>
      <p style="color:#475569;margin-top:0;">
        Verbinde deine SAL Suite mit anderen SAL-Instanzen. Nutzer sind instanzübergreifend unter
        <code>name@{html.escape(my_domain)}</code> erreichbar – Musik &amp; Videos werden direkt ohne Umleitung gestreamt.
      </p>
      <div style="margin-bottom:12px;">{peer_status_html or '<span class="badge badge-muted">Noch keine aktiven Partner-Instanzen verbunden</span>'}</div>
      <form method="post" action="{b}/federation/config" style="display:flex;flex-direction:column;gap:12px;">
        <label style="display:flex;align-items:center;gap:8px;"><input type="checkbox" name="enabled" value="1" {"checked" if fed.get("enabled") else ""}><strong>Instanzübergreifendes Föderations-Netzwerk aktivieren</strong></label>
        <div class="form-grid">
          <div><label>Eigene Instanz-Adresse (für name@adresse)</label><input type="text" name="instance_domain" value="{html.escape(my_domain)}" placeholder="z. B. sal-sys.de"></div>
          <div><label>Fremde Channels &amp; Musik laden (Modus)</label><select name="channel_mode">
            <option value="live_proxy" {"selected" if mode == "live_proxy" else ""}>Live laden (kein lokaler Speicher, direkt von Partner-Instanz)</option>
            <option value="cached" {"selected" if mode == "cached" else ""}>Mit Zwischenspeicher (Cache für schnelleres Laden)</option>
          </select></div>
        </div>
        <div><label>Verbundene Partner-Instanzen (eine URL pro Zeile, z. B. https://sal-sys.de)</label><textarea name="peers">{html.escape(chr(10).join(peers))}</textarea></div>
        <div><button class="btn btn-primary" type="submit">💾 Föderation speichern</button></div>
      </form>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">🎬 Föderierte Video-Channels von Partner-Instanzen ({len(remote_cat.get('video_channels', []))})</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Channel</th><th>Instanz</th><th>Beschreibung</th></tr></thead>
        <tbody>{fed_chan_rows or '<tr><td colspan="3" style="color:#64748b;">Keine fremden Channels geladen (prüfe ob Föderation auf beiden Instanzen aktiv ist).</td></tr>'}</tbody>
      </table></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">🎵 Föderierte Artists &amp; Musik (Direkt abspielbar ohne Umleitung · {len(remote_cat.get('music_tracks', []))} Tracks)</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Track &amp; Artist@Instanz</th><th>Direkt-Player (Proxy)</th></tr></thead>
        <tbody>{fed_track_rows or '<tr><td colspan="2" style="color:#64748b;">Noch keine fremden Tracks geladen.</td></tr>'}</tbody>
      </table></div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">👥 Erreichbare Chat-Nutzer anderer Instanzen ({len(remote_cat.get('chat_users', []))})</h2>
      <div style="display:flex;flex-wrap:wrap;gap:6px;">{fed_user_badges or '<span style="color:#64748b;">Noch keine fremden Chat-Nutzer gefunden.</span>'}</div>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">💬 Instanzübergreifende Nachricht senden (name@server_instanz)</h2>
      <form method="post" action="{b}/federation/send" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid">
          <div><label>Empfänger (Format: benutzer@instanz-domain)</label><input type="text" name="recipient" required placeholder="z. B. admin@sal-sys.de oder sandro@demo2.sal-sys.de"></div>
          <div><label>Absender-Name</label><input type="text" name="sender_name" value="{html.escape(get_current_admin(request) or ADMIN_USERNAME)}"></div>
        </div>
        <div><label>Nachricht</label><textarea name="body" required placeholder="Hallo auf die andere SAL-Instanz!"></textarea></div>
        <div><button class="btn btn-primary" type="submit">📨 Über SAL-Netzwerk senden</button></div>
      </form>
    </div>

    <div class="card">
      <h2 style="margin-top:0;">📬 Föderations-Chat-Verlauf ({len(msgs)})</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Richtung</th><th>Von → An</th><th>Nachricht</th><th>Zeit</th></tr></thead>
        <tbody>{msg_rows or '<tr><td colspan="4" style="color:#64748b;">Noch keine instanzübergreifenden Nachrichten.</td></tr>'}</tbody>
      </table></div>
    </div>
    """
    return render_page(request, "federation", "Instanzübergreifendes Chat- & Channel-Netzwerk", "Chatten mit name@server-adresse und gemeinsame Channel-Föderation zwischen SAL-Suite-Instanzen.", body, flash=flash, error=error)


@app.post("/federation/config")
def federation_config_save(
    request: Request, enabled: str = Form(""), instance_domain: str = Form(""),
    channel_mode: str = Form("live_proxy"), peers: str = Form(""),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    state = load_state()
    fed = state.setdefault("federation", {})
    fed["enabled"] = enabled == "1"
    fed["instance_domain"] = instance_domain.strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
    fed["channel_mode"] = channel_mode if channel_mode in {"live_proxy", "cached"} else "live_proxy"
    fed["peers"] = [ln.strip().rstrip("/") for ln in peers.splitlines() if ln.strip().startswith("http")]
    append_action_log(state, f"Föderation aktualisiert (aktiv={fed['enabled']}, domain={fed['instance_domain']}, peers={len(fed['peers'])})")
    return RedirectResponse(_url(request, "/federation?flash=" + quote("Föderations-Einstellungen gespeichert.")), status_code=303)


@app.post("/federation/send")
def federation_send_message(request: Request, recipient: str = Form(...), sender_name: str = Form("admin"), body: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    rec = recipient.strip()
    if "@" not in rec:
        return RedirectResponse(_url(request, "/federation?error=" + quote("Bitte Format benutzer@instanz-domain verwenden.")), status_code=303)
    target_user, target_host = rec.split("@", 1)
    target_host = target_host.strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
    state = load_state()
    my_dom = str((state.get("federation") or {}).get("instance_domain") or "sal-suite")
    sender_addr = f"{sender_name.strip()}@{my_dom}"
    payload = {"from": sender_addr, "to": f"{target_user.strip()}@{target_host}", "body": body.strip()[:2000], "ts": datetime.now(timezone.utc).isoformat()}

    delivered = False
    last_err = ""
    with httpx.Client(timeout=6.0) as client:
        for url in (f"https://backend.{target_host}/api/federation/v1/messages", f"https://{target_host}/SALBackend/api/federation/v1/messages"):
            try:
                r = client.post(url, json=payload)
                if r.status_code < 400:
                    delivered = True
                    break
                last_err = f"HTTP {r.status_code}"
            except Exception as exc:
                last_err = str(exc)

    msgs = list(state.setdefault("federation", {}).setdefault("messages", []))
    msgs.append({**payload, "direction": "out", "delivered": delivered})
    state["federation"]["messages"] = msgs[-100:]
    save_state(state)
    if delivered:
        return RedirectResponse(_url(request, "/federation?flash=" + quote(f"Nachricht an {rec} zugestellt!")), status_code=303)
    return RedirectResponse(_url(request, "/federation?error=" + quote(f"Ziel-Instanz {target_host} nicht erreichbar ({last_err}). Nachricht lokal vorgemerkt.")), status_code=303)


@app.post("/api/federation/v1/messages")
async def federation_receive_message(request: Request):
    """Offener Föderations-Empfangsendpunkt für Nachrichten von anderen SAL-Suite-Instanzen."""
    state = load_state()
    fed = state.setdefault("federation", {})
    if not fed.get("enabled"):
        return JSONResponse({"ok": False, "detail": "Föderation ist auf dieser Instanz deaktiviert."}, status_code=403)
    payload = await request.json()
    msg = {
        "from": str(payload.get("from") or "").strip()[:160],
        "to": str(payload.get("to") or "").strip()[:160],
        "body": str(payload.get("body") or "").strip()[:2000],
        "ts": str(payload.get("ts") or datetime.now(timezone.utc).isoformat())[:40],
        "direction": "in",
    }
    if not msg["from"] or not msg["body"]:
        return JSONResponse({"ok": False, "detail": "Ungültige Nachricht."}, status_code=422)
    msgs = list(fed.get("messages") or [])
    msgs.append(msg)
    fed["messages"] = msgs[-100:]
    save_state(state)
    return JSONResponse({"ok": True})


_FED_CATALOG_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _peer_candidate_urls(peer: str, suffix: str) -> list[str]:
    clean = peer.strip().rstrip("/")
    host = clean.removeprefix("https://").removeprefix("http://").split("/", 1)[0]
    urls = [f"{clean}/SALBackend{suffix}"]
    if not host.startswith("backend."):
        urls.append(f"https://backend.{host}{suffix}")
    return urls


def fetch_remote_federation_catalog(state: dict[str, Any]) -> dict[str, Any]:
    """Lädt Channels, Videos, Artists, Tracks & Chat-Nutzer von allen Partner-Instanzen (Live oder mit Cache)."""
    fed = state.get("federation") or {}
    empty = {"peers_status": [], "music_artists": [], "music_tracks": [], "video_channels": [], "video_items": [], "chat_users": []}
    if not fed.get("enabled"):
        return empty
    mode = str(fed.get("channel_mode") or "live_proxy")
    if mode == "cached" and _FED_CATALOG_CACHE["data"] and (time.time() - _FED_CATALOG_CACHE["ts"] < 120):
        return _FED_CATALOG_CACHE["data"]

    agg = {"peers_status": [], "music_artists": [], "music_tracks": [], "video_channels": [], "video_items": [], "chat_users": []}
    with httpx.Client(timeout=5.0, trust_env=False) as client:
        for peer in (fed.get("peers") or []):
            ok = False
            err = "nicht erreichbar"
            for url in _peer_candidate_urls(peer, "/api/federation/v1/catalog"):
                try:
                    r = client.get(url)
                    if r.status_code == 200:
                        d = r.json()
                        if d.get("ok"):
                            inst_dom = str(d.get("instance") or peer)
                            for a in d.get("music_artists", []):
                                agg["music_artists"].append({**a, "peer": peer, "instance": inst_dom, "federated_name": f"{a.get('name')}@{inst_dom}"})
                            for t in d.get("music_tracks", []):
                                tid = t.get("id")
                                agg["music_tracks"].append({**t, "peer": peer, "instance": inst_dom, "proxy_stream_url": f"/federation/proxy/track?peer={quote(peer)}&id={tid}"})
                            for c in d.get("video_channels", []):
                                agg["video_channels"].append({**c, "peer": peer, "instance": inst_dom})
                            for v in d.get("video_items", []):
                                vid = v.get("id")
                                agg["video_items"].append({**v, "peer": peer, "instance": inst_dom, "proxy_stream_url": f"/federation/proxy/video?peer={quote(peer)}&id={vid}"})
                            for u in d.get("chat_users", []):
                                agg["chat_users"].append({**u, "peer": peer, "instance": inst_dom})
                            ok = True
                            err = ""
                            break
                    else:
                        err = f"HTTP {r.status_code}"
                except Exception as exc:
                    err = str(exc)[:80]
            agg["peers_status"].append({"peer": peer, "ok": ok, "error": err})
    if mode == "cached":
        _FED_CATALOG_CACHE["data"] = agg
        _FED_CATALOG_CACHE["ts"] = time.time()
    return agg


@app.get("/api/federation/v1/catalog")
def federation_public_catalog():
    """Offener Föderations-Katalog: liefert Artists, Tracks, Video-Channels, Videos & Chat-Nutzer dieser Instanz."""
    state = load_state()
    fed = state.get("federation") or {}
    if not fed.get("enabled"):
        return JSONResponse({"ok": False, "detail": "Föderation deaktiviert"}, status_code=403)
    inst_dom = str(fed.get("instance_domain") or "sal-suite")
    ov = fetch_platform_overviews()
    seen_users: set[str] = set()
    chat_users = []
    for pk in ("videos", "music", "social"):
        for u in ov.get(pk, {}).get("users", []):
            uname = str(u.get("username") or "").strip()
            if uname and uname.lower() not in seen_users:
                seen_users.add(uname.lower())
                chat_users.append({"username": uname, "federated_address": f"{uname}@{inst_dom}"})
    return JSONResponse({
        "ok": True,
        "instance": inst_dom,
        "music_artists": [{"id": a.get("id"), "name": a.get("name"), "handle": a.get("handle", ""), "country": a.get("country", "")} for a in ov.get("music", {}).get("artists", [])],
        "music_tracks": [{"id": t.get("id"), "title": t.get("title"), "artist_id": t.get("artist_id"), "artist_name": t.get("artist_name", ""), "album_title": t.get("album_title", "")} for t in ov.get("music", {}).get("tracks", [])[:150]],
        "video_channels": [{"id": c.get("id"), "name": c.get("name"), "handle": c.get("handle", ""), "description": c.get("description", "")} for c in ov.get("videos", {}).get("channels", [])],
        "video_items": [{"id": v.get("id"), "title": v.get("title"), "channel_id": v.get("channel_id"), "channel_name": v.get("channel_name", "")} for v in ov.get("videos", {}).get("videos", [])[:150]],
        "chat_users": chat_users,
    })


@app.get("/api/federation/v1/stream/track/{track_id}")
def federation_stream_local_track(track_id: int, request: Request):
    """Streamt einen lokalen SAL-Music-Track an verbundene Partner-Instanzen (inkl. Range-Header)."""
    if not (load_state().get("federation") or {}).get("enabled"):
        return Response(status_code=403)
    hdrs = {}
    if request.headers.get("range"):
        hdrs["Range"] = request.headers["range"]
    with httpx.Client(timeout=30.0) as client:
        for base in MUSIC_INTERNAL_CANDIDATES:
            try:
                r = client.get(f"{base}/stream/public/{track_id}", headers=hdrs)
                if r.status_code in (200, 206):
                    resp_h = {k: v for k, v in r.headers.items() if k.lower() in {"content-type", "content-length", "content-range", "accept-ranges"}}
                    return Response(content=r.content, status_code=r.status_code, headers=resp_h)
            except Exception:
                continue
    return Response(status_code=404)


@app.get("/api/federation/v1/stream/video/{video_id}")
def federation_stream_local_video(video_id: int, request: Request):
    """Streamt ein lokales SAL-Videos-Video an verbundene Partner-Instanzen (inkl. Range-Header)."""
    if not (load_state().get("federation") or {}).get("enabled"):
        return Response(status_code=403)
    hdrs = {}
    if request.headers.get("range"):
        hdrs["Range"] = request.headers["range"]
    with httpx.Client(timeout=30.0) as client:
        for base in VIDEO_INTERNAL_CANDIDATES:
            try:
                r = client.get(f"{base}/media/{video_id}", headers=hdrs)
                if r.status_code in (200, 206):
                    resp_h = {k: v for k, v in r.headers.items() if k.lower() in {"content-type", "content-length", "content-range", "accept-ranges"}}
                    return Response(content=r.content, status_code=r.status_code, headers=resp_h)
            except Exception:
                continue
    return Response(status_code=404)


@app.get("/federation/proxy/track")
def federation_proxy_remote_track(peer: str, id: int, request: Request):
    """Zero-Redirect Audio-Proxy: spielt Musik einer Partner-Instanz direkt auf dieser Instanz ab."""
    fed = load_state().get("federation") or {}
    if not fed.get("enabled") or peer.rstrip("/") not in [p.rstrip("/") for p in (fed.get("peers") or [])]:
        return Response(status_code=403)
    hdrs = {"Range": request.headers["range"]} if request.headers.get("range") else {}
    with httpx.Client(timeout=30.0, trust_env=False) as client:
        for url in _peer_candidate_urls(peer, f"/api/federation/v1/stream/track/{id}"):
            try:
                r = client.get(url, headers=hdrs)
                if r.status_code in (200, 206):
                    resp_h = {k: v for k, v in r.headers.items() if k.lower() in {"content-type", "content-length", "content-range", "accept-ranges"}}
                    return Response(content=r.content, status_code=r.status_code, headers=resp_h)
            except Exception:
                continue
    return Response(status_code=404)


@app.get("/federation/proxy/video")
def federation_proxy_remote_video(peer: str, id: int, request: Request):
    """Zero-Redirect Video-Proxy: spielt Videos einer Partner-Instanz direkt auf dieser Instanz ab."""
    fed = load_state().get("federation") or {}
    if not fed.get("enabled") or peer.rstrip("/") not in [p.rstrip("/") for p in (fed.get("peers") or [])]:
        return Response(status_code=403)
    hdrs = {"Range": request.headers["range"]} if request.headers.get("range") else {}
    with httpx.Client(timeout=30.0, trust_env=False) as client:
        for url in _peer_candidate_urls(peer, f"/api/federation/v1/stream/video/{id}"):
            try:
                r = client.get(url, headers=hdrs)
                if r.status_code in (200, 206):
                    resp_h = {k: v for k, v in r.headers.items() if k.lower() in {"content-type", "content-length", "content-range", "accept-ranges"}}
                    return Response(content=r.content, status_code=r.status_code, headers=resp_h)
            except Exception:
                continue
    return Response(status_code=404)


@app.get("/internal/federation/remote-catalog")
def internal_federation_remote_catalog():
    """Interner Aggregator für SAL Music, SAL Videos und SAL Chat dieser Instanz."""
    return JSONResponse(fetch_remote_federation_catalog(load_state()))


@app.get("/api/federation/v1/channels")
def federation_public_channels():
    """Liefert öffentliche Channels dieser Instanz für Partner-Instanzen (Live-Proxy oder Cache)."""
    state = load_state()
    fed = state.get("federation") or {}
    if not fed.get("enabled"):
        return JSONResponse({"ok": False, "channels": []}, status_code=403)
    overviews = fetch_platform_overviews()
    chans = [
        {"id": c.get("id"), "name": c.get("name"), "handle": c.get("handle"), "description": c.get("description", ""), "instance": fed.get("instance_domain", "")}
        for c in overviews.get("videos", {}).get("channels", [])
    ]
    return JSONResponse({"ok": True, "instance": fed.get("instance_domain", ""), "mode": fed.get("channel_mode", "live_proxy"), "channels": chans})


# ==============================================================================
# Health & Interne Policy-APIs
# ==============================================================================
DOCS_TARGETS: list[tuple[str, str, str]] = [
    ("suite", "🏠 Gesamte Suite", ""),
    ("videos", "🎬 SAL Videos", "SAL Video"),
    ("music", "🎵 SAL Music", "SAL Music"),
    ("social", "🌐 SAL Social", "SAL Social"),
    ("chat", "💬 SAL Chat", "SAL Chat"),
    ("cloud", "☁️ SAL Cloud", "SAL Cloud"),
    ("pictures", "🖼️ SAL Photos", "SAL Pictures"),
    ("artist", "🎤 SAL Artist", "SAL Artist"),
    ("git", "🐙 SAL GitHub", "SAL GitHub"),
    ("backend", "⚙️ SAL Backend", "SAL Backend"),
]


def _resolve_doc_file(doc_type: str, target_key: str) -> tuple[Path, str]:
    fname = "CHANGELOG.md" if doc_type == "changelog" else "ROADMAP.md"
    sub = ""
    label = "Gesamte Suite"
    for k, lbl, folder in DOCS_TARGETS:
        if k == target_key:
            sub, label = folder, lbl
            break
    base_dir = COMPOSE_DIR / sub if sub else COMPOSE_DIR
    p = base_dir / fname
    if not p.exists() and (base_dir / fname.lower()).exists():
        p = base_dir / fname.lower()
    return p, label


@app.get("/docs-manager", response_class=HTMLResponse)
def docs_manager_page(request: Request, doc: str = "roadmap", target: str = "suite", flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    doc_type = "changelog" if doc == "changelog" else "roadmap"
    doc_path, target_label = _resolve_doc_file(doc_type, target)
    content = ""
    if doc_path.exists():
        try:
            content = doc_path.read_text(encoding="utf-8")
        except Exception:
            content = ""
    else:
        content = f"# {target_label} – {'Changelog' if doc_type == 'changelog' else 'Roadmap'}\n\n## v{APP_VERSION}\n- \n"

    type_tabs = (
        f'<a class="btn {"btn-primary" if doc_type == "roadmap" else ""}" href="{b}/docs-manager?doc=roadmap&target={quote(target)}">🗺️ Roadmap</a>'
        f'<a class="btn {"btn-primary" if doc_type == "changelog" else ""}" href="{b}/docs-manager?doc=changelog&target={quote(target)}">📝 Changelog</a>'
    )
    plat_tabs = "".join(
        f'<a class="btn btn-sm {"btn-primary" if target == k else ""}" href="{b}/docs-manager?doc={doc_type}&target={k}">{lbl}</a>'
        for k, lbl, _ in DOCS_TARGETS
    )
    tpl_snippet = (
        f"## v{APP_VERSION} ({time.strftime('%Y-%m-%d')})\n- Neu: \n\n"
        if doc_type == "changelog" else
        f"### Geplant (v{APP_VERSION}+)\n- [ ] \n\n"
    )
    body = f"""
    <div class="card">
      <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:14px;">{type_tabs}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;padding-top:12px;border-top:1px solid #e2e8f0;">{plat_tabs}</div>
    </div>
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:10px;">
        <div>
          <h2 style="margin:0;">{html.escape(target_label)} · {'Changelog' if doc_type == 'changelog' else 'Roadmap'}</h2>
          <small style="color:#64748b;">Datei: <code>{html.escape(str(doc_path))}</code> {'(vorhanden)' if doc_path.exists() else '(wird beim Speichern neu angelegt)'}</small>
        </div>
        <button type="button" class="btn btn-sm" onclick="insertDocTemplate()">➕ Neuen v{html.escape(APP_VERSION)}-Eintrag oben einfügen</button>
      </div>
      <form method="post" action="{b}/docs-manager/save" style="display:flex;flex-direction:column;gap:12px;">
        <input type="hidden" name="doc" value="{doc_type}">
        <input type="hidden" name="target" value="{html.escape(target)}">
        <textarea id="docMarkdownEditor" name="content" style="min-height:460px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;line-height:1.55;">{html.escape(content)}</textarea>
        <div style="display:flex;justify-content:flex-end;gap:10px;">
          <button type="submit" class="btn btn-primary">💾 {'Changelog' if doc_type == 'changelog' else 'Roadmap'} speichern</button>
        </div>
      </form>
    </div>
    <script>
      function insertDocTemplate() {{
        const ta = document.getElementById('docMarkdownEditor');
        if (!ta) return;
        const snip = {json.dumps(tpl_snippet)};
        const lines = ta.value.split('\\n');
        if (lines.length && lines[0].startsWith('#')) {{
          ta.value = lines[0] + '\\n\\n' + snip + lines.slice(1).join('\\n').replace(/^\\n+/, '');
        }} else {{
          ta.value = snip + ta.value;
        }}
        ta.focus();
      }}
    </script>
    """
    return render_page(request, "docs", "Zentrale Roadmap- & Changelog-Verwaltung", "Bearbeite die Roadmap und den Changelog der gesamten Suite sowie jeder einzelnen Plattform zentral per Tabs.", body, flash=flash, error=error)


@app.post("/docs-manager/save")
def docs_manager_save(request: Request, doc: str = Form("roadmap"), target: str = Form("suite"), content: str = Form("")):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    doc_type = "changelog" if doc == "changelog" else "roadmap"
    doc_path, target_label = _resolve_doc_file(doc_type, target)
    try:
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(content.replace("\r\n", "\n"), encoding="utf-8")
        return RedirectResponse(_url(request, f"/docs-manager?doc={doc_type}&target={quote(target)}&flash=" + quote(f"{target_label} ({doc_path.name}) gespeichert.")), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, f"/docs-manager?doc={doc_type}&target={quote(target)}&error=" + quote(f"Speichern fehlgeschlagen: {exc}")), status_code=303)


# ==============================================================================
# 9. Patch- & App-Downloads-Verwaltung (nur auf eigener Instanz aktiv!)
# ==============================================================================
APP_DOWNLOADS_DIR = COMPOSE_DIR / "app-downloads"
APP_DOWNLOADS_ARCHIVE = APP_DOWNLOADS_DIR / "archive"
APP_MANIFEST_PATH = APP_DOWNLOADS_DIR / "manifest.json"


def _fmt_bytes(num: int) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024.0:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} TB"


def _load_app_manifest() -> dict[str, Any]:
    APP_DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    APP_DOWNLOADS_ARCHIVE.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {"apps": {}}
    if APP_MANIFEST_PATH.is_file():
        try:
            loaded = json.loads(APP_MANIFEST_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("apps"), dict):
                data = loaded
        except Exception:
            pass

    # Bestehende Dateien in /workspace/app-downloads/ automatisch erkennen & eintragen
    known_files = {str((entry.get("current") or {}).get("filename") or "") for entry in data["apps"].values()}
    changed = False
    for fp in sorted(APP_DOWNLOADS_DIR.iterdir()):
        if not fp.is_file() or fp.name in ("manifest.json", ".gitkeep") or fp.name.startswith("."):
            continue
        if fp.name in known_files:
            # Größe aktualisieren
            for entry in data["apps"].values():
                if (entry.get("current") or {}).get("filename") == fp.name:
                    entry["current"]["size"] = fp.stat().st_size
            continue
        aid = re.sub(r"[^a-z0-9]+", "-", fp.stem.lower()).strip("-") or "app"
        ext = fp.suffix.lower()
        plat = "Android" if ext == ".apk" else ("Windows" if ext in (".exe", ".msi") else ("macOS" if ext == ".dmg" else "Desktop / Paket"))
        mtime = datetime.fromtimestamp(fp.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        data["apps"][aid] = {
            "id": aid,
            "name": fp.stem.replace("-", " ").replace("_", " "),
            "platform": plat,
            "current": {
                "version": APP_VERSION,
                "filename": fp.name,
                "size": fp.stat().st_size,
                "uploaded_at": mtime,
                "changelog": "",
            },
            "previous": None,
        }
        changed = True
    if changed or not APP_MANIFEST_PATH.is_file():
        _save_app_manifest(data)
    return data


def _save_app_manifest(data: dict[str, Any]) -> None:
    APP_DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    APP_MANIFEST_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _fetch_git_repos() -> tuple[list[dict[str, Any]], str]:
    st = load_state()
    gcfg = st.get("patch_git_config") or {}
    custom_url = str(gcfg.get("sal_git_url") or "").strip().rstrip("/")
    candidates = [u for u in [custom_url, GIT_INTERNAL_URL, "http://sal-git:8000", GIT_PUBLIC_URL] if u]
    secrets_to_try = list(dict.fromkeys([s for s in (str(gcfg.get("sal_git_secret") or "").strip(), SSO_SHARED_SECRET, SESSION_SECRET) if s]))
    last_err = "SAL GitHub nicht erreichbar"
    for base in candidates:
        for sec in secrets_to_try:
            try:
                r = httpx.get(
                    f"{base}/internal/agency/repos",
                    headers={"X-SAL-SSO-Secret": sec, "Authorization": f"Bearer {sec}"},
                    timeout=5.0,
                    verify=False,
                )
                if r.status_code == 200:
                    return (r.json().get("repos") or []), f"✅ Verbunden mit {base}"
                last_err = f"{base} antwortete mit HTTP {r.status_code}"
            except Exception as exc:
                last_err = f"{base}: {str(exc)[:80]}"
    return [], f"⚠️ {last_err}"


@app.post("/patch-manager/git-config")
def patch_manager_git_config(
    request: Request,
    sal_git_url: str = Form(""),
    sal_git_secret: str = Form(""),
    github_repo_url: str = Form(""),
    github_token: str = Form(""),
    github_branch: str = Form("main"),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)
    st = load_state()
    gcfg = st.setdefault("patch_git_config", {})
    gcfg["sal_git_url"] = sal_git_url.strip().rstrip("/")
    if sal_git_secret.strip():
        gcfg["sal_git_secret"] = sal_git_secret.strip()
    gcfg["github_repo_url"] = github_repo_url.strip()
    if github_token.strip():
        gcfg["github_token"] = github_token.strip()
    gcfg["github_branch"] = (github_branch.strip() or "main")
    save_state(st)
    return RedirectResponse(_url(request, "/patch-manager?flash=" + quote("Git- & GitHub.com-Anbindung gespeichert!")), status_code=303)


@app.get("/patch-manager", response_class=HTMLResponse)
def patch_manager_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)

    b = _base(request)
    repos, git_conn_status = _fetch_git_repos()
    gcfg = (load_state().get("patch_git_config") or {})
    gh_url = str(gcfg.get("github_repo_url") or "")
    gh_has_tok = bool(gcfg.get("github_token"))
    gh_branch = str(gcfg.get("github_branch") or "main")
    manifest = _load_app_manifest()
    apps = list((manifest.get("apps") or {}).values())

    repo_opts = "".join(
        f'<option value="{r["id"]}">🐙 SAL Git: {html.escape(r["owner"])} / {html.escape(r["name"])} ({html.escape(r.get("default_branch") or "main")})</option>'
        for r in repos
    )
    if gh_url:
        repo_opts += f'<option value="github_direct">🌐 GitHub.com direkt: {html.escape(gh_url)} ({html.escape(gh_branch)})</option>'
    repo_rows = []
    for r in repos:
        r_url = f"{GIT_PUBLIC_URL}/{r['owner']}/{r['slug']}"
        vis = '<span class="badge badge-warn">🔒 Privat</span>' if r.get("is_private") else '<span class="badge badge-ok">🌐 Öffentlich</span>'
        mir_btn = (
            f'<form method="post" action="{b}/patch-manager/git-mirror/{r["id"]}" style="display:inline;">'
            f'<button class="btn btn-sm btn-primary" type="submit">⬆️ Zu GitHub spiegeln</button></form>'
            if r.get("mirror_url")
            else '<span class="badge badge-muted">Kein Spiegel</span>'
        )
        repo_rows.append(f"""<tr>
          <td><strong>🐙 {html.escape(r['owner'])} / {html.escape(r['name'])}</strong><br><small style="color:#64748b;">{html.escape(r.get('description') or 'Keine Beschreibung')}</small></td>
          <td><code>{html.escape(r.get('default_branch') or 'main')}</code> {vis}</td>
          <td><small>{html.escape(r.get('mirror_last_sync') or '—')}<br>{html.escape(r.get('mirror_last_status') or '')}</small></td>
          <td><div class="actions-inline">{mir_btn}<a class="btn btn-sm" href="{html.escape(r_url)}" target="_blank">Öffnen ↗</a></div></td>
        </tr>""")

    if gh_url:
        gh_web = gh_url[:-4] if gh_url.endswith(".git") else gh_url
        repo_rows.append(f"""<tr>
          <td><strong>🌐 GitHub.com: {html.escape(gh_web)}</strong><br><small style="color:#64748b;">Extern angebundenes GitHub-Repository (direkter Patch-Push möglich)</small></td>
          <td><code>{html.escape(gh_branch)}</code> <span class="badge badge-info">🌐 GitHub.com</span></td>
          <td><small>{'🔑 Token gespeichert' if gh_has_tok else '⚠️ Kein Token hinterlegt'}</small></td>
          <td><div class="actions-inline"><a class="btn btn-sm" href="{html.escape(gh_web)}" target="_blank">Öffnen ↗</a></div></td>
        </tr>""")

    app_opts = '<option value="__new__">➕ Neue Anwendung anlegen</option>' + "".join(
        f'<option value="{html.escape(str(a["id"]))}">{html.escape(str(a["name"]))} ({html.escape(str(a.get("platform") or ""))}) – aktuell v{html.escape(str((a.get("current") or {}).get("version") or "?"))}</option>'
        for a in apps
    )
    app_rows = []
    for a in apps:
        aid = str(a["id"])
        cur = a.get("current") or {}
        prev = a.get("previous")
        cur_fname = str(cur.get("filename") or "")
        cur_url = f"{PUBLIC_BASE_URL}/app-downloads/{quote(cur_fname)}" if cur_fname else ""
        cur_html = (
            f'<span class="badge badge-ok">v{html.escape(str(cur.get("version") or "-"))}</span> '
            f'<a href="{html.escape(cur_url)}" target="_blank"><strong>{html.escape(cur_fname)}</strong></a>'
            f'<br><small style="color:#64748b;">{_fmt_bytes(int(cur.get("size") or 0))} · {html.escape(str(cur.get("uploaded_at") or ""))}</small>'
            + (f'<br><small>{html.escape(str(cur.get("changelog") or ""))}</small>' if cur.get("changelog") else "")
            if cur_fname else '<span class="badge badge-muted">—</span>'
        )
        if prev and prev.get("archive_filename"):
            prev_url = f"{PUBLIC_BASE_URL}/app-downloads/archive/{quote(str(prev['archive_filename']))}"
            prev_html = (
                f'<span class="badge badge-info">v{html.escape(str(prev.get("version") or "-"))}</span> '
                f'<a href="{html.escape(prev_url)}" target="_blank">{html.escape(str(prev.get("archive_filename")))}</a>'
                f'<br><small style="color:#64748b;">{_fmt_bytes(int(prev.get("size") or 0))} · {html.escape(str(prev.get("uploaded_at") or ""))}</small>'
            )
            rb_btn = (
                f'<form method="post" action="{b}/patch-manager/app-rollback/{quote(aid)}" style="display:inline;">'
                f'<button class="btn btn-sm" type="submit" onclick="return confirm(\'Auf vorherige Version zurücksetzen?\');">↩️ Rollback</button></form>'
            )
        else:
            prev_html = '<span style="color:#94a3b8;font-size:12px;">Noch keine Vorgänger-Version</span>'
            rb_btn = ""
        del_btn = (
            f'<form method="post" action="{b}/patch-manager/app-delete/{quote(aid)}" style="display:inline;">'
            f'<button class="btn btn-sm btn-danger" type="submit" onclick="return confirm(\'App aus Downloads entfernen?\');">🗑️</button></form>'
        )
        app_rows.append(f"""<tr>
          <td><strong>📱 {html.escape(str(a.get('name') or aid))}</strong><br><span class="badge badge-muted">{html.escape(str(a.get('platform') or 'App'))}</span></td>
          <td>{cur_html}</td>
          <td>{prev_html}</td>
          <td><div class="actions-inline">{rb_btn}{del_btn}</div></td>
        </tr>""")

    cur_pm_ver = _read_central_version()
    st_pm = load_state()
    ucfg_pm = st_pm.get("system_update") or {}
    pm_repo_url = str(ucfg_pm.get("repo_url") or DEFAULT_UPDATE_GIT_URL)
    pm_branch = str(ucfg_pm.get("branch") or DEFAULT_UPDATE_GIT_BRANCH)
    pm_remote_ver = _check_remote_git_version(pm_repo_url, pm_branch)
    pm_ver_badge = (
        f'<span class="badge badge-warn">🆕 Update verfügbar: v{html.escape(pm_remote_ver)}</span>'
        if pm_remote_ver and pm_remote_ver != cur_pm_ver
        else (f'<span class="badge badge-ok">✅ Aktuell (v{html.escape(cur_pm_ver)})</span>' if pm_remote_ver else '<span class="badge badge-muted">Remote-Version nicht abrufbar</span>')
    )
    body = f"""
    <div class="grid-kpi">
      <div class="card"><div class="kpi-val">v{html.escape(cur_pm_ver)}</div><div class="kpi-lbl">Aktuelle Version (VERSION-Datei)</div></div>
      <div class="card"><div class="kpi-val">{('v' + html.escape(pm_remote_ver)) if pm_remote_ver else '—'}</div><div class="kpi-lbl">Aktuellste Server-Version (git.sal-sys.de)</div></div>
      <div class="card"><div class="kpi-val" style="font-size:15px;">{pm_ver_badge}</div><div class="kpi-lbl">Versions-Abgleich · <a href="{b}/system-update">System Updaten →</a></div></div>
    </div>
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
        <div>
          <h2 style="margin:0;">🐙 Eigene SAL GitHub Repositories ({len(repos)})</h2>
          <p class="muted" style="margin:4px 0 0;">Status: <strong>{html.escape(git_conn_status)}</strong> · Übersicht deiner eigenen Git-Repositories inkl. 1-Klick GitHub.com-Spiegelung.</p>
        </div>
        <a class="btn btn-primary" href="{html.escape(GIT_PUBLIC_URL)}/" target="_blank">🐙 SAL GitHub öffnen ↗</a>
      </div>
      <table>
        <thead><tr><th>Repository</th><th>Branch &amp; Sichtbarkeit</th><th>Letzte GitHub-Spiegelung</th><th>Aktionen</th></tr></thead>
        <tbody>{"".join(repo_rows) or '<tr><td colspan="4" class="muted">Keine Repositories in SAL GitHub gefunden (Stelle sicher, dass <code>sal-git</code> neu gebaut wurde).</td></tr>'}</tbody>
      </table>
      <details style="margin-top:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px;">
        <summary style="cursor:pointer;font-weight:700;">🔗 Git- &amp; GitHub.com-Anbindung konfigurieren {('✅ GitHub.com verbunden' if gh_url else '')}</summary>
        <form method="post" action="{b}/patch-manager/git-config" style="margin-top:12px;">
          <div class="grid-2" style="margin-bottom:10px;">
            <div><label>SAL GitHub Interne URL (optional, Standard: http://sal-git:8000)</label><input type="text" name="sal_git_url" value="{html.escape(str(gcfg.get('sal_git_url') or ''))}" placeholder="http://sal-git:8000"></div>
            <div><label>SAL GitHub API-Secret (optional, Standard: SSO-Secret)</label><input type="password" name="sal_git_secret" placeholder="leer lassen = automatisch"></div>
          </div>
          <div class="grid-2" style="margin-bottom:10px;">
            <div><label>Externes GitHub.com Repository (HTTPS-URL)</label><input type="url" name="github_repo_url" value="{html.escape(gh_url)}" placeholder="https://github.com/xXSandro1994Xx/SAL-SUITE.git"></div>
            <div><label>GitHub.com Personal Access Token (PAT)</label><input type="password" name="github_token" placeholder="{'•••••••• (gespeichert)' if gh_has_tok else 'ghp_...'}"></div>
          </div>
          <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;">
            <div style="width:160px;"><label>GitHub Branch</label><input type="text" name="github_branch" value="{html.escape(gh_branch)}"></div>
            <button type="submit" class="btn btn-primary">💾 Anbindung speichern</button>
          </div>
        </form>
      </details>
    </div>

    <div class="card" style="border:1px solid #93c5fd;background:#f8fbff;">
      <h2 style="margin:0 0 6px;">📦 Patch / Update in eigenes Git einspielen (Dateien &amp; komplette Ordner)</h2>
      <p class="muted" style="margin:0 0 14px;">Ziehe mehrere Dateien oder komplette Ordner inkl. Unterordner per Drag &amp; Drop hinein — sie werden direkt als Commit in dein SAL-Git-Repository geladen.</p>
      <div class="grid-2" style="margin-bottom:12px;">
        <div>
          <label>Ziel-Repository</label>
          <select id="pmRepoId">{repo_opts or '<option value="">Kein Repo vorhanden</option>'}</select>
        </div>
        <div>
          <label>Ziel-Unterordner im Repo (optional)</label>
          <input type="text" id="pmTargetDir" placeholder="leer = Hauptverzeichnis (z. B. SAL Video)">
        </div>
      </div>
      <div class="grid-2" style="margin-bottom:12px;">
        <div>
          <label>Patch- / Commit-Nachricht</label>
          <input type="text" id="pmCommitMsg" value="Patch-Update über SAL Backend" placeholder="z. B. Fix Shorts Player &amp; Pictures Cache">
        </div>
        <div>
          <label>Neue zentrale VERSION (optional, z. B. 2.0.1)</label>
          <input type="text" id="pmNewVersion" placeholder="leer lassen = VERSION unverändert">
        </div>
      </div>
      <div id="pmDropZone" style="border:2px dashed #60a5fa;border-radius:12px;padding:24px;text-align:center;background:#fff;cursor:pointer;margin-bottom:12px;">
        <div style="font-size:28px;margin-bottom:4px;">📂⬆️</div>
        <strong>Dateien oder ganze Ordner inkl. Unterordner hier ablegen</strong>
        <div class="muted" style="margin:4px 0 12px;">Ordnerstruktur bleibt vollständig erhalten (.git &amp; __pycache__ werden automatisch ignoriert)</div>
        <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-bottom:8px;">
          <button type="button" class="btn btn-primary" onclick="document.getElementById('pmFolderInput').click()">📁 Ordner zur Liste hinzufügen</button>
          <button type="button" class="btn" onclick="document.getElementById('pmFilesInput').click()">📄 Dateien zur Liste hinzufügen</button>
        </div>
        <div class="muted" style="font-size:12px;margin-bottom:6px;">💡 Tipp: Du kannst beide Buttons nacheinander nutzen (alles landet in einer gemeinsamen Liste) — oder im Explorer <strong>Dateien &amp; Ordner gleichzeitig markieren und zusammen hier reinziehen</strong>!</div>
        <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:#475569;cursor:pointer;">
          <input type="checkbox" id="pmKeepRootFolder" checked style="width:auto;"> Obersten ausgewählten Ordnernamen beibehalten (Haken raus = Inhalt direkt ins Zielverzeichnis)
        </label>
        <input id="pmFilesInput" type="file" multiple style="display:none;">
        <input id="pmFolderInput" type="file" webkitdirectory directory multiple style="display:none;">
      </div>
      <div id="pmQueueBox" style="display:none;margin-bottom:12px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <strong id="pmQueueCount">0 Dateien</strong>
          <button type="button" class="btn btn-sm" onclick="pmClearQueue()">🗑️ Liste leeren</button>
        </div>
        <div id="pmQueueList" style="max-height:190px;overflow:auto;border:1px solid #e2e8f0;border-radius:10px;background:#fff;padding:6px 10px;font-size:12.5px;"></div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
        <label style="display:flex;align-items:center;gap:8px;margin:0;cursor:pointer;">
          <input type="checkbox" id="pmMirrorNow" checked> Nach dem Upload direkt zu GitHub.com spiegeln
        </label>
        <div style="display:flex;align-items:center;gap:12px;">
          <span id="pmUploadStatus" class="muted"></span>
          <button type="button" id="pmSubmitBtn" class="btn btn-primary" onclick="pmSubmitPatch('{b}/patch-manager/git-upload')">🚀 Patch jetzt einspielen</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
        <div>
          <h2 style="margin:0;">📱 App-Downloads (Aktuelle &amp; Vorherige Version)</h2>
          <p class="muted" style="margin:4px 0 0;">Verwaltet <code>/app-downloads/</code>. Die jeweils neueste Version wird automatisch allen Nutzern auf den Plattformen &amp; im SSO-Portal zum Download angeboten.</p>
        </div>
      </div>

      <form method="post" action="{b}/patch-manager/app-upload" enctype="multipart/form-data" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:18px;">
        <h3 style="margin:0 0 10px;">⬆️ Neue App-Version hochladen</h3>
        <div class="grid-2" style="margin-bottom:10px;">
          <div>
            <label>Bestehende App aktualisieren oder neu anlegen</label>
            <select name="app_id" id="pmAppSelect" onchange="var nw=this.value==='__new__';document.getElementById('pmNewAppFields').style.display=nw?'grid':'none';">{app_opts}</select>
          </div>
          <div>
            <label>Neue Versionsnummer</label>
            <input type="text" name="version" placeholder="z. B. 2.0.1" required>
          </div>
        </div>
        <div id="pmNewAppFields" class="grid-2" style="margin-bottom:10px;">
          <div><label>Name der neuen App</label><input type="text" name="app_name" placeholder="z. B. SAL Video Android"></div>
          <div>
            <label>Plattform</label>
            <select name="platform">
              <option value="Android">📱 Android (.apk)</option>
              <option value="Windows">🪟 Windows (.exe / .msi / .zip)</option>
              <option value="macOS">🍎 macOS (.dmg / .zip)</option>
              <option value="Linux">🐧 Linux (.AppImage / .deb)</option>
            </select>
          </div>
        </div>
        <div class="grid-2" style="margin-bottom:12px;">
          <div><label>App-Datei auswählen</label><input type="file" name="file" required></div>
          <div><label>Änderungen / Changelog (optional)</label><input type="text" name="changelog" placeholder="z. B. Neuer Shorts-Player &amp; Bugfixes"></div>
        </div>
        <button type="submit" class="btn btn-primary">⬆️ Version veröffentlichen (alte Version automatisch archivieren)</button>
      </form>

      <table>
        <thead><tr><th>Anwendung</th><th>Aktuelle Version (Live für Nutzer)</th><th>Vorherige Version (Archiv)</th><th>Aktionen</th></tr></thead>
        <tbody>{"".join(app_rows) or '<tr><td colspan="4" class="muted">Noch keine App-Downloads vorhanden.</td></tr>'}</tbody>
      </table>
    </div>

    <script>
      (function() {{
        var q = [];
        function render() {{
          var box = document.getElementById('pmQueueBox');
          var cnt = document.getElementById('pmQueueCount');
          var lst = document.getElementById('pmQueueList');
          if (!q.length) {{ box.style.display = 'none'; lst.innerHTML = ''; return; }}
          box.style.display = 'block';
          cnt.textContent = q.length + ' Datei(en) bereit zum Einspielen';
          lst.innerHTML = q.slice(0, 120).map(function(x, i) {{
            return '<div style="display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px solid #f1f5f9;"><span>📄 ' + x.relPath.replace(/</g,'&lt;') + '</span><button type="button" style="border:none;background:none;color:#dc2626;cursor:pointer;" onclick="pmRemove(' + i + ')">✕</button></div>';
          }}).join('') + (q.length > 120 ? '<div class="muted" style="padding:4px 0;">... und ' + (q.length - 120) + ' weitere Datei(en)</div>' : '');
        }}
        window.pmClearQueue = function() {{ q = []; render(); }};
        window.pmRemove = function(i) {{ q.splice(i, 1); render(); }};
        function addF(f, rp) {{
          var clean = (rp || f.webkitRelativePath || f.name || '').replace(/\\\\/g, '/').replace(/^\\/+/, '');
          if (!clean || clean.indexOf('.git/') === 0 || clean.indexOf('/.git/') !== -1 || clean.indexOf('__pycache__') !== -1) return;
          if (!q.some(function(x) {{ return x.relPath === clean; }})) q.push({{ file: f, relPath: clean }});
        }}
        function walk(entry, prefix) {{
          return new Promise(function(resolve) {{
            if (!entry) return resolve();
            if (entry.isFile) {{
              entry.file(function(f) {{ addF(f, (prefix ? prefix + '/' : '') + f.name); resolve(); }}, resolve);
            }} else if (entry.isDirectory) {{
              if (entry.name === '.git' || entry.name === '__pycache__') return resolve();
              var r = entry.createReader(), all = [];
              function next() {{
                r.readEntries(function(b) {{
                  if (!b.length) Promise.all(all.map(function(e) {{ return walk(e, (prefix ? prefix + '/' : '') + entry.name); }})).then(resolve);
                  else {{ all = all.concat(Array.prototype.slice.call(b)); next(); }}
                }}, resolve);
              }}
              next();
            }} else resolve();
          }});
        }}
        var fi = document.getElementById('pmFilesInput'), di = document.getElementById('pmFolderInput'), dz = document.getElementById('pmDropZone');
        if (fi) fi.addEventListener('change', function(e) {{ Array.prototype.forEach.call(e.target.files || [], function(f) {{ addF(f, f.name); }}); render(); e.target.value = ''; }});
        if (di) di.addEventListener('change', function(e) {{
          var keepRoot = !!(document.getElementById('pmKeepRootFolder') && document.getElementById('pmKeepRootFolder').checked);
          Array.prototype.forEach.call(e.target.files || [], function(f) {{
            var rp = f.webkitRelativePath || f.name;
            if (!keepRoot && rp.indexOf('/') !== -1) rp = rp.slice(rp.indexOf('/') + 1);
            addF(f, rp);
          }});
          render();
          e.target.value = '';
        }});
        if (dz) {{
          ['dragenter','dragover'].forEach(function(ev) {{ dz.addEventListener(ev, function(e) {{ e.preventDefault(); dz.style.background = '#eff6ff'; }}); }});
          ['dragleave','drop'].forEach(function(ev) {{ dz.addEventListener(ev, function(e) {{ e.preventDefault(); dz.style.background = '#fff'; }}); }});
          dz.addEventListener('drop', function(e) {{
            var items = e.dataTransfer && e.dataTransfer.items;
            if (items && items.length && items[0].webkitGetAsEntry) {{
              var jobs = [];
              for (var i = 0; i < items.length; i++) {{ var en = items[i].webkitGetAsEntry(); if (en) jobs.push(walk(en, '')); }}
              Promise.all(jobs).then(render);
            }} else {{
              Array.prototype.forEach.call((e.dataTransfer && e.dataTransfer.files) || [], function(f) {{ addF(f, f.name); }});
              render();
            }}
          }});
        }}
        window.pmSubmitPatch = async function(url) {{
          var rid = document.getElementById('pmRepoId').value;
          var st = document.getElementById('pmUploadStatus');
          var btn = document.getElementById('pmSubmitBtn');
          if (!rid) {{ st.innerHTML = '<span style="color:#dc2626;">Bitte Ziel-Repository auswählen.</span>'; return; }}
          if (!q.length) {{ st.innerHTML = '<span style="color:#dc2626;">Bitte zuerst Dateien oder Ordner auswählen.</span>'; return; }}
          btn.disabled = true;
          btn.textContent = '⏳ Spiele Patch ein...';
          st.textContent = 'Übertrage ' + q.length + ' Datei(en)...';
          try {{
            var fd = new FormData();
            fd.append('repo_id', rid);
            fd.append('target_dir', document.getElementById('pmTargetDir').value || '');
            fd.append('commit_message', document.getElementById('pmCommitMsg').value || 'Patch-Update');
            fd.append('new_version', document.getElementById('pmNewVersion').value || '');
            fd.append('mirror_now', document.getElementById('pmMirrorNow').checked ? '1' : '0');
            q.forEach(function(x) {{ fd.append('files', x.file, x.file.name); fd.append('relative_paths', x.relPath); }});
            var resp = await fetch(url, {{ method: 'POST', body: fd }});
            var data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error((data && (data.error || data.detail)) || ('HTTP ' + resp.status));
            window.location.href = '{b}/patch-manager?flash=' + encodeURIComponent(data.message || 'Patch erfolgreich eingespielt!');
          }} catch (err) {{
            st.innerHTML = '<span style="color:#dc2626;font-weight:700;">❌ ' + (err.message || err) + '</span>';
            btn.disabled = false;
            btn.textContent = '🚀 Patch jetzt einspielen';
          }}
        }};
      }})();
    </script>
    """
    return render_page(request, "patches", "Patches & App-Updates", "Eigene Git-Repositories patchen & App-Downloads versioniert veröffentlichen.", body, flash=flash, error=error)


@app.post("/patch-manager/git-mirror/{repo_id}")
def patch_manager_git_mirror(request: Request, repo_id: int):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)
    try:
        r = httpx.post(
            f"{GIT_INTERNAL_URL}/internal/agency/repos/{repo_id}/mirror",
            headers={"X-SAL-SSO-Secret": SSO_SHARED_SECRET},
            timeout=120.0,
        )
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if data.get("ok"):
            return RedirectResponse(_url(request, "/patch-manager?flash=" + quote(str(data.get("message") or "Zu GitHub gespiegelt!"))), status_code=303)
        return RedirectResponse(_url(request, "/patch-manager?error=" + quote(str(data.get("message") or f"Fehler HTTP {r.status_code}"))), status_code=303)
    except Exception as exc:
        return RedirectResponse(_url(request, "/patch-manager?error=" + quote(f"SAL GitHub nicht erreichbar: {exc}")), status_code=303)


@app.post("/patch-manager/git-upload")
async def patch_manager_git_upload(
    request: Request,
    repo_id: str = Form(...),
    target_dir: str = Form(""),
    commit_message: str = Form("Patch-Update über SAL Backend"),
    new_version: str = Form(""),
    mirror_now: str = Form("0"),
    files: list[UploadFile] = File(...),
    relative_paths: list[str] = Form(default=[]),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return JSONResponse({"ok": False, "error": "Nicht angemeldet."}, status_code=401)
    if not LICENSE_SERVER_ENABLED:
        return JSONResponse({"ok": False, "error": "Nicht aktiviert."}, status_code=403)
    if repo_id == "github_direct":
        gcfg = (load_state().get("patch_git_config") or {})
        gh_url = str(gcfg.get("github_repo_url") or "").strip()
        gh_tok = str(gcfg.get("github_token") or "").strip()
        gh_branch = str(gcfg.get("github_branch") or "main").strip() or "main"
        if not gh_url:
            return JSONResponse({"ok": False, "error": "Keine GitHub.com-URL konfiguriert."}, status_code=400)
        import urllib.parse as _up
        parsed = _up.urlparse(gh_url)
        auth_url = _up.urlunparse((parsed.scheme, f"x-access-token:{_up.quote(gh_tok, safe='')}@{parsed.hostname}" + (f":{parsed.port}" if parsed.port else ""), parsed.path, "", "", "")) if gh_tok else gh_url
        tmp_dir = DATA_DIR / f"tmp_gh_{secrets.token_hex(5)}"
        try:
            tmp_dir.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
            subprocess.run(["git", "clone", "--depth", "1", "--branch", gh_branch, auth_url, str(tmp_dir)], check=True, capture_output=True, text=True, env=env)
            subprocess.run(["git", "config", "user.name", "SAL Backend"], cwd=str(tmp_dir), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "admin@sal-sys.de"], cwd=str(tmp_dir), check=True, capture_output=True)
            prefix_parts = [p for p in target_dir.replace("\\", "/").split("/") if p and p not in (".", "..", ".git")]
            written = 0
            root_res = tmp_dir.resolve()
            for idx, up in enumerate(files):
                rp = relative_paths[idx] if idx < len(relative_paths) and relative_paths[idx] else (up.filename or "")
                parts = [p for p in rp.replace("\\", "/").split("/") if p and p not in (".", "..")]
                if not parts or ".git" in parts or "__pycache__" in parts:
                    continue
                dst = (tmp_dir.joinpath(*(prefix_parts + parts))).resolve()
                if root_res not in dst.parents:
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(await up.read())
                written += 1
            if new_version.strip():
                (tmp_dir / "VERSION").write_text(new_version.strip() + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(tmp_dir), check=True, capture_output=True)
            st_out = subprocess.run(["git", "status", "--porcelain"], cwd=str(tmp_dir), check=True, capture_output=True, text=True).stdout.strip()
            if st_out:
                subprocess.run(["git", "commit", "-m", commit_message.strip()[:300]], cwd=str(tmp_dir), check=True, capture_output=True)
                subprocess.run(["git", "push", "origin", gh_branch], cwd=str(tmp_dir), check=True, capture_output=True, text=True, env=env)
            return JSONResponse({"ok": True, "message": f"✅ {written} Datei(en) direkt zu GitHub.com ({gh_branch}) gepusht!"})
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).replace(gh_tok, "***") if gh_tok else (exc.stderr or str(exc))
            return JSONResponse({"ok": False, "error": f"GitHub-Push-Fehler: {err[:300]}"}, status_code=500)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    try:
        st = load_state()
        gcfg = st.get("patch_git_config") or {}
        base_git = str(gcfg.get("sal_git_url") or "").strip().rstrip("/") or GIT_INTERNAL_URL
        sec = str(gcfg.get("sal_git_secret") or "").strip() or SSO_SHARED_SECRET
        mp_files = []
        for up in files:
            content = await up.read()
            mp_files.append(("files", (up.filename or "file.bin", content, up.content_type or "application/octet-stream")))
        form_data: dict[str, Any] = {
            "target_dir": target_dir,
            "commit_message": commit_message,
            "new_version": new_version,
            "mirror_now": mirror_now,
            "relative_paths": list(relative_paths),
        }
        with httpx.Client(timeout=300.0, verify=False) as client:
            r = client.post(
                f"{base_git}/internal/agency/repos/{int(repo_id)}/upload",
                headers={"X-SAL-SSO-Secret": sec, "Authorization": f"Bearer {sec}"},
                data=form_data,
                files=mp_files,
            )
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Upload fehlgeschlagen: {exc}"}, status_code=500)


@app.post("/patch-manager/app-upload")
async def patch_manager_app_upload(
    request: Request,
    app_id: str = Form("__new__"),
    app_name: str = Form(""),
    platform: str = Form("Android"),
    version: str = Form(...),
    changelog: str = Form(""),
    file: UploadFile = File(...),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)

    manifest = _load_app_manifest()
    apps = manifest.setdefault("apps", {})
    orig_name = Path(file.filename or "app.bin").name
    ext = Path(orig_name).suffix.lower() or ".bin"
    ver_clean = re.sub(r"[^A-Za-z0-9._-]+", "", version.strip()) or "1.0.0"

    if app_id == "__new__" or app_id not in apps:
        clean_name = (app_name or Path(orig_name).stem).strip()
        aid = re.sub(r"[^a-z0-9]+", "-", clean_name.lower()).strip("-") or f"app-{secrets.token_hex(3)}"
        target_filename = re.sub(r"[^A-Za-z0-9._-]+", "-", orig_name)
        entry = {
            "id": aid,
            "name": clean_name,
            "platform": platform.strip() or "App",
            "current": None,
            "previous": None,
        }
    else:
        aid = app_id
        entry = apps[aid]
        cur = entry.get("current") or {}
        target_filename = str(cur.get("filename") or re.sub(r"[^A-Za-z0-9._-]+", "-", orig_name))
        # Bisherige aktuelle Version automatisch nach archive/ verschieben
        cur_path = APP_DOWNLOADS_DIR / target_filename
        if cur and cur_path.is_file():
            old_ver = re.sub(r"[^A-Za-z0-9._-]+", "", str(cur.get("version") or "prev"))
            arch_name = f"{Path(target_filename).stem}_v{old_ver}{Path(target_filename).suffix}"
            shutil.copy2(cur_path, APP_DOWNLOADS_ARCHIVE / arch_name)
            entry["previous"] = {
                "version": cur.get("version") or old_ver,
                "filename": target_filename,
                "archive_filename": arch_name,
                "size": cur_path.stat().st_size,
                "uploaded_at": cur.get("uploaded_at") or "",
                "changelog": cur.get("changelog") or "",
            }

    raw_bytes = await file.read()
    if not raw_bytes:
        return RedirectResponse(_url(request, "/patch-manager?error=" + quote("Hochgeladene Datei war leer.")), status_code=303)

    dest = APP_DOWNLOADS_DIR / target_filename
    dest.write_bytes(raw_bytes)
    entry["current"] = {
        "version": ver_clean,
        "filename": target_filename,
        "size": len(raw_bytes),
        "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "changelog": changelog.strip()[:300],
    }
    apps[aid] = entry
    _save_app_manifest(manifest)
    return RedirectResponse(_url(request, "/patch-manager?flash=" + quote(f"{entry['name']} v{ver_clean} erfolgreich veröffentlicht!")), status_code=303)


@app.post("/patch-manager/app-rollback/{app_id}")
def patch_manager_app_rollback(request: Request, app_id: str):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)
    manifest = _load_app_manifest()
    entry = (manifest.get("apps") or {}).get(app_id)
    if not entry or not entry.get("previous"):
        return RedirectResponse(_url(request, "/patch-manager?error=" + quote("Keine vorherige Version vorhanden.")), status_code=303)
    prev = entry["previous"]
    arch_p = APP_DOWNLOADS_ARCHIVE / str(prev["archive_filename"])
    cur = entry.get("current") or {}
    target_fn = str(cur.get("filename") or prev.get("filename") or prev["archive_filename"])
    if not arch_p.is_file():
        return RedirectResponse(_url(request, "/patch-manager?error=" + quote("Archiv-Datei nicht gefunden.")), status_code=303)
    shutil.copy2(arch_p, APP_DOWNLOADS_DIR / target_fn)
    entry["current"] = {
        "version": prev.get("version") or "prev",
        "filename": target_fn,
        "size": arch_p.stat().st_size,
        "uploaded_at": prev.get("uploaded_at") or "",
        "changelog": prev.get("changelog") or "",
    }
    _save_app_manifest(manifest)
    return RedirectResponse(_url(request, "/patch-manager?flash=" + quote(f"Rollback auf v{prev.get('version')} durchgeführt!")), status_code=303)


@app.post("/patch-manager/app-delete/{app_id}")
def patch_manager_app_delete(request: Request, app_id: str):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if not LICENSE_SERVER_ENABLED:
        return RedirectResponse(_url(request, "/"), status_code=303)
    manifest = _load_app_manifest()
    entry = (manifest.get("apps") or {}).pop(app_id, None)
    if entry:
        cur_fn = str((entry.get("current") or {}).get("filename") or "")
        if cur_fn and (APP_DOWNLOADS_DIR / cur_fn).is_file():
            try:
                (APP_DOWNLOADS_DIR / cur_fn).unlink()
            except OSError:
                pass
        _save_app_manifest(manifest)
    return RedirectResponse(_url(request, "/patch-manager?flash=" + quote("App entfernt.")), status_code=303)


# ==============================================================================
# 10. System Updaten (für ALLE Instanzen – zieht Updates direkt von git.sal-sys.de mit Live-Fortschritt!)
# ==============================================================================
DEFAULT_UPDATE_GIT_URL = os.getenv("SAL_UPDATE_GIT_URL", "https://git.sal-sys.de/sandro/SAL-SUITE.git").strip()
DEFAULT_UPDATE_GIT_BRANCH = os.getenv("SAL_UPDATE_GIT_BRANCH", "main").strip() or "main"

SYS_UPDATE_STATUS_FILE = DATA_DIR / "system_update_status.json"

_SYS_UPDATE_JOB: dict[str, Any] = {
    "running": False,
    "percent": 0,
    "step": "Bereit",
    "done": False,
    "ok": True,
    "logs": [],
    "updated_at": 0.0,
}


def _save_sys_update_job(job: dict[str, Any]) -> None:
    try:
        job["updated_at"] = time.time()
        tmp = SYS_UPDATE_STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, SYS_UPDATE_STATUS_FILE)
    except Exception:
        pass


def _load_sys_update_job() -> dict[str, Any]:
    default = {"running": False, "percent": 0, "step": "Bereit", "done": False, "ok": True, "logs": [], "updated_at": 0.0}
    try:
        if SYS_UPDATE_STATUS_FILE.exists():
            data = json.loads(SYS_UPDATE_STATUS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                merged = {**default, **data}
                # Falls ein früherer Container-Neustart einen laufenden Job abgebrochen hat (>15 Min. kein Update)
                if merged.get("running") and merged.get("updated_at") and (time.time() - float(merged["updated_at"])) > 900:
                    merged["running"] = False
                return merged
    except Exception:
        pass
    return dict(_SYS_UPDATE_JOB)


def _sys_update_log(pct: int, step: str, line: str = "") -> None:
    _SYS_UPDATE_JOB["percent"] = pct
    _SYS_UPDATE_JOB["step"] = step
    if line:
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        _SYS_UPDATE_JOB["logs"].append(f"[{ts}] {line}")
        if len(_SYS_UPDATE_JOB["logs"]) > 250:
            _SYS_UPDATE_JOB["logs"] = _SYS_UPDATE_JOB["logs"][-250:]
    _save_sys_update_job(_SYS_UPDATE_JOB)


def _run_system_update_worker(repo_url: str, branch: str, rebuild_services: bool) -> None:
    try:
        _SYS_UPDATE_JOB.update({"running": True, "percent": 5, "step": "Initialisiere Update...", "done": False, "ok": True, "logs": []})
        _sys_update_log(8, "Prüfe Update-Quelle", f"Quelle: {repo_url} (Branch: {branch})")
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        ws = str(COMPOSE_DIR)
        git_cfg = [
            "-c", "safe.directory=*",
            "-c", "http.version=HTTP/1.1",
            "-c", "http.sslVerify=false",
            "-c", "http.postBuffer=524288000",
            "-c", "http.lowSpeedLimit=0",
            "-c", "http.lowSpeedTime=999999",
        ]

        had_git = (COMPOSE_DIR / ".git").exists()
        if not had_git:
            _sys_update_log(12, "Initialisiere Git im Workspace", "Kein .git erkannt – richte Remote ein...")
            subprocess.run(["git", *git_cfg, "init"], cwd=ws, check=True, capture_output=True, text=True, env=env)
            subprocess.run(["git", *git_cfg, "remote", "add", "origin", repo_url], cwd=ws, check=False, capture_output=True, text=True, env=env)
        else:
            subprocess.run(["git", *git_cfg, "remote", "set-url", "origin", repo_url], cwd=ws, check=False, capture_output=True, text=True, env=env)

        _sys_update_log(20, "Lade neueste Version von SAL Git...", f"git fetch origin {branch}")
        fetch_attempts = [
            ["git", *git_cfg, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "--depth", "1", "--no-tags", "origin", branch],
            ["git", *git_cfg, "fetch", "--no-tags", "origin", branch],
            ["git", *git_cfg, "fetch", "--depth", "1", "--no-tags", "origin", branch],
        ]
        p_fetch = None
        for idx_f, f_cmd in enumerate(fetch_attempts):
            if idx_f > 0:
                _sys_update_log(24, f"Wiederhole Git-Download (Fallback {idx_f})...", "Retry mit alternativem Fetch-Modus...")
            p_fetch = subprocess.run(f_cmd, cwd=ws, capture_output=True, text=True, timeout=300, env=env)
            if p_fetch.returncode == 0:
                break
        if p_fetch is None or p_fetch.returncode != 0:
            err_txt = ((p_fetch.stderr or p_fetch.stdout) if p_fetch else "")[-400:]
            raise RuntimeError(f"git fetch fehlgeschlagen: {err_txt}")
        _sys_update_log(32, "Wende Update-Dateien an...", "Aktualisiere Programmcode (.env & SAL DATA bleiben unberührt)")
        p_co = subprocess.run(["git", *git_cfg, "checkout", "-B", branch, f"origin/{branch}"], cwd=ws, capture_output=True, text=True, timeout=120, env=env)
        if p_co.returncode != 0:
            # Fallback: reset --hard nur auf getrackte Dateien (ignoriert .env & SAL DATA)
            p_res = subprocess.run(["git", *git_cfg, "reset", "--hard", f"origin/{branch}"], cwd=ws, capture_output=True, text=True, timeout=120, env=env)
            if p_res.returncode != 0:
                raise RuntimeError(f"git update fehlgeschlagen: {(p_res.stderr or p_res.stdout)[:300]}")

        new_ver = _read_central_version(APP_VERSION)
        _sys_update_log(42, f"Dateien aktualisiert (v{new_ver})", f"Neue Version auf Datenträger: v{new_ver}")

        if rebuild_services:
            if not Path("/var/run/docker.sock").exists():
                raise RuntimeError("Docker-Socket (/var/run/docker.sock) ist nicht in den Container gemountet.")
            base_cmd = _compose_base_cmd()
            cfile = _resolve_compose_file()
            if not base_cmd:
                raise RuntimeError(
                    "Docker CLI / Docker Compose v2 im sal-backend-Container nicht gefunden. "
                    "Bitte einmalig per SSH 'docker compose build sal-backend && docker compose up -d sal-backend' ausführen."
                )
            if not cfile:
                raise RuntimeError(f"Compose-Datei nicht gefunden (gesucht in {COMPOSE_DIR}).")
            cmd_label = " ".join(base_cmd)
            svcs = [p["service"] for p in PLATFORMS if p["service"] != "sal-backend"]
            total_s = max(1, len(svcs))
            for idx, svc in enumerate(svcs):
                pct = 45 + int((idx / total_s) * 48)
                _sys_update_log(pct, f"Baue & starte {svc} ({idx+1}/{total_s})...", f"{cmd_label} build {svc}")
                b_cmd = [*base_cmd, "-f", str(cfile), "build", svc]
                pr = subprocess.run(b_cmd, cwd=ws, capture_output=True, text=True, timeout=600)
                if pr.returncode != 0:
                    _sys_update_log(pct, f"Retry {svc} (BuildKit=0)...", "Ressourcenschonender Fallback...")
                    pr = subprocess.run(b_cmd, cwd=ws, capture_output=True, text=True, timeout=600, env={**os.environ, "DOCKER_BUILDKIT": "0"})
                if pr.returncode == 0:
                    up_pr = subprocess.run([*base_cmd, "-f", str(cfile), "up", "-d", "--no-deps", svc], cwd=ws, capture_output=True, text=True, timeout=120)
                    if up_pr.returncode == 0:
                        _sys_update_log(pct + 2, f"{svc} aktualisiert", f"✅ {svc} läuft mit neuem Build.")
                    else:
                        _sys_update_log(pct, f"Hinweis bei {svc}", f"⚠️ Start fehlgeschlagen: {(up_pr.stderr or up_pr.stdout or '')[-160:]}")
                else:
                    _sys_update_log(pct, f"Hinweis bei {svc}", f"⚠️ Build übersprungen: {(pr.stderr or '')[-160:]}")

        _SYS_UPDATE_JOB["done"] = True
        _SYS_UPDATE_JOB["ok"] = True
        _sys_update_log(100, f"✅ System-Update auf v{new_ver} abgeschlossen!", "Alle Schritte erfolgreich beendet.")
    except Exception as exc:
        _SYS_UPDATE_JOB["done"] = True
        _SYS_UPDATE_JOB["ok"] = False
        _sys_update_log(_SYS_UPDATE_JOB.get("percent", 0), "❌ Update fehlgeschlagen", str(exc))
    finally:
        _SYS_UPDATE_JOB["running"] = False
        _save_sys_update_job(_SYS_UPDATE_JOB)


def _check_remote_git_version(repo_url: str, branch: str) -> str:
    raw_url = repo_url.rstrip("/")
    if raw_url.endswith(".git"):
        raw_url = raw_url[:-4]
    for cand in (f"{raw_url}/raw/{branch}/VERSION", f"{raw_url.replace('github.com', 'raw.githubusercontent.com')}/{branch}/VERSION"):
        try:
            r = httpx.get(cand, timeout=3.5, verify=False, follow_redirects=True)
            if r.status_code == 200 and len(r.text.strip()) <= 24:
                return r.text.strip()
        except Exception:
            pass
    return ""


@app.get("/system-update", response_class=HTMLResponse)
def system_update_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    b = _base(request)
    st = load_state()
    ucfg = st.get("system_update") or {}
    repo_url = str(ucfg.get("repo_url") or DEFAULT_UPDATE_GIT_URL)
    branch = str(ucfg.get("branch") or DEFAULT_UPDATE_GIT_BRANCH)
    cur_ver = _read_central_version()
    remote_ver = _check_remote_git_version(repo_url, branch)
    ver_status = (
        f'<span class="badge badge-warn">🆕 Update verfügbar: v{html.escape(remote_ver)}</span>'
        if remote_ver and remote_ver != cur_ver
        else (f'<span class="badge badge-ok">✅ Aktuell (v{html.escape(cur_ver)})</span>' if remote_ver else '<span class="badge badge-muted">Remote-Version nicht abrufbar</span>')
    )

    job = _load_sys_update_job()
    body = f"""
    <div class="grid-kpi">
      <div class="card"><div class="kpi-val">v{html.escape(cur_ver)}</div><div class="kpi-lbl">Installierte Version</div></div>
      <div class="card"><div class="kpi-val">{('v' + html.escape(remote_ver)) if remote_ver else '—'}</div><div class="kpi-lbl">Neueste Version (Git)</div></div>
      <div class="card"><div class="kpi-val" style="font-size:15px;">{ver_status}</div><div class="kpi-lbl">Update-Status</div></div>
    </div>

    <div class="card">
      <h2 style="margin:0 0 8px;">🔄 SAL Suite System-Update direkt vom SAL-Git-Server</h2>
      <p class="muted" style="margin:0 0 16px;">Zieht die neueste SAL-Suite-Version direkt von <code>{html.escape(repo_url)}</code> und aktualisiert deine Services nacheinander (<code>.env</code> und <code>SAL DATA/</code> bleiben vollständig erhalten).</p>
      <div class="grid-2" style="margin-bottom:14px;">
        <div><label>Update-Git-Repository</label><input type="url" id="suRepoUrl" value="{html.escape(repo_url)}"></div>
        <div><label>Branch</label><input type="text" id="suBranch" value="{html.escape(branch)}"></div>
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;">
        <label style="display:flex;align-items:center;gap:8px;margin:0;cursor:pointer;">
          <input type="checkbox" id="suRebuild" checked> Container nach dem Git-Update automatisch nacheinander neu bauen &amp; starten
        </label>
        <button type="button" id="suStartBtn" class="btn btn-primary" onclick="startSysUpdate()">🚀 System jetzt updaten</button>
      </div>
    </div>

    <div id="suProgressCard" class="card" style="display:{'block' if (job['running'] or job['logs']) else 'none'};">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <strong id="suStepLabel">{html.escape(str(job['step']))}</strong>
        <strong id="suPctLabel" style="color:#2563eb;">{int(job['percent'])}%</strong>
      </div>
      <div style="height:14px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin-bottom:14px;">
        <div id="suBarFill" style="height:100%;width:{int(job['percent'])}%;background:linear-gradient(90deg,#2563eb,#06b6d4);transition:width .35s ease;"></div>
      </div>
      <pre id="suLogBox" style="background:#0f172a;color:#e2e8f0;padding:14px;border-radius:10px;max-height:320px;overflow:auto;font-size:12.5px;line-height:1.5;margin:0;">{html.escape(chr(10).join(job['logs']))}</pre>
    </div>

    <script>
      (function() {{
        var pollTimer = null;
        async function pollStatus() {{
          try {{
            var r = await fetch('{b}/system-update/status?t=' + Date.now(), {{ cache: 'no-store' }});
            var d = await r.json();
            document.getElementById('suProgressCard').style.display = 'block';
            document.getElementById('suStepLabel').textContent = d.step || '';
            document.getElementById('suPctLabel').textContent = (d.percent || 0) + '%';
            document.getElementById('suBarFill').style.width = (d.percent || 0) + '%';
            var lb = document.getElementById('suLogBox');
            lb.textContent = (d.logs || []).join('\\n');
            lb.scrollTop = lb.scrollHeight;
            var btn = document.getElementById('suStartBtn');
            if (d.running) {{
              btn.disabled = true;
              btn.textContent = '⏳ Update läuft...';
            }} else {{
              btn.disabled = false;
              btn.textContent = '🚀 System jetzt updaten';
              if (pollTimer) {{ clearInterval(pollTimer); pollTimer = null; }}
            }}
          }} catch (_) {{}}
        }}
        window.startSysUpdate = async function() {{
          if (!confirm('System-Update jetzt starten?')) return;
          var btn = document.getElementById('suStartBtn');
          btn.disabled = true;
          btn.textContent = '⏳ Starte Update...';
          document.getElementById('suProgressCard').style.display = 'block';
          var fd = new FormData();
          fd.append('repo_url', document.getElementById('suRepoUrl').value || '');
          fd.append('branch', document.getElementById('suBranch').value || 'main');
          fd.append('rebuild', document.getElementById('suRebuild').checked ? '1' : '0');
          await fetch('{b}/system-update/start', {{ method: 'POST', body: fd }});
          pollStatus();
          if (!pollTimer) pollTimer = setInterval(pollStatus, 1500);
        }};
        if ({'true' if job['running'] else 'false'}) {{
          pollTimer = setInterval(pollStatus, 1500);
        }}
      }})();
    </script>
    """
    return render_page(request, "sys-update", "System Updaten", "Aktualisiere deine SAL Suite direkt über den SAL-Git-Server mit Live-Fortschritt.", body, flash=flash, error=error)


@app.post("/system-update/start")
def system_update_start(request: Request, repo_url: str = Form(DEFAULT_UPDATE_GIT_URL), branch: str = Form(DEFAULT_UPDATE_GIT_BRANCH), rebuild: str = Form("1")):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return JSONResponse({"ok": False, "error": "Nicht angemeldet"}, status_code=401)
    if _load_sys_update_job().get("running"):
        return JSONResponse({"ok": True, "already_running": True})
    st = load_state()
    st["system_update"] = {"repo_url": repo_url.strip() or DEFAULT_UPDATE_GIT_URL, "branch": branch.strip() or "main"}
    save_state(st)
    _SYS_UPDATE_JOB.update({"running": True, "percent": 5, "step": "Initialisiere Update...", "done": False, "ok": True, "logs": []})
    _save_sys_update_job(_SYS_UPDATE_JOB)
    import threading
    threading.Thread(target=_run_system_update_worker, args=(st["system_update"]["repo_url"], st["system_update"]["branch"], rebuild == "1"), daemon=True).start()
    return JSONResponse({"ok": True})


@app.get("/system-update/status")
def system_update_status(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return JSONResponse({"ok": False}, status_code=401)
    return JSONResponse(_load_sys_update_job())


# ==============================================================================
# 11. Demo-Modus Verwaltung (direkt im SAL Backend – für Demo-Admins unsichtbar!)
# ==============================================================================
def _is_demo_admin_user(auth: Any) -> bool:
    if isinstance(auth, dict):
        u = str(auth.get("username") or "").strip().lower()
    else:
        u = str(auth or "").strip().lower()
    return u.startswith("demo")


def _fetch_demo_summary() -> dict[str, Any]:
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            r = httpx.get(f"{base}/internal/demo/summary", timeout=5.0)
            if r.status_code == 200:
                return r.json()
        except Exception:
            continue
    return {"ok": False, "config": {}, "media": {"videos": [], "tracks": []}, "state": {}}


@app.get("/demo-mode", response_class=HTMLResponse)
def demo_mode_page(request: Request, flash: str = "", error: str = ""):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)

    b = _base(request)
    data = _fetch_demo_summary()
    cfg = data.get("config") or {}
    media = data.get("media") or {"videos": [], "tracks": []}
    state = data.get("state") or {}
    enabled = bool(cfg.get("enabled"))
    interval_h = int(cfg.get("reset_interval_hours") or 2)
    rand_cnt = int(cfg.get("random_account_count") or 6)
    last_reset = str(state.get("last_reset_at") or "Noch kein Reset durchgeführt")
    next_reset = str(state.get("next_reset_at") or ("Inaktiv" if not enabled else "Wird berechnet"))

    interval_opts = "".join(
        f'<option value="{h}" {"selected" if interval_h == h else ""}>Alle {h} {"Stunde" if h == 1 else "Stunden"}</option>'
        for h in (1, 2, 4, 6, 12, 24, 48, 168)
    )
    res_rows = "".join(
        f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
        for k, v in (state.get("results") or {}).items()
    ) or '<tr><td colspan="2" class="muted">Noch keine Reset-Ergebnisse vorhanden.</td></tr>'

    video_rows = "".join(
        f'<tr><td><strong>{html.escape(str(v.get("title") or ""))}</strong><br><small style="color:#64748b;">{html.escape(str(v.get("description") or "–"))}</small></td>'
        f'<td><code>{html.escape(str(v.get("filename") or ""))}</code> ({_fmt_bytes(int(v.get("size") or 0))})</td>'
        f'<td><form method="post" action="{b}/demo-mode/media/delete" style="display:inline;" onsubmit="return confirm(\'Beispiel-Video entfernen?\');">'
        f'<input type="hidden" name="kind" value="videos"><input type="hidden" name="item_id" value="{html.escape(str(v.get("id") or ""))}">'
        f'<button type="submit" class="btn btn-sm btn-danger">🗑️ Entfernen</button></form></td></tr>'
        for v in (media.get("videos") or [])
    ) or '<tr><td colspan="3" class="muted">Noch keine Beispiel-Videos hochgeladen.</td></tr>'

    track_rows = "".join(
        f'<tr><td><strong>{html.escape(str(t.get("title") or ""))}</strong><br><small style="color:#64748b;">Genre: {html.escape(str(t.get("genre") or "Pop"))}</small></td>'
        f'<td><code>{html.escape(str(t.get("filename") or ""))}</code> ({_fmt_bytes(int(t.get("size") or 0))})</td>'
        f'<td><form method="post" action="{b}/demo-mode/media/delete" style="display:inline;" onsubmit="return confirm(\'Beispiel-Track entfernen?\');">'
        f'<input type="hidden" name="kind" value="tracks"><input type="hidden" name="item_id" value="{html.escape(str(t.get("id") or ""))}">'
        f'<button type="submit" class="btn btn-sm btn-danger">🗑️ Entfernen</button></form></td></tr>'
        for t in (media.get("tracks") or [])
    ) or '<tr><td colspan="3" class="muted">Noch keine Beispiel-Tracks hochgeladen.</td></tr>'

    body = f"""
    <div class="card" style="background:#eff6ff;border-color:#bfdbfe;color:#1e3a8a;">
      <strong>🔒 Exklusiv für den Haupt-Admin:</strong> Demo-Konten (wie <code>{html.escape(str(cfg.get('demo_admin_username') or 'demo-admin'))}</code>) sehen diesen Menüpunkt nicht und können das Demo-Modul weder öffnen noch zurücksetzen.
    </div>

    <div class="grid-2">
      <div class="card">
        <h2 style="margin:0 0 10px;">🎭 Status &amp; Schnellaktionen</h2>
        <p><span class="badge {'badge-ok' if enabled else 'badge-muted'}">{'🟢 Demo-Modus AKTIV' if enabled else '⚪ Demo-Modus INAKTIV'}</span></p>
        <p class="muted" style="line-height:1.6;">
          <strong>Letzter Reset:</strong> {html.escape(last_reset)}<br>
          <strong>Nächster Reset:</strong> {html.escape(next_reset)}
        </p>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:14px;">
          <form method="post" action="{b}/demo-mode/reset" onsubmit="return confirm('Demo-Umgebung jetzt auf allen Plattformen zurücksetzen &amp; neu befüllen?');">
            <button type="submit" class="btn btn-primary">🔄 Jetzt zurücksetzen &amp; neu befüllen</button>
          </form>
          <form method="post" action="{b}/demo-mode/cleanup" onsubmit="return confirm('Alle Demo-Konten &amp; Beispiel-Daten auf allen Plattformen löschen?');">
            <button type="submit" class="btn btn-danger">🧹 Alle Demo-Daten entfernen</button>
          </form>
        </div>
      </div>

      <div class="card">
        <h2 style="margin:0 0 10px;">⚙️ Demo-Einstellungen &amp; Zugangsdaten</h2>
        <form method="post" action="{b}/demo-mode/settings">
          <div style="margin-bottom:10px;">
            <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
              <input type="checkbox" name="enabled" value="1" {'checked' if enabled else ''}> <strong>Automatischen Demo-Modus aktivieren</strong>
            </label>
          </div>
          <div class="grid-2" style="margin-bottom:10px;">
            <div><label>Reset-Intervall</label><select name="reset_interval_hours">{interval_opts}</select></div>
            <div><label>Zufalls-Konten pro Plattform</label><input type="number" name="random_account_count" min="0" max="30" value="{rand_cnt}"></div>
          </div>
          <div class="grid-2" style="margin-bottom:10px;">
            <div><label>Demo-Admin Benutzer</label><input type="text" name="demo_admin_username" value="{html.escape(str(cfg.get('demo_admin_username') or 'demo-admin'))}"></div>
            <div><label>Demo-Admin Passwort (min. 12)</label><input type="text" name="demo_admin_password" value="{html.escape(str(cfg.get('demo_admin_password') or 'DemoAdmin2026!'))}"></div>
          </div>
          <div class="grid-2" style="margin-bottom:12px;">
            <div><label>Demo-User Benutzer</label><input type="text" name="demo_user_username" value="{html.escape(str(cfg.get('demo_user_username') or 'demo-user'))}"></div>
            <div><label>Demo-User Passwort (min. 12)</label><input type="text" name="demo_user_password" value="{html.escape(str(cfg.get('demo_user_password') or 'DemoUser2026!'))}"></div>
          </div>
          <button type="submit" class="btn btn-primary">💾 Demo-Einstellungen speichern</button>
        </form>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <h3 style="margin:0 0 10px;">🎬 Beispiel-Videos ({len(media.get('videos') or [])})</h3>
        <form method="post" action="{b}/demo-mode/media/upload-video" enctype="multipart/form-data" style="margin-bottom:14px;background:#f8fafc;padding:12px;border-radius:10px;border:1px solid #e2e8f0;">
          <div style="margin-bottom:8px;"><label>Video-Titel</label><input type="text" name="title" required placeholder="z. B. Demo-Trailer"></div>
          <div style="margin-bottom:8px;"><label>Beschreibung</label><input type="text" name="description" placeholder="Optional"></div>
          <div style="margin-bottom:10px;"><label>Video-Datei (.mp4 / .webm)</label><input type="file" name="file" accept=".mp4,.webm" required></div>
          <button type="submit" class="btn btn-primary btn-sm">⬆️ Beispiel-Video hochladen</button>
        </form>
        <table><thead><tr><th>Titel</th><th>Datei</th><th></th></tr></thead><tbody>{video_rows}</tbody></table>
      </div>

      <div class="card">
        <h3 style="margin:0 0 10px;">🎵 Beispiel-Tracks ({len(media.get('tracks') or [])})</h3>
        <form method="post" action="{b}/demo-mode/media/upload-track" enctype="multipart/form-data" style="margin-bottom:14px;background:#f8fafc;padding:12px;border-radius:10px;border:1px solid #e2e8f0;">
          <div class="grid-2" style="margin-bottom:8px;">
            <div><label>Track-Titel</label><input type="text" name="title" required placeholder="z. B. Demo Song"></div>
            <div><label>Genre</label><input type="text" name="genre" value="Pop"></div>
          </div>
          <div style="margin-bottom:10px;"><label>Audio-Datei (.mp3 / .wav / .flac / .ogg)</label><input type="file" name="file" accept=".mp3,.wav,.flac,.ogg,.m4a,.opus,.webm" required></div>
          <button type="submit" class="btn btn-primary btn-sm">⬆️ Beispiel-Track hochladen</button>
        </form>
        <table><thead><tr><th>Titel</th><th>Datei</th><th></th></tr></thead><tbody>{track_rows}</tbody></table>
      </div>
    </div>

    <div class="card">
      <h3 style="margin:0 0 10px;">📋 Letztes Reset-Protokoll (Plattformübergreifend)</h3>
      <table><tbody>{res_rows}</tbody></table>
    </div>
    """
    return render_page(request, "demo", "Demo-Modus", "Zufällige Demo-Konten, Beispiel-Medien & automatischer Reset auf allen Plattformen.", body, flash=flash, error=error)


@app.post("/demo-mode/settings")
def demo_mode_save_settings(
    request: Request,
    enabled: str = Form("0"),
    reset_interval_hours: int = Form(2),
    random_account_count: int = Form(6),
    demo_admin_username: str = Form("demo-admin"),
    demo_admin_password: str = Form("DemoAdmin2026!"),
    demo_user_username: str = Form("demo-user"),
    demo_user_password: str = Form("DemoUser2026!"),
):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)
    payload = {
        "enabled": enabled in ("1", "true", "on"),
        "reset_interval_hours": reset_interval_hours,
        "random_account_count": random_account_count,
        "demo_admin_username": demo_admin_username,
        "demo_admin_password": demo_admin_password,
        "demo_user_username": demo_user_username,
        "demo_user_password": demo_user_password,
    }
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            r = httpx.post(f"{base}/internal/demo/settings", json=payload, timeout=10.0)
            d = r.json()
            if d.get("ok"):
                return RedirectResponse(_url(request, "/demo-mode?flash=" + quote(str(d.get("message") or "Gespeichert"))), status_code=303)
            return RedirectResponse(_url(request, "/demo-mode?error=" + quote(str(d.get("error") or "Fehler"))), status_code=303)
        except Exception:
            continue
    return RedirectResponse(_url(request, "/demo-mode?error=" + quote("Suite-API nicht erreichbar.")), status_code=303)


@app.post("/demo-mode/reset")
def demo_mode_reset(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)
    actor = auth if isinstance(auth, str) else str((auth or {}).get("username") or "admin")
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            r = httpx.post(f"{base}/internal/demo/reset", json={"actor": actor}, timeout=120.0)
            d = r.json()
            if d.get("ok"):
                return RedirectResponse(_url(request, "/demo-mode?flash=" + quote("Demo-Umgebung auf allen Plattformen zurückgesetzt & neu befüllt!")), status_code=303)
            return RedirectResponse(_url(request, "/demo-mode?error=" + quote(str(d.get("error") or "Reset fehlgeschlagen"))), status_code=303)
        except Exception:
            continue
    return RedirectResponse(_url(request, "/demo-mode?error=" + quote("Suite-API nicht erreichbar.")), status_code=303)


@app.post("/demo-mode/cleanup")
def demo_mode_cleanup(request: Request):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)
    actor = auth if isinstance(auth, str) else str((auth or {}).get("username") or "admin")
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            r = httpx.post(f"{base}/internal/demo/cleanup", json={"actor": actor}, timeout=120.0)
            d = r.json()
            if d.get("ok"):
                return RedirectResponse(_url(request, "/demo-mode?flash=" + quote("Alle Demo-Daten wurden auf allen Plattformen entfernt.")), status_code=303)
            return RedirectResponse(_url(request, "/demo-mode?error=" + quote(str(d.get("error") or "Bereinigung fehlgeschlagen"))), status_code=303)
        except Exception:
            continue
    return RedirectResponse(_url(request, "/demo-mode?error=" + quote("Suite-API nicht erreichbar.")), status_code=303)


@app.post("/demo-mode/media/upload-video")
async def demo_mode_upload_video(request: Request, title: str = Form(...), description: str = Form(""), file: UploadFile = File(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)
    raw = await file.read()
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            with httpx.Client(timeout=180.0) as client:
                r = client.post(f"{base}/internal/demo/media/upload-video", data={"title": title, "description": description}, files={"file": (file.filename or "demo.mp4", raw, file.content_type or "video/mp4")})
                d = r.json()
                if d.get("ok"):
                    return RedirectResponse(_url(request, "/demo-mode?flash=" + quote(str(d.get("message") or "Hochgeladen"))), status_code=303)
                return RedirectResponse(_url(request, "/demo-mode?error=" + quote(str(d.get("error") or "Upload-Fehler"))), status_code=303)
        except Exception:
            continue
    return RedirectResponse(_url(request, "/demo-mode?error=" + quote("Suite-API nicht erreichbar.")), status_code=303)


@app.post("/demo-mode/media/upload-track")
async def demo_mode_upload_track(request: Request, title: str = Form(...), genre: str = Form("Pop"), file: UploadFile = File(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)
    raw = await file.read()
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            with httpx.Client(timeout=180.0) as client:
                r = client.post(f"{base}/internal/demo/media/upload-track", data={"title": title, "genre": genre}, files={"file": (file.filename or "demo.mp3", raw, file.content_type or "audio/mpeg")})
                d = r.json()
                if d.get("ok"):
                    return RedirectResponse(_url(request, "/demo-mode?flash=" + quote(str(d.get("message") or "Hochgeladen"))), status_code=303)
                return RedirectResponse(_url(request, "/demo-mode?error=" + quote(str(d.get("error") or "Upload-Fehler"))), status_code=303)
        except Exception:
            continue
    return RedirectResponse(_url(request, "/demo-mode?error=" + quote("Suite-API nicht erreichbar.")), status_code=303)


@app.post("/demo-mode/media/delete")
def demo_mode_delete_media(request: Request, kind: str = Form(...), item_id: str = Form(...)):
    auth = _require_admin(request)
    if isinstance(auth, RedirectResponse):
        return auth
    if _is_demo_admin_user(auth):
        return RedirectResponse(_url(request, "/"), status_code=303)
    for base in AGENCY_INTERNAL_CANDIDATES:
        try:
            r = httpx.post(f"{base}/internal/demo/media/delete", json={"kind": kind, "item_id": item_id}, timeout=15.0)
            d = r.json()
            if d.get("ok"):
                return RedirectResponse(_url(request, "/demo-mode?flash=" + quote("Beispiel-Datei entfernt.")), status_code=303)
        except Exception:
            continue
    return RedirectResponse(_url(request, "/demo-mode?error=" + quote("Löschen fehlgeschlagen.")), status_code=303)


@app.get("/health")
def health():
    return {"status": "ok", "service": "sal-backend", "version": _read_central_version()}


@app.get("/internal/backend/policy")
def internal_policy():
    st = load_state()
    return JSONResponse({
        "disabled_services": st.get("disabled_services", []),
        "sso_policy": st.get("sso_policy", {}),
        "maintenance": st.get("maintenance", {}),
        "announcement": st.get("announcement", {}),
        "federation": {
            "enabled": bool((st.get("federation") or {}).get("enabled")),
            "instance_domain": (st.get("federation") or {}).get("instance_domain", ""),
            "channel_mode": (st.get("federation") or {}).get("channel_mode", "live_proxy"),
            "peers": (st.get("federation") or {}).get("peers", []),
        },
    })


@app.get("/internal/backend/branding")
def internal_branding_all():
    return JSONResponse(load_state().get("branding", {}))


@app.get("/internal/backend/branding/{platform_key}")
def internal_branding_one(platform_key: str):
    return JSONResponse(load_state().get("branding", {}).get(platform_key, {}))


from backup_sync_storage import register_backup_sync_storage_routes

register_backup_sync_storage_routes(
    app,
    compose_dir=COMPOSE_DIR,
    data_dir=DATA_DIR,
    public_base_url=PUBLIC_BASE_URL,
    require_admin=_require_admin,
    render_page=render_page,
    url_fn=_url,
    base_fn=_base,
    load_state=load_state,
    save_state=save_state,
    append_action_log=append_action_log,
    read_version=_read_central_version,
    compose_base_cmd=_compose_base_cmd,
    resolve_compose_file=_resolve_compose_file,
)

from news_center import install_news_center

install_news_center(
    app,
    require_admin=_require_admin,
    render_page=render_page,
    base_fn=_base,
    agency_internal_url=AGENCY_INTERNAL_URL,
    can_send_global=False,
)
