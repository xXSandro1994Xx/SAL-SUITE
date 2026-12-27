"""SAL Pictures – Google-Fotos-ähnliche Foto- & Video-Cloud für das SAL-Ökosystem.

- Python + FastAPI + PostgreSQL + Docker
- Speichert alle Fotos & Videos physisch in /app/pictures_files/<username>/<YYYY>/<MM>/<DD>/<filename>
  (direkt als .SAL Pictures in SAL Cloud sichtbar, nach Jahr / Monat / Tag sortiert)
- Automatische EXIF-Aufnahmedatum-Erkennung & Thumbnail-Generierung
- Chronologischer Zeitstrahl (Timeline-Scrubber rechts), Alben, Favoriten, Lightbox & SAL SSO
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import jwt
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from starlette.middleware.sessions import SessionMiddleware

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./sal_pictures_local.sqlite3").strip()
PICTURES_DIR = Path(os.getenv("SAL_PICTURES_DIR", "/app/pictures_files"))
THUMBS_DIR = Path(os.getenv("SAL_PICTURES_THUMBS_DIR", "/app/pictures_thumbs"))
EXTERNAL_DIR = Path(os.getenv("SAL_PICTURES_EXTERNAL_DIR", "") or str(PICTURES_DIR))
NODE_API_KEY = os.getenv("SAL_PICTURES_NODE_API_KEY", "").strip()
NODE_UPLOAD_SUBDIR = os.getenv("SAL_PICTURES_UPLOAD_SUBDIR", "").strip().strip("/\\")
PICTURES_DIR.mkdir(parents=True, exist_ok=True)
THUMBS_DIR.mkdir(parents=True, exist_ok=True)
EXTERNAL_DIR.mkdir(parents=True, exist_ok=True)
IMMICH_THUMB_CACHE_DIR = THUMBS_DIR / "immich_cache"
IMMICH_THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)

_IMMICH_META_CACHE: Dict[tuple, tuple[float, List[Dict[str, Any]]]] = {}
_IMMICH_META_TTL = 60.0
_IMMICH_SYNC_CLIENT: Optional[httpx.Client] = None
_IMMICH_ASYNC_CLIENT: Optional[httpx.AsyncClient] = None
_IMMICH_THUMB_SEM: Optional[asyncio.Semaphore] = None
_LOCAL_MEDIA_CACHE: Dict[int, tuple[float, Dict[str, Any]]] = {}


def _get_immich_sem() -> asyncio.Semaphore:
    global _IMMICH_THUMB_SEM
    if _IMMICH_THUMB_SEM is None:
        _IMMICH_THUMB_SEM = asyncio.Semaphore(8)
    return _IMMICH_THUMB_SEM


def _get_immich_sync_client() -> httpx.Client:
    global _IMMICH_SYNC_CLIENT
    if _IMMICH_SYNC_CLIENT is None or _IMMICH_SYNC_CLIENT.is_closed:
        _IMMICH_SYNC_CLIENT = httpx.Client(
            timeout=10.0,
            verify=True,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _IMMICH_SYNC_CLIENT


def _get_immich_async_client() -> httpx.AsyncClient:
    global _IMMICH_ASYNC_CLIENT
    if _IMMICH_ASYNC_CLIENT is None or _IMMICH_ASYNC_CLIENT.is_closed:
        _IMMICH_ASYNC_CLIENT = httpx.AsyncClient(
            timeout=30.0,
            verify=True,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
        )
    return _IMMICH_ASYNC_CLIENT

SESSION_SECRET = os.getenv("SAL_PICTURES_SESSION_SECRET") or os.getenv("SAL_SESSION_SECRET") or "dev-sal-pictures-session"
SSO_SECRET = os.getenv("SAL_PICTURES_SSO_SECRET") or os.getenv("SAL_SESSION_SECRET") or SESSION_SECRET
SAL_PUBLIC_URL = os.getenv("SAL_PUBLIC_URL", "https://sal-sys.de").strip().rstrip("/")
CHAT_PUBLIC_URL = os.getenv("CHAT_PUBLIC_URL", "https://chat.sal-sys.de").strip().rstrip("/")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".ogv"}

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=connect_args)
else:
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        pool_recycle=300,
        pool_timeout=30,
        connect_args=connect_args,
    )
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, index=True)
    role = Column(String, default="user")
    display_name = Column(String(80), nullable=True)
    profile_image = Column(String, nullable=True)
    short_bio = Column(String(280), nullable=True)


class PicturesMedia(Base):
    __tablename__ = "pictures_media"
    id = Column(Integer, primary_key=True, autoincrement=True)
    owner = Column(String(80), nullable=False, index=True)
    filename = Column(String(240), nullable=False)
    rel_path = Column(String(500), nullable=False)  # <owner>/<YYYY>/<MM>/<DD>/<stored_name>
    media_type = Column(String(16), nullable=False, default="image")  # image | video
    mime_type = Column(String(80), nullable=False, default="image/jpeg")
    file_size = Column(Integer, nullable=False, default=0)
    width = Column(Integer, nullable=False, default=0)
    height = Column(Integer, nullable=False, default=0)
    taken_at = Column(DateTime, nullable=False, index=True)
    year = Column(Integer, nullable=False, index=True)
    month = Column(Integer, nullable=False, index=True)
    day = Column(Integer, nullable=False, index=True)
    caption = Column(Text, nullable=False, default="")
    is_favorite = Column(Boolean, nullable=False, default=False)
    thumb_name = Column(String(120), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class PicturesAlbum(Base):
    __tablename__ = "pictures_albums"
    id = Column(Integer, primary_key=True, autoincrement=True)
    owner = Column(String(80), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class PicturesAlbumItem(Base):
    __tablename__ = "pictures_album_items"
    album_id = Column(Integer, ForeignKey("pictures_albums.id", ondelete="CASCADE"), primary_key=True)
    media_id = Column(Integer, ForeignKey("pictures_media.id", ondelete="CASCADE"), primary_key=True)


class PicturesSetting(Base):
    __tablename__ = "pictures_settings"
    key = Column(String(120), primary_key=True)
    value = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime, default=datetime.now, nullable=False)


Base.metadata.create_all(bind=engine)

app = FastAPI(title="SAL Pictures")
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="sal_pictures_session",
    same_site="lax",
    https_only=False,
)

STATIC_DIR = Path(__file__).with_name("static")
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _base_prefix(request: Request) -> str:
    if request.headers.get("x-sal-direct-alias") == "pictures":
        return ""
    return (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")


def _fetch_linked_profiles(user_id: int) -> List[Dict[str, Any]]:
    """Lädt und gruppiert verknüpfte SAL-Music-Artists, SAL-Videos-Channels und SAL-Social-Fanpages zu je EINEM Profil."""
    secret = os.getenv("SAL_SESSION_SECRET") or SSO_SECRET
    video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret).strip()
    music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
    music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret).strip()
    social_base = (os.getenv("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
    raw: Dict[str, List[Dict[str, Any]]] = {"channels": [], "artists": [], "fanpages": []}
    targets = [
        ("channels", f"http://sal-videos:8000/internal/sso/user-channels/{int(user_id)}", video_key, "channels"),
        ("artists", f"{music_base}/api/agency/v1/sso/user-artists/{int(user_id)}", music_key, "artists"),
        ("fanpages", f"{social_base}/internal/sso/user-fanpages/{int(user_id)}", secret, "pages"),
    ]
    with httpx.Client(timeout=3.5, trust_env=False) as client:
        for key, url, tok, field in targets:
            try:
                r = client.get(url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, dict) and isinstance(data.get(field), list):
                        raw[key] = [x for x in data[field] if isinstance(x, dict) and x.get("id") is not None]
            except Exception:
                continue

    channels = [c for c in raw["channels"] if not c.get("is_profile_channel")]
    artists, fanpages = raw["artists"], raw["fanpages"]

    def _norm_names(*vals: Any) -> set[str]:
        out: set[str] = set()
        for v in vals:
            s = str(v or "").strip().lstrip("@").casefold()
            if s:
                out.add(s)
                compact = re.sub(r"[^a-z0-9äöüß]+", "", s)
                if len(compact) >= 3:
                    out.add(compact)
        return out

    fp_art_to_ch: Dict[int, int] = {}
    fp_ch_to_art: Dict[int, int] = {}
    for fp in fanpages:
        fa, fc = fp.get("music_artist_id"), fp.get("video_channel_id")
        if fa and fc:
            fp_art_to_ch.setdefault(int(fa), int(fc))
            fp_ch_to_art.setdefault(int(fc), int(fa))

    used_ch: set[int] = set()
    groups: List[Dict[str, Any]] = []

    for art in artists:
        aid = art.get("id")
        avc = art.get("video_channel_id") or (fp_art_to_ch.get(int(aid)) if aid is not None else None)
        ch = next(
            (
                c for c in channels
                if c["id"] not in used_ch and (
                    (avc and c["id"] == avc and (not c.get("music_artist_id") or c.get("music_artist_id") == aid))
                    or (c.get("music_artist_id") and c.get("music_artist_id") == aid and (not avc or avc == c["id"]))
                    or (fp_ch_to_art.get(int(c["id"])) == aid)
                )
            ),
            None,
        )
        if not ch:
            art_names = _norm_names(art.get("name"), art.get("handle"))
            if art_names:
                ch = next(
                    (
                        c for c in channels
                        if c["id"] not in used_ch
                        and not c.get("music_artist_id")
                        and not art.get("video_channel_id")
                        and bool(art_names & _norm_names(c.get("title"), c.get("name")))
                    ),
                    None,
                )
        if ch:
            used_ch.add(ch["id"])
        groups.append({"artist": art, "channel": ch, "fanpages": []})

    for ch in channels:
        if ch["id"] not in used_ch:
            groups.append({"artist": None, "channel": ch, "fanpages": []})

    for fp in fanpages:
        fp_aid = fp.get("music_artist_id")
        fp_cid = fp.get("video_channel_id")
        fp_names = _norm_names(fp.get("name"), fp.get("title"), fp.get("handle"), fp.get("slug"))
        match = None
        for g in groups:
            g_aid = g["artist"]["id"] if g["artist"] else None
            g_cid = (g["channel"]["id"] if g["channel"] else None) or (g["artist"].get("video_channel_id") if g["artist"] else None)
            if (fp_aid and g_aid == fp_aid) or (fp_cid and g_cid == fp_cid):
                match = g
                break
        if not match and fp_names:
            for g in groups:
                g_names = _norm_names(
                    (g["artist"] or {}).get("name"),
                    (g["artist"] or {}).get("handle"),
                    (g["channel"] or {}).get("title"),
                    (g["channel"] or {}).get("name"),
                )
                if fp_names & g_names:
                    match = g
                    break
        if match:
            match["fanpages"].append(fp)
        else:
            groups.append({"artist": None, "channel": None, "fanpages": [fp]})

    profiles: List[Dict[str, Any]] = []
    for g in groups:
        art, ch, fps = g["artist"], g["channel"], g["fanpages"]
        fp0 = fps[0] if fps else None
        if art:
            ptype, pid = "artist", str(art["id"])
            label = str(art.get("name") or f"Artist {pid}").strip()
            handle = str(art.get("handle") or "").strip()
            bio = str(art.get("bio") or "").strip()[:280]
            icon = "🎵"
        elif ch:
            ptype, pid = "channel", str(ch["id"])
            label = str(ch.get("title") or ch.get("name") or f"Channel {pid}").strip()
            handle = str(ch.get("name") or "").strip()
            bio = str(ch.get("description") or "").strip()[:280]
            icon = "📺"
        else:
            ptype, pid = "fanpage", str(fp0["id"])
            label = str(fp0.get("name") or fp0.get("title") or f"Fanpage {pid}").strip()
            handle = str(fp0.get("slug") or fp0.get("handle") or "").strip()
            bio = str(fp0.get("description") or fp0.get("bio") or "").strip()[:280]
            icon = "📣"

        roles = []
        if art:
            roles.append({"kind": "artist", "label": "Artist", "url": "/SALMUSIC/"})
        if fp0:
            roles.append({"kind": "fanpage", "label": "Fanpage", "url": "/SALSocial/"})
        if ch:
            roles.append({"kind": "channel", "label": "Channel", "url": "/SALVideos/"})

        profiles.append({
            "type": ptype,
            "icon": icon,
            "id": pid,
            "owner_key": f"{ptype}:{pid}",
            "dir_key": f"{ptype}_{pid}",
            "label": label,
            "handle": handle,
            "bio": bio,
            "roles": roles,
        })
    return profiles


def _current_user(request: Request, db: Session) -> Optional[Dict[str, Any]]:
    sess = request.session.get("pictures_user")
    if not isinstance(sess, dict) or not sess.get("id"):
        return None
    row = db.query(User).filter(User.id == int(sess["id"])).first()
    if row:
        base_u = {
            "id": int(row.id),
            "username": str(row.username),
            "role": str(row.role or sess.get("role") or "user"),
            "display_name": str(row.display_name or ""),
            "profile_image": str(row.profile_image or ""),
            "short_bio": str(row.short_bio or ""),
        }
    else:
        base_u = {
            "id": int(sess["id"]),
            "username": str(sess.get("username") or f"user_{sess['id']}"),
            "role": str(sess.get("role") or "user"),
            "display_name": "",
            "profile_image": "",
            "short_bio": "",
        }
    ap = request.session.get("active_profile")
    if isinstance(ap, dict) and ap.get("type") in ("channel", "artist", "fanpage") and ap.get("id"):
        prof = {
            "type": str(ap["type"]),
            "icon": str(ap.get("icon") or {"channel": "📺", "artist": "🎵", "fanpage": "📣"}[ap["type"]]),
            "id": str(ap["id"]),
            "owner_key": f"{ap['type']}:{ap['id']}",
            "dir_key": f"{ap['type']}_{ap['id']}",
            "label": str(ap.get("label") or f"{ap['type']} {ap['id']}"),
            "handle": str(ap.get("handle") or ""),
            "bio": str(ap.get("bio") or ""),
            "roles": ap.get("roles") if isinstance(ap.get("roles"), list) else [],
        }
    else:
        prof = {
            "type": "user",
            "icon": "👤",
            "id": str(base_u["id"]),
            "owner_key": base_u["username"],
            "dir_key": base_u["username"],
            "label": base_u["display_name"] or base_u["username"],
            "handle": base_u["username"],
            "bio": base_u["short_bio"],
        }
    base_u["active_profile"] = prof
    base_u["owner_key"] = prof["owner_key"]
    base_u["dir_key"] = prof["dir_key"]
    return base_u


def _require_user(request: Request, db: Session) -> Dict[str, Any]:
    u = _current_user(request, db)
    if not u:
        raise HTTPException(401, "Bitte über SAL SSO anmelden.")
    return u


def _safe_filename(name: str) -> str:
    base = Path(name or "foto.jpg").name.strip()
    cleaned = "".join(c if (32 <= ord(c) and c not in '/\\:*?"<>|') else "_" for c in base)[:180]
    return cleaned or "media.bin"


def _extract_image_meta(blob: bytes, fallback_dt: datetime) -> tuple[datetime, int, int, Optional[bytes]]:
    taken = fallback_dt
    w, h = 0, 0
    thumb_bytes: Optional[bytes] = None
    try:
        with Image.open(io.BytesIO(blob)) as im:
            try:
                exif = im.getexif()
                raw_dt = exif.get(36867) or exif.get(36868) or exif.get(306)
                if raw_dt:
                    taken = datetime.strptime(str(raw_dt).strip()[:19], "%Y:%m:%d %H:%M:%S")
            except Exception:
                pass
            im_fixed = ImageOps.exif_transpose(im)
            w, h = im_fixed.size
            im_thumb = im_fixed.convert("RGB")
            im_thumb.thumbnail((480, 480))
            buf = io.BytesIO()
            im_thumb.save(buf, format="JPEG", quality=82, optimize=True)
            thumb_bytes = buf.getvalue()
    except Exception:
        pass
    return taken, w, h, thumb_bytes


def _serialize_media(m: PicturesMedia, prefix: str) -> Dict[str, Any]:
    return {
        "id": int(m.id),
        "owner": m.owner,
        "filename": m.filename,
        "rel_path": m.rel_path,
        "media_type": m.media_type,
        "mime_type": m.mime_type,
        "file_size": int(m.file_size or 0),
        "width": int(m.width or 0),
        "height": int(m.height or 0),
        "taken_at": m.taken_at.isoformat() if m.taken_at else "",
        "year": int(m.year),
        "month": int(m.month),
        "day": int(m.day),
        "date_key": f"{int(m.year):04d}-{int(m.month):02d}-{int(m.day):02d}",
        "month_key": f"{int(m.year):04d}-{int(m.month):02d}",
        "caption": m.caption or "",
        "is_favorite": bool(m.is_favorite),
        "source": "local",
        "file_url": f"{prefix}/api/media/{m.id}/file",
        "thumb_url": f"{prefix}/api/media/{m.id}/thumb" if m.thumb_name else f"{prefix}/api/media/{m.id}/file",
    }


# ---------------- INTEGRATIONS (IMMICH & HOME-SERVER NODE) ----------------

_IGNORED_SCAN_DIRS = {".thumbs", "thumbs", "encoded-video", "@eaDir", ".git", "__pycache__", ".Trash-1000"}
_DATE_PATH_RE = re.compile(r"(?:^|/)((?:19|20)\d{2})/(\d{2})/(\d{2})(?:/|$)")


def _default_integrations() -> Dict[str, Any]:
    return {
        "immich_enabled": False,
        "immich_url": os.getenv("SAL_IMMICH_URL", "").strip().rstrip("/"),
        "immich_api_key": os.getenv("SAL_IMMICH_API_KEY", "").strip(),
        "homeserver_enabled": False,
        "homeserver_url": os.getenv("SAL_HOMESERVER_PICTURES_URL", "").strip().rstrip("/"),
        "homeserver_api_key": os.getenv("SAL_HOMESERVER_PICTURES_KEY", "").strip(),
        "upload_target": "local",  # local | homeserver | immich
    }


def _load_integrations(db: Session, owner_key: str) -> Dict[str, Any]:
    cfg = _default_integrations()
    row = db.get(PicturesSetting, f"integrations:{owner_key}")
    if row and row.value:
        try:
            data = json.loads(row.value)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    if cfg.get("upload_target") not in ("local", "homeserver", "immich"):
        cfg["upload_target"] = "local"
    return cfg


_AUTH_INT_CACHE: Dict[str, tuple[float, Dict[str, Any], Dict[str, Any]]] = {}


def _resolve_user_and_integrations_cached(request: Request) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Cached Auth + Integrations-Lookup (60s TTL) ohne gehaltene DB-Verbindung bei Bild-/Thumbnail-Streams."""
    raw_cookie = request.cookies.get("sal_pictures_session") or request.cookies.get("session") or ""
    ck = hashlib.sha256(raw_cookie.encode("utf-8")).hexdigest()[:24] if raw_cookie else ""
    now = time.time()
    if ck:
        hit = _AUTH_INT_CACHE.get(ck)
        if hit and (now - hit[0]) < 60.0:
            return hit[1], hit[2]
    db = SessionLocal()
    try:
        user = _require_user(request, db)
        cfg = _load_integrations(db, user["owner_key"])
    finally:
        db.close()
    if ck:
        if len(_AUTH_INT_CACHE) > 200:
            _AUTH_INT_CACHE.clear()
        _AUTH_INT_CACHE[ck] = (now, user, cfg)
    return user, cfg


def _save_integrations(db: Session, owner_key: str, cfg: Dict[str, Any]) -> None:
    key = f"integrations:{owner_key}"
    raw = json.dumps(cfg, ensure_ascii=False)
    row = db.get(PicturesSetting, key)
    if row:
        row.value = raw
        row.updated_at = datetime.now()
    else:
        db.add(PicturesSetting(key=key, value=raw, updated_at=datetime.now()))
    db.commit()
    _AUTH_INT_CACHE.clear()


def _encode_rel_token(rel_posix: str) -> str:
    return base64.urlsafe_b64encode(rel_posix.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_rel_token(token: str) -> Path:
    pad = "=" * (-len(token) % 4)
    try:
        rel = base64.urlsafe_b64decode((token + pad).encode("ascii")).decode("utf-8")
    except Exception:
        raise HTTPException(400, "Ungültiges Medien-Token.")
    root = EXTERNAL_DIR.resolve()
    target = (root / rel).resolve()
    if root != target and root not in target.parents:
        raise HTTPException(403, "Ungültiger Pfad.")
    return target


def _require_node_key(request: Request) -> None:
    expected = NODE_API_KEY
    if not expected:
        raise HTTPException(503, "Home-Server Node API ist auf dieser Instanz nicht aktiviert (SAL_PICTURES_NODE_API_KEY setzen).")
    provided = (request.headers.get("x-sal-node-key") or "").strip()
    if not provided:
        auth = (request.headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            provided = auth[7:].strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(401, "Ungültiger Home-Server API-Schlüssel.")


def _scan_external_media(q: str = "", media_type: str = "all", limit: int = 1000) -> List[Dict[str, Any]]:
    root = EXTERNAL_DIR.resolve()
    if not root.is_dir():
        return []
    q_low = (q or "").strip().lower()
    items: List[Dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _IGNORED_SCAN_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn.startswith("."):
                continue
            ext = Path(fn).suffix.lower()
            if ext in IMAGE_EXTS:
                mtype = "image"
            elif ext in VIDEO_EXTS:
                mtype = "video"
            else:
                continue
            if media_type in ("image", "video") and mtype != media_type:
                continue
            if q_low and q_low not in fn.lower():
                continue
            full = Path(dirpath) / fn
            try:
                st = full.stat()
            except OSError:
                continue
            rel = full.relative_to(root).as_posix()
            dt = datetime.fromtimestamp(st.st_mtime)
            m = _DATE_PATH_RE.search(rel)
            if m:
                try:
                    dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), dt.hour, dt.minute, dt.second)
                except ValueError:
                    pass
            tok = _encode_rel_token(rel)
            ctype = mimetypes.guess_type(fn)[0] or ("image/jpeg" if mtype == "image" else "video/mp4")
            items.append({
                "id": f"hs:{tok}",
                "token": tok,
                "filename": fn,
                "rel_path": rel,
                "media_type": mtype,
                "mime_type": ctype,
                "file_size": int(st.st_size),
                "width": 0,
                "height": 0,
                "taken_at": dt.isoformat(),
                "year": dt.year,
                "month": dt.month,
                "day": dt.day,
                "date_key": f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}",
                "month_key": f"{dt.year:04d}-{dt.month:02d}",
                "caption": "",
                "is_favorite": False,
                "source": "homeserver",
            })
            if len(items) >= max(1, min(limit, 5000)):
                break
        if len(items) >= max(1, min(limit, 5000)):
            break
    items.sort(key=lambda x: x["taken_at"], reverse=True)
    return items


def _fetch_immich_media(cfg: Dict[str, Any], prefix: str, media_type: str = "all", favorites: int = 0, q: str = "", force_refresh: bool = False) -> List[Dict[str, Any]]:
    base = str(cfg.get("immich_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("immich_api_key") or "").strip()
    if not cfg.get("immich_enabled") or not base or not api_key:
        return []
    cache_key = (base, hashlib.sha256(api_key.encode()).hexdigest()[:12], prefix, media_type, int(favorites), q.strip().lower())
    now = time.monotonic()
    if not force_refresh:
        cached = _IMMICH_META_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _IMMICH_META_TTL:
            return list(cached[1])
    headers = {"x-api-key": api_key, "Accept": "application/json"}
    assets: List[Dict[str, Any]] = []
    try:
        client = _get_immich_sync_client()
        payload: Dict[str, Any] = {"size": 250, "order": "desc"}
        if media_type == "image":
            payload["type"] = "IMAGE"
        elif media_type == "video":
            payload["type"] = "VIDEO"
        if favorites:
            payload["isFavorite"] = True
        if q.strip():
            payload["originalFileName"] = q.strip()
        r = client.post(f"{base}/api/search/metadata", headers=headers, json=payload)
        if r.status_code == 200:
            data = r.json()
            raw_items = (data.get("assets") or {}).get("items") if isinstance(data, dict) else []
            if isinstance(raw_items, list):
                assets = raw_items
        else:
            r2 = client.get(f"{base}/api/assets", headers=headers)
            if r2.status_code == 200 and isinstance(r2.json(), list):
                assets = r2.json()[:250]
    except Exception:
        cached = _IMMICH_META_CACHE.get(cache_key)
        return list(cached[1]) if cached else []

    out: List[Dict[str, Any]] = []
    q_low = q.strip().lower()
    for a in assets:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        aid = str(a["id"])
        atype = "video" if str(a.get("type") or "").upper() == "VIDEO" else "image"
        if media_type in ("image", "video") and atype != media_type:
            continue
        is_fav = bool(a.get("isFavorite"))
        if favorites and not is_fav:
            continue
        fname = str(a.get("originalFileName") or f"{aid}.jpg")
        if q_low and q_low not in fname.lower():
            continue
        raw_dt = str(a.get("fileCreatedAt") or a.get("localDateTime") or a.get("createdAt") or "")
        try:
            dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            dt = datetime.now()
        out.append({
            "id": f"immich:{aid}",
            "immich_id": aid,
            "filename": fname,
            "rel_path": f"Immich/{dt.year:04d}/{dt.month:02d}/{fname}",
            "media_type": atype,
            "mime_type": str(a.get("originalMimeType") or ("video/mp4" if atype == "video" else "image/jpeg")),
            "file_size": 0,
            "width": 0,
            "height": 0,
            "taken_at": dt.isoformat(),
            "year": dt.year,
            "month": dt.month,
            "day": dt.day,
            "date_key": f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}",
            "month_key": f"{dt.year:04d}-{dt.month:02d}",
            "caption": str((a.get("exifInfo") or {}).get("description") or ""),
            "is_favorite": is_fav,
            "source": "immich",
            "file_url": f"{prefix}/api/immich/assets/{urllib.parse.quote(aid)}/file?kind={atype}",
            "thumb_url": f"{prefix}/api/immich/assets/{urllib.parse.quote(aid)}/thumb",
        })
    _IMMICH_META_CACHE[cache_key] = (time.monotonic(), list(out))
    return out


def _fetch_homeserver_media(cfg: Dict[str, Any], prefix: str, media_type: str = "all", q: str = "") -> List[Dict[str, Any]]:
    base = str(cfg.get("homeserver_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("homeserver_api_key") or "").strip()
    if not cfg.get("homeserver_enabled") or not base or not api_key:
        return []
    try:
        with httpx.Client(timeout=10.0, verify=True) as client:
            params = {"media_type": media_type, "q": q, "limit": 500}
            r = client.get(f"{base}/api/node/media", headers={"X-SAL-Node-Key": api_key}, params=params)
            if r.status_code != 200:
                return []
            data = r.json()
            items = data.get("items") if isinstance(data, dict) else []
            if not isinstance(items, list):
                return []
    except Exception:
        return []

    out: List[Dict[str, Any]] = []
    for it in items:
        tok = str(it.get("token") or "")
        if not tok:
            continue
        it["source"] = "homeserver"
        it["file_url"] = f"{prefix}/api/homeserver/assets/{urllib.parse.quote(tok)}/file"
        it["thumb_url"] = f"{prefix}/api/homeserver/assets/{urllib.parse.quote(tok)}/thumb"
        out.append(it)
    return out


# ---------------- SPA SHELL & SSO ----------------

@app.get("/", response_class=HTMLResponse)
@app.get("/favorites", response_class=HTMLResponse)
@app.get("/albums", response_class=HTMLResponse)
def spa_shell(request: Request):
    prefix = _base_prefix(request)
    raw = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    boot = {
        "prefix": prefix,
        "public_url": SAL_PUBLIC_URL,
        "cloud_url": f"{SAL_PUBLIC_URL}/SALCloud/",
        "chat_url": CHAT_PUBLIC_URL,
    }
    rendered = (
        raw.replace("__SAL_PICTURES_BOOT__", json.dumps(boot, ensure_ascii=False).replace("</", "<\\/"))
        .replace("__PREFIX__", html.escape(prefix, quote=True))
    )
    if "PICTURES_SEO_HANDLE" in globals() and PICTURES_SEO_HANDLE:
        _seo_cfg = PICTURES_SEO_HANDLE["get_config"]()
        if _seo_cfg.get("enabled", True):
            _seo_base = _pic_seo_resolve_base(_seo_cfg, PICTURES_SEO_HANDLE["req_base"](request))
            _seo_head = _pic_seo_build_head(
                _seo_cfg,
                _seo_base,
                page_meta={"path": request.url.path or "/"},
                jsonld_items=[
                    _pic_seo_build_website(_seo_cfg, _seo_base),
                    _pic_seo_build_webapp(name=_seo_cfg.get("site_name", "SAL Pictures"), url=_seo_base or "/", description=_seo_cfg.get("default_description", ""), category="MultimediaApplication"),
                ],
            )
            rendered = _pic_seo_inject(rendered, _seo_head)
    return HTMLResponse(rendered, headers={"Cache-Control": "no-store"})


def _sso_login_origin() -> str:
    sso_env = (os.getenv("SAL_SSO_URL") or "").strip().rstrip("/")
    if sso_env.endswith("/sso"):
        sso_env = sso_env[:-4]
    if sso_env.startswith(("http://", "https://")):
        return sso_env
    parsed = urllib.parse.urlsplit(SAL_PUBLIC_URL)
    host = (parsed.hostname or "").lower()
    for pref in ("www.", "agency.", "sso."):
        if host.startswith(pref):
            host = host[len(pref):]
            break
    port = f":{parsed.port}" if parsed.port else ""
    if host and "." in host and not re.fullmatch(r"[0-9.]+", host):
        return f"{parsed.scheme or 'https'}://sso.{host}{port}"
    return SAL_PUBLIC_URL


@app.get("/sso/start")
def sso_start(request: Request):
    state = secrets.token_urlsafe(36)
    request.session["sso_state"] = state
    alias = request.headers.get("host", "").split(":")[0].lower() if request.headers.get("x-sal-direct-alias") == "pictures" else ""
    prefix = _base_prefix(request)
    params = {"state": state}
    if alias:
        params["alias"] = alias
    elif prefix.lower() == "/salphotos":
        params["mount"] = "photos"
    base = _sso_login_origin() if alias else ""
    return RedirectResponse(f"{base}/agency/pictures-login?" + urllib.parse.urlencode(params), status_code=303, headers={"Cache-Control": "no-store"})


@app.get("/sso/callback")
def sso_callback(request: Request, token: str = ""):
    expected = request.session.pop("sso_state", None)
    prefix = _base_prefix(request)
    if not token or not expected:
        return RedirectResponse((prefix or "") + "/?sso_error=state", status_code=303)
    try:
        claims = jwt.decode(
            token,
            SSO_SECRET,
            algorithms=["HS256"],
            issuer="sal-agency",
            audience="sal-pictures",
            options={"require": ["exp", "sub", "state"]},
        )
    except jwt.InvalidTokenError:
        return RedirectResponse((prefix or "") + "/?sso_error=token", status_code=303)
    if claims.get("state") != expected:
        return RedirectResponse((prefix or "") + "/?sso_error=state", status_code=303)
    request.session["pictures_user"] = {
        "id": int(claims["sub"]),
        "username": str(claims.get("name") or f"user_{claims['sub']}"),
        "role": str(claims.get("role") or "user"),
    }
    return RedirectResponse((prefix or "") + "/", status_code=303, headers={"Cache-Control": "no-store"})


@app.post("/api/logout")
def api_logout(request: Request):
    request.session.clear()
    return JSONResponse({"ok": True})


@app.get("/api/me")
def api_me(request: Request, db: Session = Depends(get_db)):
    u = _current_user(request, db)
    if not u:
        return JSONResponse({"authenticated": False, "user": None}, headers={"Cache-Control": "no-store"})
    prefix = _base_prefix(request)
    prof = u["active_profile"]
    u["avatar_url"] = (
        f"{prefix}/api/avatar/page/{prof['type']}/{urllib.parse.quote(str(prof['id']))}"
        if prof["type"] != "user"
        else f"{prefix}/api/avatar/user/{u['id']}"
    )
    return JSONResponse({"authenticated": True, "user": u, "active_profile": prof}, headers={"Cache-Control": "no-store"})


@app.get("/api/profiles")
def api_profiles(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    personal = {
        "type": "user",
        "icon": "👤",
        "id": str(user["id"]),
        "owner_key": user["username"],
        "label": user["display_name"] or user["username"],
        "handle": user["username"],
        "bio": user["short_bio"],
        "avatar_url": f"{prefix}/api/avatar/user/{user['id']}",
    }
    linked = _fetch_linked_profiles(int(user["id"]))
    for p in linked:
        p["avatar_url"] = f"{prefix}/api/avatar/page/{p['type']}/{urllib.parse.quote(str(p['id']))}"
    return JSONResponse({"active": user["active_profile"], "profiles": [personal] + linked}, headers={"Cache-Control": "no-store"})


@app.post("/api/profile/switch")
async def api_switch_profile(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    ptype = str(data.get("type") or "user").strip()
    pid = str(data.get("id") or "").strip()
    if ptype == "user":
        request.session.pop("active_profile", None)
        return JSONResponse({"ok": True, "type": "user"})
    if ptype not in ("channel", "artist", "fanpage") or not pid:
        raise HTTPException(422, "Ungültiges Profil.")
    linked = _fetch_linked_profiles(int(user["id"]))
    match = next((p for p in linked if p["type"] == ptype and str(p["id"]) == pid), None)
    if not match:
        raise HTTPException(403, "Diese Seite gehört nicht zu deinem Konto.")
    request.session["active_profile"] = match
    return JSONResponse({"ok": True, "active": match})


@app.get("/api/avatar/user/{user_id}")
def api_avatar_user(user_id: int, db: Session = Depends(get_db)):
    row = db.query(User).filter(User.id == user_id).first()
    if row and row.profile_image:
        img = str(row.profile_image).strip()
        if img.startswith(("http://", "https://")):
            return RedirectResponse(img, status_code=302)
        return RedirectResponse(f"{SAL_PUBLIC_URL}/uploads/{urllib.parse.quote(img.lstrip('/'))}", status_code=302)
    initial = html.escape((((row.display_name or row.username) if row else f"U{user_id}").strip()[:1] or "U").upper())
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#3b82f6"/><stop offset="100%" stop-color="#06b6d4"/></linearGradient></defs>'
        '<rect width="96" height="96" rx="48" fill="url(#g)"/>'
        f'<text x="48" y="61" text-anchor="middle" fill="#fff" font-family="Inter,system-ui,sans-serif" font-size="40" font-weight="800">{initial}</text></svg>'
    )
    return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


@app.get("/api/avatar/page/{ptype}/{pid}")
def api_avatar_page(ptype: str, pid: str):
    if ptype not in ("channel", "artist", "fanpage") or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid):
        raise HTTPException(404, "Ungültig.")
    colors = {"channel": ("#ef4444", "#f97316", "📺"), "artist": ("#8b5cf6", "#ec4899", "🎵"), "fanpage": ("#06b6d4", "#3b82f6", "📣")}
    c1, c2, ico = colors[ptype]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="{c1}"/><stop offset="100%" stop-color="{c2}"/></linearGradient></defs>'
        '<rect width="96" height="96" rx="48" fill="url(#g)"/>'
        f'<text x="48" y="60" text-anchor="middle" font-size="38">{ico}</text></svg>'
    )
    return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


# ---------------- MEDIA & TIMELINE API ----------------

@app.get("/api/media")
def api_list_media(
    request: Request,
    media_type: str = "all",
    favorites: int = 0,
    album_id: Optional[int] = None,
    source: str = "all",
    q: str = "",
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    cfg = _load_integrations(db, user["owner_key"])
    items: List[Dict[str, Any]] = []

    if source in ("all", "local") or album_id is not None:
        qry = db.query(PicturesMedia)
        prof = user["active_profile"]
        if prof["type"] != "user" or user.get("role") != "admin":
            qry = qry.filter(PicturesMedia.owner == user["owner_key"])
        if media_type in ("image", "video"):
            qry = qry.filter(PicturesMedia.media_type == media_type)
        if favorites:
            qry = qry.filter(PicturesMedia.is_favorite == True)  # noqa: E712
        if album_id is not None:
            mids = [r.media_id for r in db.query(PicturesAlbumItem).filter(PicturesAlbumItem.album_id == album_id).all()]
            if not mids:
                return JSONResponse({"items": [], "timeline": []})
            qry = qry.filter(PicturesMedia.id.in_(mids))
        if q.strip():
            like = f"%{q.strip()}%"
            qry = qry.filter((PicturesMedia.filename.ilike(like)) | (PicturesMedia.caption.ilike(like)))
        rows = qry.order_by(PicturesMedia.taken_at.desc(), PicturesMedia.id.desc()).limit(2000).all()
        items.extend(_serialize_media(m, prefix) for m in rows)

    if album_id is None and source in ("all", "immich") and cfg.get("immich_enabled"):
        items.extend(_fetch_immich_media(cfg, prefix, media_type=media_type, favorites=favorites, q=q))

    if album_id is None and not favorites and source in ("all", "homeserver") and cfg.get("homeserver_enabled"):
        items.extend(_fetch_homeserver_media(cfg, prefix, media_type=media_type, q=q))

    items.sort(key=lambda x: str(x.get("taken_at") or ""), reverse=True)

    # Build timeline index (year/month markers with counts) for right-hand scrubber
    month_counts: Dict[str, Dict[str, Any]] = {}
    for it in items:
        mk = it["month_key"]
        if mk not in month_counts:
            month_counts[mk] = {"month_key": mk, "year": it["year"], "month": it["month"], "count": 0, "first_date_key": it["date_key"]}
        month_counts[mk]["count"] += 1
    timeline = list(month_counts.values())
    return JSONResponse({"items": items, "timeline": timeline}, headers={"Cache-Control": "no-store"})


@app.post("/api/upload")
async def api_upload(
    request: Request,
    files: List[UploadFile] = File(...),
    last_modified_ms: Optional[List[str]] = Form(None),
    target: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    cfg = _load_integrations(db, user["owner_key"])
    eff_target = (target or cfg.get("upload_target") or "local").strip().lower()

    # Passthrough -> Home-Server (spart Speicherplatz auf dem vServer!)
    if eff_target == "homeserver":
        hs_url = str(cfg.get("homeserver_url") or "").strip().rstrip("/")
        hs_key = str(cfg.get("homeserver_api_key") or "").strip()
        if not hs_url or not hs_key:
            raise HTTPException(422, "Home-Server ist als Upload-Ziel gewählt, aber URL oder API-Schlüssel fehlt.")
        forwarded = []
        async with httpx.AsyncClient(timeout=120.0) as client:
            for idx, uf in enumerate(files):
                fname = _safe_filename(uf.filename or "foto.jpg")
                blob = await uf.read()
                if not blob:
                    continue
                lm = last_modified_ms[idx] if (last_modified_ms and idx < len(last_modified_ms)) else ""
                resp = await client.post(
                    f"{hs_url}/api/node/upload",
                    headers={"X-SAL-Node-Key": hs_key},
                    data={"owner": user["dir_key"], "last_modified_ms": lm},
                    files={"file": (fname, blob, uf.content_type or "application/octet-stream")},
                )
                if resp.status_code >= 300:
                    raise HTTPException(502, f"Home-Server Upload fehlgeschlagen ({resp.status_code}): {resp.text[:200]}")
                item = resp.json().get("item")
                if item:
                    forwarded.append(item)
        return JSONResponse({"ok": True, "target": "homeserver", "items": forwarded})

    # Passthrough -> Immich direkt (spart Speicherplatz auf dem vServer!)
    if eff_target == "immich":
        im_url = str(cfg.get("immich_url") or "").strip().rstrip("/")
        im_key = str(cfg.get("immich_api_key") or "").strip()
        if not im_url or not im_key:
            raise HTTPException(422, "Immich ist als Upload-Ziel gewählt, aber URL oder API-Schlüssel fehlt.")
        forwarded = []
        async with httpx.AsyncClient(timeout=120.0) as client:
            for idx, uf in enumerate(files):
                fname = _safe_filename(uf.filename or "foto.jpg")
                blob = await uf.read()
                if not blob:
                    continue
                dt_iso = datetime.now(timezone.utc).isoformat()
                if last_modified_ms and idx < len(last_modified_ms):
                    try:
                        ts = int(float(last_modified_ms[idx])) / 1000.0
                        if ts > 946684800:
                            dt_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
                    except Exception:
                        pass
                asset_hash = hashlib.sha1(blob).hexdigest()[:16]
                resp = await client.post(
                    f"{im_url}/api/assets",
                    headers={"x-api-key": im_key, "Accept": "application/json"},
                    data={
                        "deviceAssetId": f"sal-{fname}-{asset_hash}",
                        "deviceId": f"sal-pictures-{user['dir_key']}",
                        "fileCreatedAt": dt_iso,
                        "fileModifiedAt": dt_iso,
                    },
                    files={"assetData": (fname, blob, uf.content_type or "application/octet-stream")},
                )
                if resp.status_code >= 300:
                    raise HTTPException(502, f"Immich Upload fehlgeschlagen ({resp.status_code}): {resp.text[:200]}")
                forwarded.append(resp.json())
        _IMMICH_META_CACHE.clear()
        return JSONResponse({"ok": True, "target": "immich", "items": forwarded})

    created = []
    for idx, uf in enumerate(files):
        fname = _safe_filename(uf.filename or "foto.jpg")
        ext = Path(fname).suffix.lower()
        if ext in IMAGE_EXTS:
            mtype = "image"
        elif ext in VIDEO_EXTS:
            mtype = "video"
        else:
            raise HTTPException(422, f"Nicht unterstütztes Format: {fname} (nur Bilder & Videos).")

        blob = await uf.read()
        if not blob:
            continue

        fallback_dt = datetime.now()
        if last_modified_ms and idx < len(last_modified_ms):
            try:
                ts = int(float(last_modified_ms[idx])) / 1000.0
                if ts > 946684800:  # > 2000-01-01
                    fallback_dt = datetime.fromtimestamp(ts)
            except Exception:
                pass

        w, h = 0, 0
        thumb_name = ""
        taken_at = fallback_dt
        if mtype == "image":
            taken_at, w, h, thumb_bytes = _extract_image_meta(blob, fallback_dt)
            if thumb_bytes:
                thumb_name = secrets.token_hex(12) + ".jpg"
                (THUMBS_DIR / thumb_name).write_bytes(thumb_bytes)

        y, m_num, d_num = taken_at.year, taken_at.month, taken_at.day
        rel_dir = Path(user["dir_key"]) / f"{y:04d}" / f"{m_num:02d}" / f"{d_num:02d}"
        abs_dir = PICTURES_DIR / rel_dir
        abs_dir.mkdir(parents=True, exist_ok=True)

        # Kollisionsfrei speichern, dabei Originalnamen erhalten
        dest_name = fname
        if (abs_dir / dest_name).exists():
            dest_name = f"{Path(fname).stem}_{secrets.token_hex(3)}{ext}"
        dest = abs_dir / dest_name
        dest.write_bytes(blob)

        ctype = mimetypes.guess_type(dest_name)[0] or ("image/jpeg" if mtype == "image" else "video/mp4")
        rec = PicturesMedia(
            owner=user["owner_key"],
            filename=dest_name,
            rel_path=(rel_dir / dest_name).as_posix(),
            media_type=mtype,
            mime_type=ctype,
            file_size=len(blob),
            width=w,
            height=h,
            taken_at=taken_at,
            year=y,
            month=m_num,
            day=d_num,
            thumb_name=thumb_name,
        )
        db.add(rec)
        db.commit()
        db.refresh(rec)
        created.append(_serialize_media(rec, prefix))
    return JSONResponse({"ok": True, "target": "local", "items": created})


def _get_local_media_cached(media_id: int) -> Optional[Dict[str, Any]]:
    now = time.time()
    hit = _LOCAL_MEDIA_CACHE.get(media_id)
    if hit and (now - hit[0]) < 60.0:
        return hit[1]
    db = SessionLocal()
    try:
        rec = db.get(PicturesMedia, media_id)
        if not rec:
            return None
        info = {
            "id": int(rec.id),
            "owner": str(rec.owner),
            "rel_path": str(rec.rel_path),
            "thumb_name": str(rec.thumb_name or ""),
            "mime_type": str(rec.mime_type or "application/octet-stream"),
            "filename": str(rec.filename or "media.bin"),
        }
    finally:
        db.close()
    if len(_LOCAL_MEDIA_CACHE) > 2000:
        _LOCAL_MEDIA_CACHE.clear()
    _LOCAL_MEDIA_CACHE[media_id] = (now, info)
    return info


@app.get("/api/media/{media_id}/file")
def api_media_file(media_id: int, request: Request, download: int = 0):
    user, _ = _resolve_user_and_integrations_cached(request)
    rec = _get_local_media_cached(media_id)
    if not rec or (user.get("role") != "admin" and rec["owner"] not in (user["username"], user["owner_key"])):
        raise HTTPException(404, "Medium nicht gefunden.")
    p = PICTURES_DIR / rec["rel_path"]
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt auf dem Datenträger.")
    if download:
        return FileResponse(str(p), filename=rec["filename"])
    return FileResponse(str(p), media_type=rec["mime_type"], headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/media/{media_id}/thumb")
def api_media_thumb(media_id: int, request: Request):
    user, _ = _resolve_user_and_integrations_cached(request)
    rec = _get_local_media_cached(media_id)
    if not rec or (user.get("role") != "admin" and rec["owner"] not in (user["username"], user["owner_key"])):
        raise HTTPException(404, "Medium nicht gefunden.")
    if rec["thumb_name"]:
        tp = THUMBS_DIR / rec["thumb_name"]
        if tp.is_file():
            return FileResponse(str(tp), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800, immutable"})
    p = PICTURES_DIR / rec["rel_path"]
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt.")
    return FileResponse(str(p), media_type=rec["mime_type"], headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/media/{media_id}/favorite")
def api_media_fav(media_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    rec = db.get(PicturesMedia, media_id)
    if not rec or (user.get("role") != "admin" and rec.owner not in (user["username"], user["owner_key"])):
        raise HTTPException(404, "Medium nicht gefunden.")
    rec.is_favorite = not bool(rec.is_favorite)
    db.commit()
    return JSONResponse({"ok": True, "is_favorite": bool(rec.is_favorite)})


@app.patch("/api/media/{media_id}")
async def api_media_update(media_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    rec = db.get(PicturesMedia, media_id)
    if not rec or (user.get("role") != "admin" and rec.owner not in (user["username"], user["owner_key"])):
        raise HTTPException(404, "Medium nicht gefunden.")
    data = await request.json()
    if "caption" in data:
        rec.caption = str(data.get("caption") or "").strip()[:500]
    if "filename" in data:
        new_fn = _safe_filename(str(data.get("filename") or ""))
        if new_fn and new_fn != rec.filename:
            old_p = PICTURES_DIR / rec.rel_path
            new_rel = (Path(rec.rel_path).parent / new_fn).as_posix()
            new_p = PICTURES_DIR / new_rel
            if old_p.is_file() and not new_p.exists():
                old_p.rename(new_p)
                rec.filename = new_fn
                rec.rel_path = new_rel
    db.commit()
    return JSONResponse({"ok": True})


@app.delete("/api/media/{media_id}")
def api_media_delete(media_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    rec = db.get(PicturesMedia, media_id)
    if not rec or (user.get("role") != "admin" and rec.owner not in (user["username"], user["owner_key"])):
        raise HTTPException(404, "Medium nicht gefunden.")
    (PICTURES_DIR / rec.rel_path).unlink(missing_ok=True)
    if rec.thumb_name:
        (THUMBS_DIR / rec.thumb_name).unlink(missing_ok=True)
    db.delete(rec)
    db.commit()
    return JSONResponse({"ok": True})


# ---------------- ALBUMS ----------------

@app.get("/api/albums")
def api_albums_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    qry = db.query(PicturesAlbum)
    if user["active_profile"]["type"] != "user" or user.get("role") != "admin":
        qry = qry.filter(PicturesAlbum.owner == user["owner_key"])
    albums = qry.order_by(PicturesAlbum.created_at.desc()).all()
    out = []
    for a in albums:
        cnt = db.query(PicturesAlbumItem).filter(PicturesAlbumItem.album_id == a.id).count()
        out.append({"id": int(a.id), "name": a.name, "count": cnt})
    return JSONResponse({"albums": out})


@app.post("/api/albums")
async def api_albums_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    name = str(data.get("name") or "").strip()[:120]
    if not name:
        raise HTTPException(422, "Albumname erforderlich.")
    alb = PicturesAlbum(owner=user["owner_key"], name=name)
    db.add(alb)
    db.commit()
    db.refresh(alb)
    return JSONResponse({"ok": True, "album": {"id": int(alb.id), "name": alb.name, "count": 0}})


@app.post("/api/albums/{album_id}/add/{media_id}")
def api_album_add_item(album_id: int, media_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    alb = db.get(PicturesAlbum, album_id)
    if not alb or (user.get("role") != "admin" and alb.owner not in (user["username"], user["owner_key"])):
        raise HTTPException(404, "Album nicht gefunden.")
    if not db.query(PicturesAlbumItem).filter_by(album_id=album_id, media_id=media_id).first():
        db.add(PicturesAlbumItem(album_id=album_id, media_id=media_id))
        db.commit()
    return JSONResponse({"ok": True})


# ---------------- INTEGRATIONS SETTINGS & PROXY (vServer -> Immich / Home-Server) ----------------

@app.get("/api/integrations")
def api_get_integrations(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    cfg = _load_integrations(db, user["owner_key"])
    return JSONResponse({
        "settings": {
            "immich_enabled": bool(cfg.get("immich_enabled")),
            "immich_url": cfg.get("immich_url") or "",
            "immich_api_key_set": bool(cfg.get("immich_api_key")),
            "homeserver_enabled": bool(cfg.get("homeserver_enabled")),
            "homeserver_url": cfg.get("homeserver_url") or "",
            "homeserver_api_key_set": bool(cfg.get("homeserver_api_key")),
            "upload_target": cfg.get("upload_target") or "local",
            "node_api_active": bool(NODE_API_KEY),
            "node_watch_dir": str(EXTERNAL_DIR),
        }
    }, headers={"Cache-Control": "no-store"})


@app.put("/api/integrations")
async def api_update_integrations(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    cfg = _load_integrations(db, user["owner_key"])

    if "immich_enabled" in data:
        cfg["immich_enabled"] = bool(data.get("immich_enabled"))
    if "immich_url" in data:
        cfg["immich_url"] = str(data.get("immich_url") or "").strip().rstrip("/")
    if "immich_api_key" in data and str(data.get("immich_api_key") or "").strip():
        cfg["immich_api_key"] = str(data.get("immich_api_key")).strip()

    if "homeserver_enabled" in data:
        cfg["homeserver_enabled"] = bool(data.get("homeserver_enabled"))
    if "homeserver_url" in data:
        cfg["homeserver_url"] = str(data.get("homeserver_url") or "").strip().rstrip("/")
    if "homeserver_api_key" in data and str(data.get("homeserver_api_key") or "").strip():
        cfg["homeserver_api_key"] = str(data.get("homeserver_api_key")).strip()

    if "upload_target" in data:
        ut = str(data.get("upload_target") or "local").strip().lower()
        if ut not in ("local", "homeserver", "immich"):
            raise HTTPException(422, "Ungültiges Upload-Ziel.")
        cfg["upload_target"] = ut

    _save_integrations(db, user["owner_key"], cfg)
    return JSONResponse({"ok": True})


@app.post("/api/integrations/test-immich")
async def api_test_immich(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    cfg = _load_integrations(db, user["owner_key"])
    url = str(data.get("immich_url") or cfg.get("immich_url") or "").strip().rstrip("/")
    key = str(data.get("immich_api_key") or cfg.get("immich_api_key") or "").strip()
    if not url or not key:
        raise HTTPException(422, "Bitte Immich-URL und API-Schlüssel angeben.")
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(f"{url}/api/users/me", headers={"x-api-key": key, "Accept": "application/json"})
            if r.status_code != 200:
                raise HTTPException(502, f"Immich antwortete mit HTTP {r.status_code}.")
            info = r.json()
            name = info.get("name") or info.get("email") or "Verbunden"
            return JSONResponse({"ok": True, "message": f"Immich verbunden ({name})"})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Immich nicht erreichbar: {exc}")


@app.post("/api/integrations/test-homeserver")
async def api_test_homeserver(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    cfg = _load_integrations(db, user["owner_key"])
    url = str(data.get("homeserver_url") or cfg.get("homeserver_url") or "").strip().rstrip("/")
    key = str(data.get("homeserver_api_key") or cfg.get("homeserver_api_key") or "").strip()
    if not url or not key:
        raise HTTPException(422, "Bitte Home-Server-URL und API-Schlüssel angeben.")
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(f"{url}/api/node/ping", headers={"X-SAL-Node-Key": key, "Accept": "application/json"})
            if r.status_code != 200:
                raise HTTPException(502, f"Home-Server antwortete mit HTTP {r.status_code}.")
            info = r.json()
            return JSONResponse({
                "ok": True,
                "message": f"Home-Server verbunden ({info.get('hostname', 'Node')} · {info.get('free_gb', '?')} GB frei)",
                "info": info,
            })
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Home-Server nicht erreichbar: {exc}")


@app.get("/api/immich/assets/{asset_id}/thumb")
async def api_immich_thumb(asset_id: str, request: Request):
    user, cfg = _resolve_user_and_integrations_cached(request)
    base = str(cfg.get("immich_url") or "").strip().rstrip("/")
    key = str(cfg.get("immich_api_key") or "").strip()
    if not base or not key:
        raise HTTPException(404, "Immich nicht konfiguriert.")

    cache_id = hashlib.sha256(f"{base}|{asset_id}".encode("utf-8")).hexdigest()[:32]
    cache_bin = IMMICH_THUMB_CACHE_DIR / f"{cache_id}.bin"
    cache_ct = IMMICH_THUMB_CACHE_DIR / f"{cache_id}.ct"
    if cache_bin.is_file():
        ct = cache_ct.read_text(encoding="utf-8").strip() if cache_ct.is_file() else "image/webp"
        return Response(
            content=cache_bin.read_bytes(),
            media_type=ct or "image/webp",
            headers={"Cache-Control": "private, max-age=604800, immutable", "X-Immich-Cache": "HIT"},
        )

    client = _get_immich_async_client()
    url = f"{base}/api/assets/{urllib.parse.quote(asset_id)}/thumbnail?size=thumbnail"
    async with _get_immich_sem():
        r = None
        for attempt in range(2):
            try:
                r = await client.get(url, headers={"x-api-key": key})
                break
            except Exception as exc:
                if attempt == 1:
                    raise HTTPException(502, f"Immich Thumbnail nicht erreichbar: {exc}")
                await asyncio.sleep(0.25)
    if not r or r.status_code != 200:
        raise HTTPException(r.status_code if r else 502, "Immich Thumbnail nicht verfügbar.")
    ct = r.headers.get("content-type", "image/webp")
    try:
        cache_bin.write_bytes(r.content)
        cache_ct.write_text(ct, encoding="utf-8")
    except OSError:
        pass
    return Response(content=r.content, media_type=ct, headers={"Cache-Control": "private, max-age=604800, immutable", "X-Immich-Cache": "MISS"})


@app.get("/api/immich/assets/{asset_id}/file")
async def api_immich_file(asset_id: str, request: Request, download: int = 0, kind: str = ""):
    user, cfg = _resolve_user_and_integrations_cached(request)
    base = str(cfg.get("immich_url") or "").strip().rstrip("/")
    key = str(cfg.get("immich_api_key") or "").strip()
    if not base or not key:
        raise HTTPException(404, "Immich nicht konfiguriert.")

    # Für schnelle Lightbox-Bildvorschau (ohne Download) Immichs kompaktes Preview nutzen + lokal cachen
    if not download and kind == "image":
        pv_id = hashlib.sha256(f"{base}|pv|{asset_id}".encode("utf-8")).hexdigest()[:32]
        pv_bin = IMMICH_THUMB_CACHE_DIR / f"{pv_id}.pv"
        pv_ct = IMMICH_THUMB_CACHE_DIR / f"{pv_id}.pvct"
        if pv_bin.is_file():
            ct = pv_ct.read_text(encoding="utf-8").strip() if pv_ct.is_file() else "image/jpeg"
            return Response(content=pv_bin.read_bytes(), media_type=ct or "image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
        client = _get_immich_async_client()
        rp = await client.get(f"{base}/api/assets/{urllib.parse.quote(asset_id)}/thumbnail?size=preview", headers={"x-api-key": key})
        if rp.status_code == 200:
            ct = rp.headers.get("content-type", "image/jpeg")
            try:
                pv_bin.write_bytes(rp.content)
                pv_ct.write_text(ct, encoding="utf-8")
            except OSError:
                pass
            return Response(content=rp.content, media_type=ct, headers={"Cache-Control": "private, max-age=86400"})

    # Originale & Videos direkt streamen (inkl. Range-Header für Video-Seek, kein RAM-Stau!)
    upstream_headers = {"x-api-key": key}
    if request.headers.get("range"):
        upstream_headers["Range"] = request.headers["range"]
    target_url = f"{base}/api/assets/{urllib.parse.quote(asset_id)}/video/playback" if (not download and kind == "video") else f"{base}/api/assets/{urllib.parse.quote(asset_id)}/original"
    client = _get_immich_async_client()
    req = client.build_request("GET", target_url, headers=upstream_headers)
    r = await client.send(req, stream=True)
    if r.status_code not in (200, 206):
        await r.aclose()
        if not download and kind == "video":
            req2 = client.build_request("GET", f"{base}/api/assets/{urllib.parse.quote(asset_id)}/original", headers=upstream_headers)
            r = await client.send(req2, stream=True)
        if r.status_code not in (200, 206):
            st = r.status_code
            await r.aclose()
            raise HTTPException(st, "Immich Datei nicht verfügbar.")

    resp_headers: Dict[str, str] = {"Cache-Control": "private, max-age=300"}
    for h in ("content-length", "content-range", "accept-ranges"):
        if r.headers.get(h):
            resp_headers[h.title()] = r.headers[h]
    if download:
        resp_headers["Content-Disposition"] = f'attachment; filename="immich_{re.sub(r"[^A-Za-z0-9_.-]", "", asset_id)}"'

    async def _stream():
        try:
            async for chunk in r.aiter_bytes(chunk_size=65536):
                yield chunk
        finally:
            await r.aclose()

    return StreamingResponse(
        _stream(),
        status_code=r.status_code,
        media_type=r.headers.get("content-type", "application/octet-stream"),
        headers=resp_headers,
    )


@app.get("/api/homeserver/assets/{token}/thumb")
async def api_homeserver_thumb(token: str, request: Request):
    user, cfg = _resolve_user_and_integrations_cached(request)
    base = str(cfg.get("homeserver_url") or "").strip().rstrip("/")
    key = str(cfg.get("homeserver_api_key") or "").strip()
    if not base or not key:
        raise HTTPException(404, "Home-Server nicht konfiguriert.")
    client = _get_immich_async_client()
    try:
        r = await client.get(f"{base}/api/node/media/{urllib.parse.quote(token)}/thumb", headers={"X-SAL-Node-Key": key})
    except Exception as exc:
        raise HTTPException(502, f"Home-Server Thumbnail nicht erreichbar: {exc}")
    if r.status_code != 200:
        raise HTTPException(r.status_code, "Home-Server Thumbnail nicht verfügbar.")
    return Response(content=r.content, media_type=r.headers.get("content-type", "image/jpeg"), headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/homeserver/assets/{token}/file")
async def api_homeserver_file(token: str, request: Request, download: int = 0):
    user, cfg = _resolve_user_and_integrations_cached(request)
    base = str(cfg.get("homeserver_url") or "").strip().rstrip("/")
    key = str(cfg.get("homeserver_api_key") or "").strip()
    if not base or not key:
        raise HTTPException(404, "Home-Server nicht konfiguriert.")
    client = _get_immich_async_client()
    r = await client.get(
        f"{base}/api/node/media/{urllib.parse.quote(token)}/file",
        params={"download": download},
        headers={"X-SAL-Node-Key": key},
    )
    if r.status_code != 200:
        raise HTTPException(r.status_code, "Home-Server Datei nicht verfügbar.")
    headers = {"Cache-Control": "private, max-age=300"}
    if r.headers.get("content-disposition"):
        headers["Content-Disposition"] = r.headers["content-disposition"]
    return Response(content=r.content, media_type=r.headers.get("content-type", "application/octet-stream"), headers=headers)


@app.delete("/api/homeserver/assets/{token}")
async def api_homeserver_delete(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    cfg = _load_integrations(db, user["owner_key"])
    base = str(cfg.get("homeserver_url") or "").strip().rstrip("/")
    key = str(cfg.get("homeserver_api_key") or "").strip()
    if not base or not key:
        raise HTTPException(404, "Home-Server nicht konfiguriert.")
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.delete(f"{base}/api/node/media/{urllib.parse.quote(token)}", headers={"X-SAL-Node-Key": key})
        if r.status_code >= 300:
            raise HTTPException(r.status_code, "Löschen auf Home-Server fehlgeschlagen.")
    return JSONResponse({"ok": True})


# ---------------- HOME-SERVER NODE API (läuft auf dem Home-Server mit Immich-Ordner) ----------------

@app.get("/api/node/ping")
def api_node_ping(request: Request):
    _require_node_key(request)
    usage = shutil.disk_usage(EXTERNAL_DIR)
    return JSONResponse({
        "ok": True,
        "hostname": socket.gethostname(),
        "watch_dir": str(EXTERNAL_DIR),
        "free_gb": round(usage.free / (1024 ** 3), 1),
        "total_gb": round(usage.total / (1024 ** 3), 1),
    })


@app.get("/api/node/media")
def api_node_media(request: Request, media_type: str = "all", q: str = "", limit: int = 500):
    _require_node_key(request)
    items = _scan_external_media(q=q, media_type=media_type, limit=limit)
    return JSONResponse({"ok": True, "items": items}, headers={"Cache-Control": "no-store"})


@app.get("/api/node/media/{token}/thumb")
def api_node_media_thumb(token: str, request: Request):
    _require_node_key(request)
    p = _decode_rel_token(token)
    if not p.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    ext = p.suffix.lower()
    if ext not in IMAGE_EXTS:
        return FileResponse(str(p), media_type=mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    st = p.stat()
    cache_key = hashlib.sha256(f"{p}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")).hexdigest()[:24] + ".jpg"
    tp = THUMBS_DIR / f"node_{cache_key}"
    if not tp.is_file():
        try:
            _, _, _, thumb_bytes = _extract_image_meta(p.read_bytes(), datetime.fromtimestamp(st.st_mtime))
            if thumb_bytes:
                tp.write_bytes(thumb_bytes)
        except Exception:
            return FileResponse(str(p), media_type=mimetypes.guess_type(p.name)[0] or "image/jpeg")
    if tp.is_file():
        return FileResponse(str(tp), media_type="image/jpeg")
    return FileResponse(str(p), media_type=mimetypes.guess_type(p.name)[0] or "image/jpeg")


@app.get("/api/node/media/{token}/file")
def api_node_media_file(token: str, request: Request, download: int = 0):
    _require_node_key(request)
    p = _decode_rel_token(token)
    if not p.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    if download:
        return FileResponse(str(p), filename=p.name, media_type=ctype)
    return FileResponse(str(p), media_type=ctype)


@app.post("/api/node/upload")
async def api_node_upload(
    request: Request,
    file: UploadFile = File(...),
    owner: str = Form("sal"),
    last_modified_ms: str = Form(""),
):
    _require_node_key(request)
    fname = _safe_filename(file.filename or "foto.jpg")
    ext = Path(fname).suffix.lower()
    if ext in IMAGE_EXTS:
        mtype = "image"
    elif ext in VIDEO_EXTS:
        mtype = "video"
    else:
        raise HTTPException(422, f"Nicht unterstütztes Format: {fname}")

    blob = await file.read()
    if not blob:
        raise HTTPException(422, "Leere Datei.")

    fallback_dt = datetime.now()
    if last_modified_ms:
        try:
            ts = int(float(last_modified_ms)) / 1000.0
            if ts > 946684800:
                fallback_dt = datetime.fromtimestamp(ts)
        except Exception:
            pass

    taken_at = fallback_dt
    if mtype == "image":
        taken_at, _, _, _ = _extract_image_meta(blob, fallback_dt)

    safe_owner = re.sub(r"[^A-Za-z0-9._-]", "_", (owner or "sal").strip())[:60] or "sal"
    base_sub = Path(NODE_UPLOAD_SUBDIR) if NODE_UPLOAD_SUBDIR else Path(safe_owner)
    rel_dir = base_sub / f"{taken_at.year:04d}" / f"{taken_at.month:02d}" / f"{taken_at.day:02d}"
    abs_dir = EXTERNAL_DIR / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)

    dest_name = fname
    if (abs_dir / dest_name).exists():
        dest_name = f"{Path(fname).stem}_{secrets.token_hex(3)}{ext}"
    dest = abs_dir / dest_name
    dest.write_bytes(blob)

    rel_posix = (rel_dir / dest_name).as_posix()
    tok = _encode_rel_token(rel_posix)
    return JSONResponse({
        "ok": True,
        "item": {
            "id": f"hs:{tok}",
            "token": tok,
            "filename": dest_name,
            "rel_path": rel_posix,
            "media_type": mtype,
            "taken_at": taken_at.isoformat(),
            "source": "homeserver",
        },
    })


@app.delete("/api/node/media/{token}")
def api_node_media_delete(token: str, request: Request):
    _require_node_key(request)
    p = _decode_rel_token(token)
    if not p.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    p.unlink(missing_ok=True)
    return JSONResponse({"ok": True})


from sal_seo_suite import (
    SEO_SETTING_KEY as _PIC_SEO_KEY,
    build_jsonld_webapp as _pic_seo_build_webapp,
    build_jsonld_website as _pic_seo_build_website,
    build_seo_head_html as _pic_seo_build_head,
    inject_into_html as _pic_seo_inject,
    install_fastapi_seo_routes as _install_pictures_seo_routes,
    resolve_base_url as _pic_seo_resolve_base,
)


def _pic_seo_load() -> Dict[str, Any]:
    db = SessionLocal()
    try:
        row = db.get(PicturesSetting, _PIC_SEO_KEY)
        if row and row.value:
            return json.loads(row.value)
    except Exception:
        pass
    finally:
        db.close()
    return {}


def _pic_seo_save(cfg: Dict[str, Any]) -> None:
    db = SessionLocal()
    try:
        payload = json.dumps(cfg, ensure_ascii=False)
        row = db.get(PicturesSetting, _PIC_SEO_KEY)
        if row:
            row.value = payload
        else:
            db.add(PicturesSetting(key=_PIC_SEO_KEY, value=payload))
        db.commit()
    finally:
        db.close()


def _pic_seo_require_admin(request: Request):
    db = SessionLocal()
    try:
        u = _require_user(request, db)
        if u.get("role") != "admin":
            raise HTTPException(403, "Admin erforderlich.")
        return u
    finally:
        db.close()


PICTURES_SEO_HANDLE = _install_pictures_seo_routes(
    app,
    platform_name="SAL Pictures",
    platform_defaults={
        "site_name": "SAL Pictures",
        "default_title": "SAL Pictures – Fotos, Galerien & Videos",
        "default_description": "Chronologische Foto- und Video-Mediathek der SAL Suite.",
        "canonical_base_url": f"{SAL_PUBLIC_URL}/SALPictures" if SAL_PUBLIC_URL else "",
        "og_badge_text": "SAL Pictures",
        "og_accent_color": "#a855f7",
        "hub_title": "SAL Pictures – Link-Hub",
    },
    load_config=_pic_seo_load,
    save_config=_pic_seo_save,
    require_admin=_pic_seo_require_admin,
)


# ==============================================================================
# SAL Suite - Lizenzgesteuerter Pflicht-Footer & Sicherheits-Wartungsmodus
# ==============================================================================
def _sal_read_suite_version(fallback: str = "2.0.0") -> str:
    for _p in ("/workspace/VERSION", "/app/VERSION"):
        try:
            _fp = Path(_p)
            if _fp.is_file():
                _v = _fp.read_text(encoding="utf-8").strip().lstrip("vV")
                if _v:
                    return _v[:32]
        except Exception:
            continue
    return fallback


_SAL_FOOTER_CACHE = {"ts": 0.0, "show": True, "maint": False, "maint_msg": "", "min_ver": "", "html": (
    '<div class="sal-official-footer" style="margin-top:16px;padding:12px 16px;'
    'border-top:1px solid rgba(148,163,184,0.28);display:flex;flex-wrap:wrap;'
    'gap:12px 18px;align-items:center;justify-content:center;font-size:12.5px;color:#94a3b8">'
    f'<span>Powered by <strong>SAL Suite</strong> v{html.escape(_sal_read_suite_version())}</span>'
    '<a href="https://github.com/xXSandro1994Xx/SAL-SUITE/" target="_blank" rel="noopener noreferrer" '
    'style="color:#60a5fa;font-weight:700;text-decoration:none">💻 GitHub (SAL-SUITE)</a>'
    '<a href="https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY" target="_blank" rel="noopener noreferrer" '
    'style="display:inline-flex;align-items:center;gap:5px;padding:5px 11px;border-radius:999px;'
    'background:#0070ba;color:#fff;font-weight:700;text-decoration:none">❤️ Spenden (PayPal)</a>'
    '</div>'
)}


def _sal_refresh_license_cache() -> dict:
    import time as _t, urllib.request as _ur, json as _j
    now = _t.monotonic()
    if now - _SAL_FOOTER_CACHE["ts"] > 60:
        _SAL_FOOTER_CACHE["ts"] = now
        try:
            with _ur.urlopen("http://suite:8081/internal/license/footer", timeout=1.5) as _r:
                _d = _j.loads(_r.read(16384))
                if isinstance(_d, dict):
                    _SAL_FOOTER_CACHE["show"] = bool(_d.get("show_footer", True))
                    _SAL_FOOTER_CACHE["maint"] = bool(_d.get("security_maintenance", False))
                    _SAL_FOOTER_CACHE["maint_msg"] = str(_d.get("security_message") or "")
                    _SAL_FOOTER_CACHE["min_ver"] = str(_d.get("min_safe_version") or "")
                    if _d.get("html"):
                        _SAL_FOOTER_CACHE["html"] = str(_d["html"])
        except Exception:
            pass
    return _SAL_FOOTER_CACHE


@app.middleware("http")
async def _sal_official_footer_middleware(request, call_next):
    st = _sal_refresh_license_cache()
    if st["maint"] and not request.url.path.startswith(("/internal/", "/api/agency/", "/static/")):
        from starlette.responses import HTMLResponse as _StarHTML
        from html import escape as _esc
        msg = _esc(st["maint_msg"] or "Aus Sicherheitsgründen ist diese veraltete Instanz im Wartungsmodus. Bitte ./update.sh ausführen.")
        return _StarHTML(
            f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Sicherheits-Wartungsmodus · SAL Suite</title></head>"
            f"<body style='font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px'>"
            f"<div style='max-width:520px;background:#1e293b;border:1px solid #f59e0b;border-radius:14px;padding:26px'>"
            f"<h1 style='margin-top:0;color:#fcd34d'>🛠️ Sicherheits-Wartungsmodus</h1><p>{msg}</p>"
            f"<p style='font-size:13px;color:#94a3b8'>Bitte führe <code>./update.sh</code> auf dem Server aus.</p></div></body></html>",
            status_code=503,
        )
    response = await call_next(request)
    ctype = (response.headers.get("content-type") or "").lower()
    if response.status_code == 200 and "text/html" in ctype and not request.url.path.startswith("/internal/"):
        footer_html = st["html"] if st["show"] else ""
        if footer_html:
            from starlette.responses import Response as _StarResp
            chunks = [c async for c in response.body_iterator]
            body = b"".join(chunks).decode("utf-8", errors="replace")
            if "sal-official-footer" not in body and "</body>" in body.lower():
                idx = body.lower().rfind("</body>")
                body = body[:idx] + footer_html + body[idx:]
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return _StarResp(content=body.encode("utf-8"), status_code=response.status_code, headers=headers, media_type="text/html")
    return response