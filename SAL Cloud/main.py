"""SAL Cloud – Nextcloud-inspiriertes Cloud-Portal für das SAL-Ökosystem.

Features:
- FastAPI + PostgreSQL (teilt cloud_items, cloud_shares & /app/cloud_files direkt mit dem SAL-Backend)
- SAL SSO-Integration für cloud.sal-sys.de und sal-sys.de/SALCloud/
- Euro-Office Live-Bearbeitung (DOCX, XLSX, PPTX, ODT, ODS, ODP, CSV, TXT)
- Kalender (CalDAV) & Adressbuch (CardDAV) direkt über sal-calendar:5232
- AJAX-Vorschau (PDF, Bilder, Video, Text) & persistenter Musikplayer (Audio-Streaming mit Range-Support)
- Rechte SAL-Chat-Seitenleiste & Single-Page-Application (SPA)
"""
from __future__ import annotations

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
import smtplib
import ssl
import struct
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import jwt
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Text, create_engine, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from starlette.middleware.sessions import SessionMiddleware

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:
    Fernet = None  # type: ignore
    InvalidToken = Exception  # type: ignore

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./sal_cloud_local.sqlite3").strip()
CLOUD_DIR = Path(os.getenv("SAL_CLOUD_DIR", "/app/cloud_files"))
CLOUD_DIR.mkdir(parents=True, exist_ok=True)

SESSION_SECRET = os.getenv("SAL_CLOUD_SESSION_SECRET") or os.getenv("SAL_SESSION_SECRET") or "dev-sal-cloud-session-secret"
SSO_SECRET = os.getenv("SAL_CLOUD_SSO_SECRET") or os.getenv("SAL_SESSION_SECRET") or SESSION_SECRET
OFFICE_JWT_SECRET = os.getenv("SAL_OFFICE_JWT_SECRET") or os.getenv("JWT_SECRET") or "EoJwt#SecretKey2026!InternalUseOnly"
SAL_PUBLIC_URL = os.getenv("SAL_PUBLIC_URL", "https://sal-sys.de").strip().rstrip("/")
CHAT_PUBLIC_URL = os.getenv("CHAT_PUBLIC_URL", "https://chat.sal-sys.de").strip().rstrip("/")
CALENDAR_INTERNAL_URL = os.getenv("SAL_CALENDAR_URL", "http://sal-calendar:5232").strip().rstrip("/")
CLOUD_INTERNAL_URL = os.getenv("SAL_CLOUD_INTERNAL_URL", "http://sal-cloud:8000").strip().rstrip("/")
EUROOFFICE_INTERNAL_HOST = os.getenv("SAL_EUROOFFICE_HOST", "eurooffice").strip()

OFFICE_EDIT_EXT = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "csv", "txt"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac"}
VIDEO_EXT = {".mp4", ".m4v", ".webm", ".ogv", ".mov"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp"}
TEXT_EXT = {".txt", ".md", ".markdown", ".json", ".csv", ".log", ".xml", ".yaml", ".yml"}
MARKDOWN_EXT = {".md", ".markdown"}
AVATARS_DIR = CLOUD_DIR / "_avatars"
AVATARS_DIR.mkdir(parents=True, exist_ok=True)

MEDIA_TYPES = {
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".oga": "audio/ogg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".m4v": "video/mp4",
    ".mp4": "video/mp4",
    ".ogv": "video/ogg",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, index=True)
    role = Column(String, default="user")
    department = Column(String, default="")
    allowed_groups = Column(String, default="")
    profile_image = Column(String, nullable=True)
    cover_image = Column(String, nullable=True)
    display_name = Column(String(80), nullable=True)
    short_bio = Column(String(280), nullable=True)
    about_me = Column(Text, nullable=True)
    my_story = Column(Text, nullable=True)
    email = Column(String(320), nullable=True)


class CloudSetting(Base):
    __tablename__ = "cloud_settings"
    key = Column(String(80), primary_key=True)
    value = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime, default=datetime.now, nullable=False)


class CloudAuditLog(Base):
    __tablename__ = "cloud_audit_log"
    id = Column(Integer, primary_key=True, autoincrement=True)
    actor = Column(String(80), nullable=False)
    action = Column(String(80), nullable=False)
    target = Column(String(160), nullable=False, default="")
    detail = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class CloudItem(Base):
    __tablename__ = "cloud_items"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    is_folder = Column(Boolean, default=False)
    parent_id = Column(Integer, nullable=True, index=True)
    owner = Column(String, default="")
    perm_type = Column(String, default="private")  # 'public', 'group', 'user', 'private'
    allowed_group = Column(String, nullable=True)
    allowed_users = Column(String, nullable=True)
    file_size = Column(Integer, default=0)
    share_token = Column(String, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.now)


class CloudShare(Base):
    __tablename__ = "cloud_shares"
    token = Column(String(64), primary_key=True)
    item_id = Column(Integer, ForeignKey("cloud_items.id", ondelete="CASCADE"), nullable=False, index=True)
    creator_id = Column(Integer, nullable=False)
    view_only = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class CloudFavorite(Base):
    __tablename__ = "cloud_favorites"
    user_id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("cloud_items.id", ondelete="CASCADE"), primary_key=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class PersonalCloudItem(Base):
    __tablename__ = "agency_personal_cloud_items"
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey("agency_personal_cloud_items.id"), nullable=True, index=True)
    name = Column(String(255), nullable=False)
    is_folder = Column(Integer, nullable=False, default=0)
    storage_key = Column(String(64), nullable=True, unique=True)
    size = Column(Integer, nullable=False, default=0)


class PasswordFolder(Base):
    __tablename__ = "agency_password_folders"
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String(100), nullable=False)


class PasswordEntry(Base):
    __tablename__ = "agency_password_entries"
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    folder_id = Column(Integer, ForeignKey("agency_password_folders.id"), nullable=True, index=True)
    name = Column(String(200), nullable=False)
    username = Column(String(320), nullable=False, default="")
    password_encrypted = Column(Text, nullable=False, default="")
    totp_encrypted = Column(Text, nullable=False, default="")
    uri = Column(String(2048), nullable=False, default="")
    notes = Column(Text, nullable=False, default="")
    custom_fields = Column(JSON, nullable=False, default=list)
    favorite = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class UserTask(Base):
    __tablename__ = "user_tasks"
    id = Column(Integer, primary_key=True)
    assigned_to = Column(String, index=True)
    title = Column(Text)
    parent_id = Column(Integer, nullable=True, index=True)
    list_id = Column(Integer, nullable=True, index=True)
    sort_order = Column(Integer, nullable=False, default=0)
    linked_list_id = Column(Integer, nullable=True)
    linked_task_id = Column(Integer, nullable=True)
    due_at = Column(DateTime, nullable=True)
    is_done = Column(Boolean, default=False)
    created_by = Column(String, default="admin")
    created_at = Column(DateTime, default=datetime.now)
    completed_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)


class PersonalTaskList(Base):
    __tablename__ = "personal_task_lists"
    id = Column(Integer, primary_key=True)
    owner_username = Column(String, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    created_at = Column(DateTime, default=datetime.now)


class CloudSignRequest(Base):
    __tablename__ = "cloud_sign_requests"
    id = Column(Integer, primary_key=True, autoincrement=True)
    token = Column(String(64), unique=True, index=True, nullable=False)
    item_id = Column(Integer, ForeignKey("cloud_items.id", ondelete="CASCADE"), nullable=False, index=True)
    creator_id = Column(Integer, nullable=False, index=True)
    title = Column(String(200), nullable=False)
    message = Column(Text, nullable=False, default="")
    signer_name = Column(String(120), nullable=False, default="")
    signer_email = Column(String(320), nullable=False, default="")
    status = Column(String(24), nullable=False, default="pending")  # pending | signed
    doc_sha256 = Column(String(64), nullable=False, default="")
    signature_data = Column(Text, nullable=False, default="")  # data:image/png;base64,... or typed text
    signed_at = Column(DateTime, nullable=True)
    signed_ip = Column(String(80), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class CloudFormTemplate(Base):
    __tablename__ = "cloud_form_templates"
    id = Column(Integer, primary_key=True, autoincrement=True)
    token = Column(String(64), unique=True, index=True, nullable=False)
    creator_id = Column(Integer, nullable=False, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False, default="")
    body_text = Column(Text, nullable=False, default="")
    fields_json = Column(Text, nullable=False, default="[]")
    require_signature = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class CloudFormSubmission(Base):
    __tablename__ = "cloud_form_submissions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    template_id = Column(Integer, ForeignKey("cloud_form_templates.id", ondelete="CASCADE"), nullable=False, index=True)
    signer_name = Column(String(120), nullable=False, default="")
    signer_email = Column(String(320), nullable=False, default="")
    answers_json = Column(Text, nullable=False, default="{}")
    signature_data = Column(Text, nullable=False, default="")
    submission_sha256 = Column(String(64), nullable=False, default="")
    signed_ip = Column(String(80), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.now, nullable=False)


def init_db() -> None:
    # Nur fehlende Tabellen anlegen (bestehende Backend-Tabellen users/cloud_items/cloud_shares bleiben unberührt)
    Base.metadata.create_all(bind=engine)


init_db()

app = FastAPI(title="SAL Cloud")
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="sal_cloud_session",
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
    if request.headers.get("x-sal-direct-alias") == "cloud":
        return ""
    pfx = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    return pfx


def _valid_filename(name: str) -> bool:
    return (
        name not in {"", ".", ".."}
        and len(name.encode("utf-8")) <= 240
        and all(ord(c) >= 32 and c not in "/\\" for c in name)
    )


def _safe_disk_segment(name: str) -> str:
    raw = str(name or "file")
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).rstrip(" .")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "file"
    if len(cleaned.encode("utf-8")) > 160:
        stem = Path(cleaned).stem[:110]
        ext = Path(cleaned).suffix[:30]
        cleaned = f"{stem}_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:10]}{ext}"
    elif cleaned != raw:
        h = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned}_{h}"
    return cleaned


def _disk_path(item: CloudItem) -> Path:
    raw_name = str(item.name or "file")
    if "/" not in raw_name and "\\" not in raw_name and not any(ord(c) < 32 for c in raw_name):
        legacy = CLOUD_DIR / f"{item.id}_{raw_name}"
        try:
            if legacy.exists():
                return legacy
        except OSError:
            pass
    return CLOUD_DIR / f"{item.id}_{_safe_disk_segment(raw_name)}"


def _file_kind(name: str, is_folder: bool) -> str:
    if is_folder:
        return "folder"
    ext = Path(name).suffix.lower()
    bare = ext.lstrip(".")
    if bare == "pdf":
        return "pdf"
    if ext in MARKDOWN_EXT:
        return "markdown"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    if bare in OFFICE_EDIT_EXT:
        return "office"
    if ext in TEXT_EXT:
        return "text"
    return "file"


def _create_office_file(filepath: Path, ext: str) -> None:
    if ext == "docx":
        from docx import Document
        doc = Document()
        doc.add_paragraph("")
        doc.save(str(filepath))
    elif ext == "xlsx":
        from openpyxl import Workbook
        wb = Workbook()
        wb.save(str(filepath))
    elif ext == "pptx":
        from pptx import Presentation
        prs = Presentation()
        prs.slides.add_slide(prs.slide_layouts[6])
        prs.save(str(filepath))
    else:
        filepath.write_text("", encoding="utf-8")


def _user_groups(db: Session, user: Dict[str, Any]) -> set[str]:
    groups = set()
    for raw in (user.get("allowed_groups") or "", user.get("department") or ""):
        for g in str(raw).split(","):
            if g.strip():
                groups.add(g.strip())
    try:
        rows = db.execute(
            text(
                "SELECT pg.name FROM permission_groups pg "
                "JOIN permission_group_members pgm ON pgm.group_id = pg.id "
                "WHERE pgm.user_id = :uid"
            ),
            {"uid": int(user["id"])},
        ).fetchall()
        for r in rows:
            if r[0]:
                groups.add(str(r[0]).strip())
    except Exception:
        pass
    return groups


def _is_page_owner_key(owner: Optional[str]) -> bool:
    s = str(owner or "")
    return s.startswith("artist:") or s.startswith("channel:") or s.startswith("fanpage:")


def _active_owner_keys(user: Dict[str, Any]) -> set[str]:
    prof = user.get("active_profile") or {}
    keys = set(_profile_owner_keys(prof, str(user.get("owner_key") or user.get("username") or "")))
    return keys


def _all_account_owner_keys(user: Dict[str, Any]) -> set[str]:
    keys: set[str] = {str(user.get("username") or "")}
    try:
        for p in _fetch_linked_profiles(int(user["id"])):
            keys.update(_profile_owner_keys(p))
    except Exception:
        pass
    keys.discard("")
    return keys


def _has_access(db: Session, item: CloudItem, user: Dict[str, Any], allow_other_own_profiles: bool = False) -> bool:
    if not user:
        return False
    prof = user.get("active_profile") or {}
    active_keys = _active_owner_keys(user)
    if prof.get("type") in ("channel", "artist", "fanpage"):
        # Im Seiten-Profil nur eigene Dateien dieser Seite (+ öffentliche) anzeigen
        if item.owner in active_keys or item.perm_type == "public":
            return True
        if allow_other_own_profiles and item.owner in _all_account_owner_keys(user):
            return True
        return False
    # Im persönlichen Profil: Seiten-Dateien (artist:/channel:/fanpage:) strikt getrennt halten,
    # außer wenn explizit über Freigaben eigener Seiten (allow_other_own_profiles) darauf zugegriffen wird.
    if _is_page_owner_key(item.owner):
        if item.perm_type == "public":
            return True
        if allow_other_own_profiles and item.owner in _all_account_owner_keys(user):
            return True
        return False
    if user.get("role") == "admin" or item.perm_type == "public" or item.owner == user.get("username"):
        return True
    if item.perm_type == "group":
        return bool(item.allowed_group and item.allowed_group in _user_groups(db, user))
    if item.perm_type == "user":
        allowed = [u.strip() for u in (item.allowed_users or "").split(",") if u.strip()]
        return user.get("username") in allowed
    return False


def _can_manage(item: CloudItem, user: Dict[str, Any]) -> bool:
    if not user:
        return False
    active_keys = _active_owner_keys(user)
    if item.owner in active_keys:
        return True
    if user.get("role") == "admin" and not _is_page_owner_key(item.owner):
        return True
    return False


def _avatar_path(user_id: int) -> Path:
    return AVATARS_DIR / f"{int(user_id)}.img"


def _user_avatar_url(user_id: int, prefix: str) -> str:
    return f"{prefix}/api/avatar/{int(user_id)}"


def _read_user_dict(db: Session, uid: int, fallback: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    row = db.query(User).filter(User.id == uid).first()
    if row:
        return {
            "id": int(row.id),
            "username": str(row.username),
            "role": str(row.role or (fallback or {}).get("role") or "user"),
            "department": str(row.department or ""),
            "allowed_groups": str(row.allowed_groups or ""),
            "display_name": str(row.display_name or ""),
            "email": str(row.email or ""),
            "short_bio": str(row.short_bio or ""),
            "profile_image": str(row.profile_image or ""),
            "has_cloud_avatar": _avatar_path(int(row.id)).is_file(),
        }
    fb = fallback or {}
    return {
        "id": uid,
        "username": str(fb.get("username") or f"user_{uid}"),
        "role": str(fb.get("role") or "user"),
        "department": "",
        "allowed_groups": "",
        "display_name": "",
        "email": "",
        "short_bio": "",
        "profile_image": "",
        "has_cloud_avatar": _avatar_path(uid).is_file(),
    }


def _real_user(request: Request, db: Session) -> Optional[Dict[str, Any]]:
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer salc_"):
        raw_tok = auth[7:].strip()
        tok_hash = hashlib.sha256(raw_tok.encode("utf-8")).hexdigest()
        row = db.get(CloudSetting, f"client_token:{tok_hash}")
        if row and row.value:
            try:
                meta = json.loads(row.value)
                uid = int(meta.get("user_id") or 0)
                if uid > 0:
                    return _read_user_dict(db, uid, {"username": meta.get("username", ""), "role": meta.get("role", "user")})
            except Exception:
                pass
        return None
    sess_user = request.session.get("cloud_user")
    if not isinstance(sess_user, dict) or not sess_user.get("id"):
        return None
    return _read_user_dict(db, int(sess_user["id"]), sess_user)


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
    artists = raw["artists"]
    fanpages = raw["fanpages"]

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

    # Transitive artist <-> channel links discovered via fanpages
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
        alias_keys: List[str] = []
        if art:
            roles.append({"kind": "artist", "label": "Artist", "url": "/SALMUSIC/"})
            alias_keys.append(f"artist:{art['id']}")
        if fp0:
            roles.append({"kind": "fanpage", "label": "Fanpage", "url": "/SALSocial/"})
            for fpi in fps:
                alias_keys.append(f"fanpage:{fpi['id']}")
        if ch:
            roles.append({"kind": "channel", "label": "Channel", "url": "/SALVideos/"})
            alias_keys.append(f"channel:{ch['id']}")

        primary_okey = f"{ptype}:{pid}"
        if primary_okey not in alias_keys:
            alias_keys.insert(0, primary_okey)

        profiles.append({
            "type": ptype,
            "icon": icon,
            "id": pid,
            "owner_key": primary_okey,
            "owner_keys": list(dict.fromkeys(alias_keys)),
            "label": label,
            "handle": handle,
            "bio": bio,
            "roles": roles,
        })
    return profiles


def _profile_owner_keys(prof: Optional[Dict[str, Any]], fallback_key: str = "") -> List[str]:
    if not isinstance(prof, dict):
        return [fallback_key] if fallback_key else []
    keys = [str(k) for k in (prof.get("owner_keys") or []) if k]
    okey = str(prof.get("owner_key") or fallback_key or "")
    if okey and okey not in keys:
        keys.insert(0, okey)
    return keys


def _active_profile_context(request: Request, user: Dict[str, Any]) -> Dict[str, Any]:
    ap = request.session.get("active_profile")
    if isinstance(ap, dict) and ap.get("type") in ("channel", "artist", "fanpage") and ap.get("id"):
        primary = f"{ap['type']}:{ap['id']}"
        okeys = [str(k) for k in (ap.get("owner_keys") or []) if k]
        if primary not in okeys:
            okeys.insert(0, primary)
        return {
            "type": str(ap["type"]),
            "icon": str(ap.get("icon") or {"channel": "📺", "artist": "🎵", "fanpage": "📣"}[ap["type"]]),
            "id": str(ap["id"]),
            "owner_key": primary,
            "owner_keys": okeys,
            "label": str(ap.get("label") or f"{ap['type']} {ap['id']}"),
            "handle": str(ap.get("handle") or ""),
            "bio": str(ap.get("bio") or ""),
            "roles": ap.get("roles") if isinstance(ap.get("roles"), list) else [],
        }
    return {
        "type": "user",
        "icon": "👤",
        "id": str(user["id"]),
        "owner_key": str(user["username"]),
        "owner_keys": [str(user["username"])],
        "label": str(user.get("display_name") or user["username"]),
        "handle": str(user["username"]),
        "bio": str(user.get("short_bio") or ""),
    }


def _current_user(request: Request, db: Session) -> Optional[Dict[str, Any]]:
    real = _real_user(request, db)
    if not real:
        return None
    imp = request.session.get("impersonate_user")
    if real.get("role") == "admin" and isinstance(imp, dict) and imp.get("id"):
        target = _read_user_dict(db, int(imp["id"]), imp)
        target["impersonated_by"] = real["username"]
        base_u = target
    else:
        base_u = real
    prof = _active_profile_context(request, base_u)
    base_u["active_profile"] = prof
    base_u["owner_key"] = prof["owner_key"]
    return base_u


def _require_admin(request: Request, db: Session) -> Dict[str, Any]:
    real = _real_user(request, db)
    if not real or real.get("role") != "admin":
        raise HTTPException(403, "Nur Administratoren haben Zugriff auf diesen Bereich.")
    return real


def _log_audit(db: Session, actor: str, action: str, target: str = "", detail: str = "") -> None:
    try:
        db.add(CloudAuditLog(actor=actor[:80], action=action[:80], target=target[:160], detail=detail[:400]))
        db.commit()
    except Exception:
        db.rollback()


DEFAULT_CLOUD_SETTINGS = {
    "smtp_host": os.getenv("SAL_SMTP_HOST", ""),
    "smtp_port": os.getenv("SAL_SMTP_PORT", "587"),
    "smtp_security": os.getenv("SAL_SMTP_SECURITY", "starttls"),
    "smtp_from": os.getenv("SAL_SMTP_FROM", ""),
    "smtp_username": os.getenv("SAL_SMTP_USERNAME", ""),
    "smtp_password": "",
    "sec_public_shares": "true",
    "sec_default_perm": "private",
    "sec_max_upload_mb": "500",
    "sec_allow_impersonation": "true",
    "sec_require_sso": "true",
    "sign_stamp_enabled": "true",
    "sign_stamp_title": "SAL SIGN",
    "sign_stamp_subtitle": "SAL Unternehmensgruppe",
    "sign_stamp_color": "#2563eb",
    "site_title": "SAL Cloud",
    "site_description": "Deine zentrale Cloud für Dateien, Markdown-Notizen, Euro-Office Dokumente, Kalender, Adressbuch, Musik & Team-Chat – verknüpft mit deinem SAL-Konto.",
    "seo_title": "SAL Cloud",
    "seo_description": "Deine zentrale Cloud für Dateien, Dokumente, Kalender, Kontakte und Team-Zusammenarbeit.",
    "social_title": "SAL Cloud",
    "social_description": "Deine zentrale Cloud für Dateien, Dokumente, Kalender, Kontakte und Team-Zusammenarbeit.",
    "footer_coffee_url": "",
    "footer_coffee_label": "☕ Spendier mir einen Kaffee",
    "footer_github_url": "",
    "footer_copyright": "© SAL Unternehmensgruppe",
    "footer_roadmap_label": "Roadmap",
    "footer_changelog_label": "Changelog",
    "changelog_text": "## v1.1.0\n- Einheitlicher Profil-Wechsler (Artist, Fanpage & Channel)\n- Eigener Dateibereich pro Seite + Zugriff über Freigaben\n- Android Cloud App mit 2FA- & Kalender-Benachrichtigungen sowie nativem Kalender\n- Windows Cloud Client mit Virtuellen Dateien (CfApi), Ordner-Sync & Virtuellem Laufwerk\n- Admin-Einstellungen für SEO, Logo, Footer, Roadmap & Changelog",
}

BRANDING_DIR = CLOUD_DIR / "_branding"
BRANDING_DIR.mkdir(parents=True, exist_ok=True)
SITE_LOGO_PATH = BRANDING_DIR / "site-logo.img"
SITE_LOGO_META = BRANDING_DIR / "site-logo.mime"

DEFAULT_ROADMAP_ITEMS = [
    {"id": 1, "version": "v1.1", "title": "Windows Cloud Client (Virtuelle Dateien & Laufwerk)", "description": "Ordner-Synchronisation mit/ohne virtuelle Dateien (CfApi) und paralleles virtuelles Laufwerk.", "progress": 100},
    {"id": 2, "version": "v1.1", "title": "Android App: 2FA- & Kalender-Benachrichtigungen", "description": "Push-/Hintergrund-Benachrichtigungen, Ruhezeiten, Akku-Berechtigungen und nativ eingebetteter Kalender.", "progress": 100},
    {"id": 3, "version": "v1.2", "title": "Kollaboratives Echtzeit-Editing & Team-Ordner", "description": "Gemeinsame Team-Bereiche mit feingranularen Rollen und Aktivitätsverlauf.", "progress": 35},
]


def _load_roadmap_items(db: Session) -> List[Dict[str, Any]]:
    row = db.get(CloudSetting, "cloud_roadmap_items")
    if row and row.value:
        try:
            arr = json.loads(row.value)
            if isinstance(arr, list):
                return arr
        except Exception:
            pass
    return [dict(x) for x in DEFAULT_ROADMAP_ITEMS]


def _save_roadmap_items(db: Session, items: List[Dict[str, Any]]) -> None:
    db.merge(CloudSetting(key="cloud_roadmap_items", value=json.dumps(items, ensure_ascii=False), updated_at=datetime.now()))
    db.commit()


def _public_site_config(db: Session, prefix: str) -> Dict[str, Any]:
    cfg = _load_settings(db)
    has_logo = SITE_LOGO_PATH.is_file()
    logo_v = int(SITE_LOGO_PATH.stat().st_mtime) if has_logo else 0
    return {
        "site_title": cfg.get("site_title") or "SAL Cloud",
        "site_description": cfg.get("site_description") or "",
        "seo_title": cfg.get("seo_title") or cfg.get("site_title") or "SAL Cloud",
        "seo_description": cfg.get("seo_description") or cfg.get("site_description") or "",
        "social_title": cfg.get("social_title") or cfg.get("seo_title") or cfg.get("site_title") or "SAL Cloud",
        "social_description": cfg.get("social_description") or cfg.get("seo_description") or cfg.get("site_description") or "",
        "has_logo": has_logo,
        "logo_url": f"{prefix}/api/site-logo?v={logo_v}" if has_logo else "",
        "footer_coffee_url": cfg.get("footer_coffee_url") or "",
        "footer_coffee_label": cfg.get("footer_coffee_label") or "☕ Spendier mir einen Kaffee",
        "footer_github_url": cfg.get("footer_github_url") or "",
        "footer_copyright": cfg.get("footer_copyright") or "© SAL Unternehmensgruppe",
        "footer_roadmap_label": cfg.get("footer_roadmap_label") or "Roadmap",
        "footer_changelog_label": cfg.get("footer_changelog_label") or "Changelog",
    }


def _load_settings(db: Session) -> Dict[str, str]:
    out = dict(DEFAULT_CLOUD_SETTINGS)
    for r in db.query(CloudSetting).all():
        out[r.key] = r.value
    return out


def _require_user(request: Request, db: Session) -> Dict[str, Any]:
    u = _current_user(request, db)
    if not u:
        raise HTTPException(401, "Bitte über SAL SSO anmelden.")
    return u


def _office_access_code(filename: str) -> str:
    return hmac.new(OFFICE_JWT_SECRET.encode("utf-8"), filename.encode("utf-8"), hashlib.sha256).hexdigest()


def _serialize_item(item: CloudItem, user: Dict[str, Any], fav_ids: set[int], prefix: str) -> Dict[str, Any]:
    ext = Path(item.name).suffix.lower().lstrip(".") if not item.is_folder else ""
    kind = _file_kind(item.name, bool(item.is_folder))
    return {
        "id": int(item.id),
        "name": item.name,
        "is_folder": bool(item.is_folder),
        "parent_id": item.parent_id,
        "owner": item.owner or "",
        "perm_type": item.perm_type or "private",
        "allowed_group": item.allowed_group or "",
        "allowed_users": item.allowed_users or "",
        "file_size": int(item.file_size or 0),
        "ext": ext,
        "kind": kind,
        "office_editable": (not item.is_folder) and (ext in OFFICE_EDIT_EXT),
        "can_manage": _can_manage(item, user),
        "is_favorite": int(item.id) in fav_ids,
        "share_token": item.share_token or "",
        "created_at": item.created_at.isoformat() if item.created_at else "",
        "download_url": f"{prefix}/api/files/{item.id}/download",
        "preview_url": f"{prefix}/api/files/{item.id}/preview",
    }


# ---------------- SPA SHELL & SSO ----------------

@app.get("/", response_class=HTMLResponse)
@app.get("/files", response_class=HTMLResponse)
@app.get("/calendar", response_class=HTMLResponse)
@app.get("/contacts", response_class=HTMLResponse)
@app.get("/notes", response_class=HTMLResponse)
@app.get("/tasks", response_class=HTMLResponse)
@app.get("/sign", response_class=HTMLResponse)
@app.get("/forms", response_class=HTMLResponse)
@app.get("/passwords", response_class=HTMLResponse)
@app.get("/favorites", response_class=HTMLResponse)
@app.get("/shares", response_class=HTMLResponse)
@app.get("/profile", response_class=HTMLResponse)
@app.get("/profile/edit", response_class=HTMLResponse)
@app.get("/admin", response_class=HTMLResponse)
def spa_shell(request: Request, db: Session = Depends(get_db)):
    index_path = STATIC_DIR / "index.html"
    prefix = _base_prefix(request)
    raw = index_path.read_text(encoding="utf-8")
    site = _public_site_config(db, prefix)
    boot = {
        "prefix": prefix,
        "chat_url": CHAT_PUBLIC_URL,
        "public_url": SAL_PUBLIC_URL,
        "calendar_dav_base": f"{SAL_PUBLIC_URL}/SALCalendar",
        "site": site,
    }
    seo_meta = (
        f'<title>{html.escape(site["seo_title"])}</title>\n'
        f'<meta name="description" content="{html.escape(site["seo_description"], quote=True)}">\n'
        f'<meta property="og:type" content="website">\n'
        f'<meta property="og:site_name" content="{html.escape(site["site_title"], quote=True)}">\n'
        f'<meta property="og:title" content="{html.escape(site["social_title"], quote=True)}">\n'
        f'<meta property="og:description" content="{html.escape(site["social_description"], quote=True)}">\n'
        f'<meta name="twitter:card" content="summary_large_image">\n'
        f'<meta name="twitter:title" content="{html.escape(site["social_title"], quote=True)}">\n'
        f'<meta name="twitter:description" content="{html.escape(site["social_description"], quote=True)}">'
    )
    effective_logo = site["logo_url"] if site["has_logo"] else f"{prefix}/static/sal-cloud-logo.png"
    favicon_href = site["logo_url"] if site["has_logo"] else f"{prefix}/static/favicon.ico"
    seo_meta += f'\n<link rel="icon" href="{html.escape(favicon_href, quote=True)}">'
    seo_meta += f'\n<meta property="og:image" content="{html.escape(effective_logo, quote=True)}">'
    rendered = (
        raw.replace("<title>SAL Cloud</title>", seo_meta, 1)
        .replace("__SAL_CLOUD_BOOT__", json.dumps(boot, ensure_ascii=False).replace("</", "<\\/"))
        .replace("__PREFIX__", html.escape(prefix, quote=True))
    )
    if "CLOUD_SEO_HANDLE" in globals() and CLOUD_SEO_HANDLE:
        _seo_cfg = CLOUD_SEO_HANDLE["get_config"]()
        if _seo_cfg.get("enabled", True):
            _seo_base = _seo_resolve_base(_seo_cfg, CLOUD_SEO_HANDLE["req_base"](request))
            _seo_head = _seo_build_head(
                _seo_cfg,
                _seo_base,
                page_meta={"title": site["seo_title"], "description": site["seo_description"], "path": request.url.path or "/"},
                jsonld_items=[
                    _seo_build_website(_seo_cfg, _seo_base),
                    _seo_build_webapp(name=site["site_title"], url=_seo_base or "/", description=site["seo_description"], category="UtilitiesApplication"),
                ],
            )
            rendered = _seo_inject(rendered, _seo_head)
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
def sso_start(request: Request, silent: int = 0):
    state = secrets.token_urlsafe(36)
    request.session["sso_state"] = state
    alias = request.headers.get("host", "").split(":")[0].lower() if request.headers.get("x-sal-direct-alias") == "cloud" else ""
    params = {"state": state}
    if alias:
        params["alias"] = alias
    if silent:
        params["silent"] = "1"
    base = _sso_login_origin() if alias else ""
    target = f"{base}/agency/cloud-login?" + urllib.parse.urlencode(params)
    return RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})


@app.get("/sso/callback")
def sso_callback(request: Request, token: str = ""):
    expected_state = request.session.pop("sso_state", None)
    prefix = _base_prefix(request)
    if not token or not expected_state:
        return RedirectResponse((prefix or "") + "/?sso_error=state", status_code=303)
    try:
        claims = jwt.decode(
            token,
            SSO_SECRET,
            algorithms=["HS256"],
            issuer="sal-agency",
            audience="sal-cloud",
            options={"require": ["exp", "sub", "state"]},
        )
    except jwt.InvalidTokenError:
        return RedirectResponse((prefix or "") + "/?sso_error=token", status_code=303)
    if claims.get("state") != expected_state:
        return RedirectResponse((prefix or "") + "/?sso_error=state", status_code=303)
    request.session["cloud_user"] = {
        "id": int(claims["sub"]),
        "username": str(claims.get("name") or f"user_{claims['sub']}"),
        "role": str(claims.get("role") or "user"),
    }
    client_port = request.session.pop("client_auth_port", None)
    client_dev = request.session.pop("client_auth_device", None)
    if client_port:
        qs = urllib.parse.urlencode({"redirect_port": str(client_port), "device": str(client_dev or "Windows Client")})
        return RedirectResponse((prefix or "") + f"/api/client/auth/start?{qs}", status_code=303, headers={"Cache-Control": "no-store"})
    return RedirectResponse((prefix or "") + "/", status_code=303, headers={"Cache-Control": "no-store"})


@app.post("/api/logout")
def api_logout(request: Request):
    request.session.clear()
    return JSONResponse({"ok": True})


@app.get("/api/me")
def api_me(request: Request, db: Session = Depends(get_db)):
    real = _real_user(request, db)
    u = _current_user(request, db)
    if not u or not real:
        return JSONResponse({"authenticated": False, "user": None}, headers={"Cache-Control": "no-store"})
    prefix = _base_prefix(request)
    prof = u.get("active_profile") or {}
    if prof.get("type") in ("channel", "artist", "fanpage"):
        u["avatar_url"] = f"{prefix}/api/avatar/page/{prof['type']}/{urllib.parse.quote(str(prof['id']))}"
    else:
        u["avatar_url"] = _user_avatar_url(u["id"], prefix)
    return JSONResponse(
        {
            "authenticated": True,
            "user": u,
            "active_profile": prof,
            "is_admin": real.get("role") == "admin",
            "impersonating": bool(u.get("impersonated_by")),
            "real_admin": real["username"] if u.get("impersonated_by") else "",
            "chat_url": CHAT_PUBLIC_URL,
            "calendar_dav_url": f"{SAL_PUBLIC_URL}/SALCalendar/{urllib.parse.quote(u['username'])}/",
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/profiles")
def api_list_profiles(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    personal = {
        "type": "user",
        "icon": "👤",
        "id": str(user["id"]),
        "owner_key": user["username"],
        "label": user.get("display_name") or user["username"],
        "handle": user["username"],
        "bio": user.get("short_bio") or "",
        "avatar_url": _user_avatar_url(user["id"], prefix),
    }
    linked = _fetch_linked_profiles(int(user["id"]))
    for p in linked:
        p["avatar_url"] = f"{prefix}/api/avatar/page/{p['type']}/{urllib.parse.quote(str(p['id']))}"
    return JSONResponse(
        {"active": user.get("active_profile") or personal, "profiles": [personal] + linked},
        headers={"Cache-Control": "no-store"},
    )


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


@app.get("/api/avatar/page/{ptype}/{pid}")
def api_page_avatar(ptype: str, pid: str):
    if ptype not in ("channel", "artist", "fanpage") or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid):
        raise HTTPException(404, "Ungültig.")
    pfile = AVATARS_DIR / f"page_{ptype}_{pid}.img"
    if pfile.is_file():
        return FileResponse(str(pfile), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})
    colors = {"channel": ("#ef4444", "#f97316", "📺"), "artist": ("#8b5cf6", "#ec4899", "🎵"), "fanpage": ("#06b6d4", "#3b82f6", "📣")}
    c1, c2, ico = colors[ptype]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="{c1}"/><stop offset="100%" stop-color="{c2}"/></linearGradient></defs>'
        '<rect width="96" height="96" rx="48" fill="url(#g)"/>'
        f'<text x="48" y="60" text-anchor="middle" font-size="38">{ico}</text></svg>'
    )
    return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


# ---------------- FILES & FOLDERS API ----------------

@app.get("/api/files")
def api_list_files(
    request: Request,
    folder_id: Optional[int] = None,
    q: str = "",
    only_favorites: int = 0,
    only_audio: int = 0,
    include_hidden: int = 0,
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    fav_ids = {int(r.item_id) for r in db.query(CloudFavorite).filter(CloudFavorite.user_id == int(user["id"])).all()}

    # Namen/Owner-Keys anderer eigener Channels/Artists/Fanpages ermitteln,
    # damit deren Ordner in "Alle Dateien" standardmäßig versteckt (mit "." davor)
    # und regulär unter "Freigaben" angezeigt werden.
    active_keys = set(_active_owner_keys(user))
    active_prof = user.get("active_profile") or {}
    active_pair = (str(active_prof.get("type") or "user"), str(active_prof.get("id") or user["id"]))
    other_profile_names: set[str] = set()
    if folder_id is None and not q and not only_favorites and not only_audio:
        try:
            for p in _owned_profiles_for_account(user, prefix):
                if (str(p.get("type")), str(p.get("id"))) == active_pair:
                    continue
                for nm in (p.get("label"), p.get("handle")):
                    clean_nm = str(nm or "").strip().lstrip("@").lower()
                    if clean_nm:
                        other_profile_names.add(clean_nm)
        except Exception:
            pass

    query = db.query(CloudItem)
    search_q = (q or "").strip().lower()
    if only_favorites:
        if not fav_ids:
            return JSONResponse({"items": [], "breadcrumbs": [], "folder_id": None})
        query = query.filter(CloudItem.id.in_(fav_ids))
    elif search_q:
        query = query.filter(CloudItem.name.ilike(f"%{search_q}%"))
    elif only_audio:
        query = query.filter(CloudItem.is_folder == False)  # noqa: E712
    else:
        query = query.filter(CloudItem.parent_id == folder_id)

    rows = query.order_by(CloudItem.is_folder.desc(), CloudItem.name.asc()).all()
    primary_owner = str(user.get("owner_key") or user.get("username") or "")
    # Bevorzuge primären Owner bei verknüpften Profilen, damit identische Ordnernamen nicht doppelt erscheinen
    rows.sort(key=lambda it: (0 if it.is_folder else 1, 0 if str(it.owner or "") == primary_owner else 1, (it.name or "").lower()))
    seen_folders: set[tuple[Any, str]] = set()
    items = []
    for itm in rows:
        if not _has_access(db, itm, user):
            continue
        is_hidden_profile_folder = False
        if folder_id is None and itm.is_folder and not search_q and not only_favorites and not only_audio:
            low_name = (itm.name or "").strip().lower()
            is_other_owner = bool(itm.owner and itm.owner not in active_keys)
            is_other_profile_name = bool(low_name and low_name in other_profile_names)
            is_dot_folder = (itm.name or "").startswith(".")
            if is_other_owner or is_other_profile_name or is_dot_folder:
                if not include_hidden:
                    continue
                is_hidden_profile_folder = True
        if itm.is_folder and not is_hidden_profile_folder:
            fkey = (itm.parent_id, (itm.name or "").strip().lower())
            if fkey in seen_folders:
                continue
            seen_folders.add(fkey)
        ser = _serialize_item(itm, user, fav_ids, prefix)
        if is_hidden_profile_folder:
            ser["is_hidden_folder"] = True
            if not ser["name"].startswith("."):
                ser["name"] = "." + ser["name"]
        if only_audio and ser["kind"] != "audio":
            continue
        items.append(ser)

    # Breadcrumbs
    breadcrumbs: List[Dict[str, Any]] = []
    cur_id = folder_id
    guard = 0
    while cur_id is not None and guard < 20:
        guard += 1
        f = db.get(CloudItem, cur_id)
        if not f or not f.is_folder or not _has_access(db, f, user):
            break
        breadcrumbs.append({"id": int(f.id), "name": f.name})
        cur_id = f.parent_id
    breadcrumbs.reverse()

    return JSONResponse({"items": items, "breadcrumbs": breadcrumbs, "folder_id": folder_id}, headers={"Cache-Control": "no-store"})


@app.get("/api/storage")
def api_storage(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    rows = db.query(CloudItem).filter(CloudItem.is_folder == False).all()  # noqa: E712
    total_bytes = 0
    file_count = 0
    for itm in rows:
        if _has_access(db, itm, user):
            total_bytes += int(itm.file_size or 0)
            file_count += 1

    quota_bytes = 0
    q_row = db.get(CloudSetting, f"user_quota_bytes:{int(user['id'])}")
    if q_row and str(q_row.value or "").strip().isdigit():
        quota_bytes = int(q_row.value.strip())

    disk_total = 0
    disk_free = 0
    try:
        du = shutil.disk_usage(CLOUD_DIR)
        disk_total = int(du.total)
        disk_free = int(du.free)
    except OSError:
        pass

    return JSONResponse({
        "used_bytes": total_bytes,
        "file_count": file_count,
        "quota_bytes": quota_bytes,
        "unlimited": quota_bytes <= 0,
        "disk_total_bytes": disk_total,
        "disk_free_bytes": disk_free,
    }, headers={"Cache-Control": "no-store"})


@app.post("/api/folders")
async def api_create_folder(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    name = str(data.get("name") or "").strip()
    if not _valid_filename(name):
        raise HTTPException(422, "Ungültiger Ordnername.")
    parent_id = data.get("parent_id")
    if parent_id is not None:
        parent = db.get(CloudItem, int(parent_id))
        if not parent or not parent.is_folder or not _has_access(db, parent, user):
            raise HTTPException(404, "Zielordner nicht gefunden.")
        parent_id = int(parent.id)
    perm_type = str(data.get("perm_type") or "private")
    if perm_type not in ("private", "public", "group", "user"):
        perm_type = "private"
    item = CloudItem(
        name=name,
        is_folder=True,
        parent_id=parent_id,
        owner=user.get("owner_key") or user["username"],
        perm_type=perm_type,
        allowed_group=str(data.get("allowed_group") or "").strip() or None,
        allowed_users=str(data.get("allowed_users") or "").strip() or None,
        file_size=0,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return JSONResponse({"ok": True, "item": _serialize_item(item, user, set(), _base_prefix(request))})


@app.post("/api/files/new-office")
async def api_new_office(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    raw_name = str(data.get("name") or "").strip()
    ext = str(data.get("ext") or "docx").strip().lower().lstrip(".")
    if ext not in OFFICE_EDIT_EXT:
        raise HTTPException(422, "Nicht unterstütztes Office-Format.")
    if not raw_name:
        raw_name = "Neues Dokument"
    if not raw_name.lower().endswith("." + ext):
        raw_name = f"{raw_name}.{ext}"
    if not _valid_filename(raw_name):
        raise HTTPException(422, "Ungültiger Dateiname.")
    parent_id = data.get("parent_id")
    if parent_id is not None:
        parent = db.get(CloudItem, int(parent_id))
        if not parent or not parent.is_folder or not _has_access(db, parent, user):
            raise HTTPException(404, "Zielordner nicht gefunden.")
        parent_id = int(parent.id)
    item = CloudItem(
        name=raw_name,
        is_folder=False,
        parent_id=parent_id,
        owner=user.get("owner_key") or user["username"],
        perm_type=str(data.get("perm_type") or "private") if data.get("perm_type") in ("private", "public", "group", "user") else "private",
        file_size=0,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    dest = _disk_path(item)
    _create_office_file(dest, ext)
    item.file_size = dest.stat().st_size
    db.commit()
    return JSONResponse({"ok": True, "item": _serialize_item(item, user, set(), _base_prefix(request))})


@app.post("/api/upload")
async def api_upload(
    request: Request,
    files: List[UploadFile] = File(...),
    parent_id: Optional[str] = Form(None),
    perm_type: str = Form("private"),
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    pid: Optional[int] = None
    if parent_id and str(parent_id).strip().isdigit():
        parent = db.get(CloudItem, int(parent_id))
        if not parent or not parent.is_folder or not _has_access(db, parent, user):
            raise HTTPException(404, "Zielordner nicht gefunden.")
        pid = int(parent.id)
    if perm_type not in ("private", "public", "group", "user"):
        perm_type = "private"

    created = []
    prefix = _base_prefix(request)
    for uf in files:
        fname = Path(uf.filename or "datei").name.strip()
        if not _valid_filename(fname):
            raise HTTPException(422, f"Ungültiger Dateiname: {fname}")
        item = CloudItem(
            name=fname,
            is_folder=False,
            parent_id=pid,
            owner=user.get("owner_key") or user["username"],
            perm_type=perm_type,
            file_size=0,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        dest = _disk_path(item)
        size = 0
        with dest.open("wb") as out:
            while True:
                chunk = await uf.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
        item.file_size = size
        db.commit()
        created.append(_serialize_item(item, user, set(), prefix))
    return JSONResponse({"ok": True, "items": created})


@app.post("/api/files/{item_id}/rename")
async def api_rename(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or not _can_manage(item, user):
        raise HTTPException(403, "Keine Berechtigung zum Umbenennen.")
    data = await request.json()
    new_name = str(data.get("name") or "").strip()
    if not _valid_filename(new_name):
        raise HTTPException(422, "Ungültiger Name.")
    if not item.is_folder:
        old_path = _disk_path(item)
        item.name = new_name
        new_path = _disk_path(item)
        if old_path.is_file():
            old_path.rename(new_path)
    else:
        item.name = new_name
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/api/files/{item_id}/permissions")
async def api_permissions(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or not _can_manage(item, user):
        raise HTTPException(403, "Keine Berechtigung.")
    data = await request.json()
    pt = str(data.get("perm_type") or "private")
    if pt not in ("private", "public", "group", "user"):
        raise HTTPException(422, "Ungültiger Berechtigungstyp.")
    item.perm_type = pt
    item.allowed_group = str(data.get("allowed_group") or "").strip() or None
    item.allowed_users = str(data.get("allowed_users") or "").strip() or None
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/api/files/{item_id}/favorite")
def api_toggle_favorite(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or not _has_access(db, item, user):
        raise HTTPException(404, "Datei nicht gefunden.")
    existing = db.query(CloudFavorite).filter_by(user_id=int(user["id"]), item_id=item_id).first()
    if existing:
        db.delete(existing)
        db.commit()
        return JSONResponse({"ok": True, "is_favorite": False})
    db.add(CloudFavorite(user_id=int(user["id"]), item_id=item_id))
    db.commit()
    return JSONResponse({"ok": True, "is_favorite": True})


_EXTRA_CLOUD_ITEM_REF_TABLES = (
    "cloud_video_references",
    "agency_artist_cloud_images",
    "agency_link_list_cloud_images",
    "agency_news_cloud_images",
)


def _safe_delete_cloud_item(db: Session, node: CloudItem, deleted_ids: Optional[set[int]] = None) -> int:
    if deleted_ids is None:
        deleted_ids = set()
    nid = int(node.id)
    if nid in deleted_ids:
        return 0
    deleted_ids.add(nid)
    cnt = 1
    if node.is_folder:
        children = db.query(CloudItem).filter(CloudItem.parent_id == nid).all()
        for ch in children:
            cnt += _safe_delete_cloud_item(db, ch, deleted_ids)
        db.flush()
    else:
        try:
            p = _disk_path(node)
            if p.is_file():
                p.unlink(missing_ok=True)
        except OSError:
            pass
    db.query(CloudFavorite).filter(CloudFavorite.item_id == nid).delete(synchronize_session=False)
    db.query(CloudShare).filter(CloudShare.item_id == nid).delete(synchronize_session=False)
    db.query(CloudSignRequest).filter(CloudSignRequest.item_id == nid).delete(synchronize_session=False)
    for ref_tbl in _EXTRA_CLOUD_ITEM_REF_TABLES:
        try:
            with db.begin_nested():
                db.execute(text(f"DELETE FROM {ref_tbl} WHERE item_id = :id"), {"id": nid})
        except Exception:
            pass
    try:
        db.query(CloudItem).filter(CloudItem.id == nid).delete(synchronize_session=False)
        db.flush()
    except Exception as exc:
        db.rollback()
        raise HTTPException(409, f"„{node.name}“ konnte wegen einer Datenbank-Verknüpfung nicht gelöscht werden: {str(exc)[:180]}")
    return cnt


@app.delete("/api/files/{item_id}")
def api_delete_item(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or not _can_manage(item, user):
        raise HTTPException(403, "Keine Berechtigung zum Löschen.")
    _safe_delete_cloud_item(db, item)
    db.commit()
    return JSONResponse({"ok": True})


@app.get("/api/files/{item_id}/download")
def api_download(item_id: int, request: Request, profile_share: int = 0, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user, allow_other_own_profiles=bool(profile_share)):
        raise HTTPException(404, "Datei nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt auf dem Datenträger.")
    return FileResponse(str(p), filename=item.name)


@app.get("/api/files/{item_id}/preview")
def api_preview(item_id: int, request: Request, profile_share: int = 0, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user, allow_other_own_profiles=bool(profile_share)):
        raise HTTPException(404, "Datei nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt auf dem Datenträger.")
    ext = Path(item.name).suffix.lower()
    ctype = MEDIA_TYPES.get(ext) or mimetypes.guess_type(item.name)[0] or "application/octet-stream"
    return FileResponse(
        str(p),
        media_type=ctype,
        headers={"Content-Disposition": f'inline; filename="{urllib.parse.quote(item.name)}"'},
    )


def _owned_profiles_for_account(user: Dict[str, Any], prefix: str) -> List[Dict[str, Any]]:
    personal = {
        "type": "user",
        "icon": "👤",
        "id": str(user["id"]),
        "owner_key": user["username"],
        "owner_keys": [user["username"]],
        "label": user.get("display_name") or user["username"],
        "handle": user["username"],
        "bio": user.get("short_bio") or "",
        "roles": [{"kind": "user", "label": "Hauptkonto", "url": "/"}],
        "avatar_url": _user_avatar_url(user["id"], prefix),
    }
    linked = _fetch_linked_profiles(int(user["id"]))
    for p in linked:
        p["avatar_url"] = f"{prefix}/api/avatar/page/{p['type']}/{urllib.parse.quote(str(p['id']))}"
    return [personal] + linked


@app.get("/api/shares/profiles")
def api_list_profile_shares(request: Request, db: Session = Depends(get_db)):
    """Listet alle anderen Seiten/Fanpages/Artists (und Hauptkonto) desselben Account-Inhabers als Freigaben."""
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    active = user.get("active_profile") or {}
    active_pair = (str(active.get("type") or "user"), str(active.get("id") or user["id"]))
    all_profiles = _owned_profiles_for_account(user, prefix)
    other_profiles = []
    for p in all_profiles:
        if (str(p["type"]), str(p["id"])) == active_pair:
            continue
        okeys = _profile_owner_keys(p)
        q = db.query(CloudItem).filter(CloudItem.owner.in_(okeys))
        files = q.filter(CloudItem.is_folder == False).all()  # noqa: E712
        folders_cnt = q.filter(CloudItem.is_folder == True).count()  # noqa: E712
        other_profiles.append({
            **p,
            "file_count": len(files),
            "folder_count": folders_cnt,
            "total_bytes": sum(int(f.file_size or 0) for f in files),
        })
    return JSONResponse({"profiles": other_profiles}, headers={"Cache-Control": "no-store"})


@app.get("/api/shares/profiles/{ptype}/{pid}/files")
def api_profile_share_files(
    ptype: str,
    pid: str,
    request: Request,
    folder_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """Durchsucht Dateien einer anderen eigenen Seite/Fanpage/Artist als Account-Inhaber unter Freigaben."""
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    all_profiles = _owned_profiles_for_account(user, prefix)
    target = next((p for p in all_profiles if str(p["type"]) == ptype and str(p["id"]) == str(pid)), None)
    if not target:
        raise HTTPException(403, "Dieses Profil gehört nicht zu deinem Konto.")
    okeys = set(_profile_owner_keys(target))
    query = db.query(CloudItem).filter(CloudItem.owner.in_(list(okeys)), CloudItem.parent_id == folder_id)
    rows = query.order_by(CloudItem.is_folder.desc(), CloudItem.name.asc()).all()
    items = []
    for itm in rows:
        ser = _serialize_item(itm, user, set(), prefix)
        ser["download_url"] = f"{prefix}/api/files/{itm.id}/download?profile_share=1"
        ser["preview_url"] = f"{prefix}/api/files/{itm.id}/preview?profile_share=1"
        items.append(ser)

    breadcrumbs: List[Dict[str, Any]] = []
    cur_id = folder_id
    guard = 0
    while cur_id is not None and guard < 20:
        guard += 1
        f = db.get(CloudItem, cur_id)
        if not f or not f.is_folder or f.owner not in okeys:
            break
        breadcrumbs.append({"id": int(f.id), "name": f.name})
        cur_id = f.parent_id
    breadcrumbs.reverse()

    return JSONResponse(
        {"profile": target, "items": items, "breadcrumbs": breadcrumbs, "folder_id": folder_id},
        headers={"Cache-Control": "no-store"},
    )


def _send_cloud_email(db: Session, to_addr: str, subject: str, body: str) -> None:
    if not to_addr or "@" not in to_addr:
        raise HTTPException(422, "Bitte eine gültige Empfänger-E-Mail-Adresse angeben.")
    cfg = _load_settings(db)
    host = cfg.get("smtp_host", "").strip()
    if not host:
        raise HTTPException(422, "Bitte zuerst im Admin-Menü einen SMTP-Server konfigurieren.")
    port = int(cfg.get("smtp_port") or 587)
    sec = cfg.get("smtp_security", "starttls").lower()
    from_addr = cfg.get("smtp_from") or cfg.get("smtp_username") or f"cloud@{host}"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(body)
    try:
        if sec == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=10, context=ssl.create_default_context()) as srv:
                if cfg.get("smtp_username"):
                    srv.login(cfg["smtp_username"], cfg.get("smtp_password", ""))
                srv.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as srv:
                if sec == "starttls":
                    srv.starttls(context=ssl.create_default_context())
                if cfg.get("smtp_username"):
                    srv.login(cfg["smtp_username"], cfg.get("smtp_password", ""))
                srv.send_message(msg)
    except Exception as exc:
        raise HTTPException(502, f"E-Mail-Versand fehlgeschlagen: {exc}")


def _share_meta_get(db: Session, token: str) -> Dict[str, Any]:
    row = db.get(CloudSetting, f"share_meta:{token}")
    if row and row.value:
        try:
            d = json.loads(row.value)
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def _share_meta_save(db: Session, token: str, meta: Dict[str, Any]) -> None:
    key = f"share_meta:{token}"
    raw = json.dumps(meta, ensure_ascii=False)
    row = db.get(CloudSetting, key)
    if row:
        row.value = raw
        row.updated_at = datetime.now()
    else:
        db.add(CloudSetting(key=key, value=raw, updated_at=datetime.now()))
    db.commit()


def _hash_share_pw(password: str, token: str) -> str:
    return hashlib.sha256(f"{SESSION_SECRET}:{token}:{password}".encode("utf-8")).hexdigest()


def _share_is_expired(meta: Dict[str, Any]) -> bool:
    exp = str(meta.get("expires_at") or "").strip()
    if not exp:
        return False
    try:
        return datetime.now() > datetime.fromisoformat(exp)
    except ValueError:
        return False


def _share_limit_reached(meta: Dict[str, Any]) -> bool:
    mx = int(meta.get("max_downloads") or 0)
    cnt = int(meta.get("downloads_count") or 0)
    return mx > 0 and cnt >= mx


@app.post("/api/files/{item_id}/share")
async def api_create_share(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    _require_right(db, user, "can_share_public")
    item = db.get(CloudItem, item_id)
    if not item or not _has_access(db, item, user):
        raise HTTPException(404, "Datei nicht gefunden.")
    data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    view_only = bool(data.get("view_only", False))
    raw_slug = str(data.get("slug") or "").strip()
    if raw_slug:
        clean_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw_slug).strip("-")[:56]
        if len(clean_slug) < 3:
            raise HTTPException(422, "Permalink-Slug muss mindestens 3 Zeichen (Buchstaben/Zahlen/-/_) haben.")
        if db.get(CloudShare, clean_slug):
            raise HTTPException(409, f"Der Permalink-Slug „{clean_slug}“ ist bereits vergeben.")
        token = clean_slug
    else:
        token = secrets.token_urlsafe(18)

    custom_name = str(data.get("custom_name") or "").strip()[:160]
    password = str(data.get("password") or "").strip()
    max_dl = max(0, int(data.get("max_downloads") or 0))
    expires_at = str(data.get("expires_at") or "").strip()[:32]
    if expires_at:
        try:
            datetime.fromisoformat(expires_at)
        except ValueError:
            raise HTTPException(422, "Ungültiges Ablaufdatum.")

    share = CloudShare(token=token, item_id=item.id, creator_id=int(user["id"]), view_only=view_only)
    db.add(share)
    if not item.share_token:
        item.share_token = token
    db.commit()

    meta = {
        "custom_name": custom_name,
        "password_hash": _hash_share_pw(password, token) if password else "",
        "max_downloads": max_dl,
        "downloads_count": 0,
        "expires_at": expires_at,
    }
    _share_meta_save(db, token, meta)
    prefix = _base_prefix(request)
    return JSONResponse({"ok": True, "token": token, "url": f"{prefix}/s/{token}"})


@app.get("/api/shares")
def api_list_shares(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    rows = (
        db.query(CloudShare, CloudItem)
        .join(CloudItem, CloudItem.id == CloudShare.item_id)
        .filter(CloudShare.creator_id == int(user["id"]))
        .order_by(CloudShare.created_at.desc())
        .all()
    )
    out = []
    for sh, itm in rows:
        meta = _share_meta_get(db, sh.token)
        out.append({
            "token": sh.token,
            "item_id": itm.id,
            "name": meta.get("custom_name") or itm.name,
            "original_name": itm.name,
            "custom_name": meta.get("custom_name") or "",
            "is_folder": bool(itm.is_folder),
            "view_only": bool(sh.view_only),
            "has_password": bool(meta.get("password_hash")),
            "max_downloads": int(meta.get("max_downloads") or 0),
            "downloads_count": int(meta.get("downloads_count") or 0),
            "expires_at": meta.get("expires_at") or "",
            "expired": _share_is_expired(meta),
            "limit_reached": _share_limit_reached(meta),
            "url": f"{prefix}/s/{sh.token}",
            "created_at": sh.created_at.isoformat() if sh.created_at else "",
        })
    return JSONResponse({"shares": out}, headers={"Cache-Control": "no-store"})


@app.patch("/api/shares/{token}")
async def api_update_share(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    sh = db.get(CloudShare, token)
    if not sh or (sh.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Freigabe nicht gefunden.")
    data = await request.json()
    meta = _share_meta_get(db, token)
    if "custom_name" in data:
        meta["custom_name"] = str(data.get("custom_name") or "").strip()[:160]
    if "view_only" in data:
        sh.view_only = bool(data.get("view_only"))
    if "max_downloads" in data:
        meta["max_downloads"] = max(0, int(data.get("max_downloads") or 0))
    if "expires_at" in data:
        exp = str(data.get("expires_at") or "").strip()[:32]
        if exp:
            try:
                datetime.fromisoformat(exp)
            except ValueError:
                raise HTTPException(422, "Ungültiges Ablaufdatum.")
        meta["expires_at"] = exp
    if "password" in data:
        pw = str(data.get("password") or "").strip()
        if pw == "__CLEAR__":
            meta["password_hash"] = ""
        elif pw:
            meta["password_hash"] = _hash_share_pw(pw, token)
    db.commit()
    _share_meta_save(db, token, meta)
    return JSONResponse({"ok": True})


@app.post("/api/shares/{token}/email")
async def api_email_share(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    sh = db.get(CloudShare, token)
    if not sh or (sh.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Freigabe nicht gefunden.")
    item = db.get(CloudItem, sh.item_id)
    meta = _share_meta_get(db, token)
    data = await request.json()
    to_addr = str(data.get("to") or "").strip()
    note = str(data.get("message") or "").strip()[:1000]
    prefix = _base_prefix(request)
    share_url = f"{str(request.base_url).rstrip('/')}{prefix}/s/{token}"
    if SAL_PUBLIC_URL:
        share_url = f"{SAL_PUBLIC_URL}{prefix}/s/{token}" if prefix else f"https://cloud.sal-sys.de/s/{token}"
    title = meta.get("custom_name") or (item.name if item else token)
    extra_lines = []
    if meta.get("expires_at"):
        extra_lines.append(f"Gültig bis: {meta['expires_at'].replace('T', ' ')}")
    if meta.get("password_hash"):
        extra_lines.append("Hinweis: Dieser Link ist passwortgeschützt.")
    if sh.view_only:
        extra_lines.append("Modus: Nur Vorschau (Download deaktiviert).")
    body = (
        f"Hallo,\n\n{user.get('display_name') or user['username']} hat eine Datei in der SAL Cloud mit dir geteilt:\n\n"
        f"Titel: {title}\nLink: {share_url}\n"
        + (f"\nNachricht:\n{note}\n" if note else "")
        + ("\n" + "\n".join(extra_lines) + "\n" if extra_lines else "")
        + "\nViele Grüße\nSAL Cloud"
    )
    _send_cloud_email(db, to_addr, f"SAL Cloud Freigabe: {title}", body)
    return JSONResponse({"ok": True})


@app.delete("/api/shares/{token}")
def api_delete_share(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    sh = db.get(CloudShare, token)
    if not sh or (sh.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Freigabe nicht gefunden.")
    db.delete(sh)
    row_meta = db.get(CloudSetting, f"share_meta:{token}")
    if row_meta:
        db.delete(row_meta)
    db.commit()
    return JSONResponse({"ok": True})


def _share_error_page(title: str, msg: str, status: int = 404) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{html.escape(title)} – SAL Cloud</title>
        <style>body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:#090e1a;color:#f8fafc;font:15px/1.6 Inter,system-ui,sans-serif}}
        .card{{max-width:460px;width:100%;background:#111827;border:1px solid rgba(148,163,184,.2);border-radius:16px;padding:26px;text-align:center}}</style></head>
        <body><div class="card"><div style="font-size:40px;margin-bottom:8px">🔒</div><h1 style="margin:0 0 8px;font-size:20px">{html.escape(title)}</h1><p style="color:#94a3b8;margin:0">{html.escape(msg)}</p></div></body></html>""",
        status_code=status,
    )


def _share_unlocked(request: Request, token: str, meta: Dict[str, Any]) -> bool:
    if not meta.get("password_hash"):
        return True
    unlocked = request.session.get("unlocked_shares") or {}
    return hmac.compare_digest(str(unlocked.get(token) or ""), str(meta.get("password_hash") or ""))


@app.post("/s/{token}", response_class=HTMLResponse)
def public_share_unlock(token: str, request: Request, password: str = Form(""), db: Session = Depends(get_db)):
    sh = db.get(CloudShare, token)
    if not sh:
        return _share_error_page("Freigabe nicht gefunden", "Dieser Freigabe-Link existiert nicht mehr.", 404)
    meta = _share_meta_get(db, token)
    if meta.get("password_hash") and hmac.compare_digest(_hash_share_pw(password.strip(), token), meta["password_hash"]):
        unlocked = dict(request.session.get("unlocked_shares") or {})
        unlocked[token] = meta["password_hash"]
        request.session["unlocked_shares"] = unlocked
        prefix = _base_prefix(request)
        return RedirectResponse(f"{prefix}/s/{urllib.parse.quote(token)}", status_code=303)
    return public_share_page(token, request, db, err="Falsches Passwort.")


@app.get("/s/{token}", response_class=HTMLResponse)
def public_share_page(token: str, request: Request, db: Session = Depends(get_db), err: str = ""):
    sh = db.get(CloudShare, token)
    item = db.get(CloudItem, sh.item_id) if sh else db.query(CloudItem).filter(CloudItem.share_token == token).first()
    if not item:
        return _share_error_page("Freigabe nicht gefunden", "Dieser Freigabe-Link existiert nicht oder wurde gelöscht.", 404)
    meta = _share_meta_get(db, token) if sh else {}
    if _share_is_expired(meta):
        return _share_error_page("Link abgelaufen", "Dieser Freigabe-Link ist zeitlich abgelaufen.", 410)
    if _share_limit_reached(meta):
        return _share_error_page("Download-Limit erreicht", "Die maximale Anzahl an Aufrufen/Downloads für diesen Link wurde erreicht.", 410)

    prefix = _base_prefix(request)
    display_title = meta.get("custom_name") or item.name
    if meta.get("password_hash") and not _share_unlocked(request, token, meta):
        err_html = f'<p style="color:#fca5a5;font-size:13px;margin:8px 0 0">{html.escape(err)}</p>' if err else ""
        return HTMLResponse(
            f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
            <title>{html.escape(display_title)} – SAL Cloud</title>
            <style>body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:#090e1a;color:#f8fafc;font:15px/1.5 Inter,system-ui,sans-serif}}
            .card{{max-width:420px;width:100%;background:#111827;border:1px solid rgba(148,163,184,.2);border-radius:16px;padding:26px}}
            input{{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:10px;border:1px solid #334155;background:#0b1222;color:#fff;margin:12px 0}}
            button{{width:100%;padding:11px;border:0;border-radius:10px;background:linear-gradient(135deg,#3b82f6,#06b6d4);color:#fff;font-weight:700;cursor:pointer}}</style></head>
            <body><div class="card"><small style="color:#5eead4;letter-spacing:.1em;font-weight:800">SAL CLOUD · PASSWORTSCHUTZ</small>
            <h1 style="margin:8px 0 6px;font-size:20px">🔐 {html.escape(display_title)}</h1>
            <p style="color:#94a3b8;font-size:13.5px;margin:0">Bitte gib das Freigabe-Passwort ein, um fortzufahren.</p>
            <form method="post" action="{prefix}/s/{urllib.parse.quote(token)}"><input type="password" name="password" placeholder="Passwort" required autofocus><button type="submit">Freigabe öffnen</button>{err_html}</form></div></body></html>""",
            headers={"Cache-Control": "no-store"},
        )

    view_only = bool(sh.view_only) if sh else False
    dl_url = f"{prefix}/s/{urllib.parse.quote(token)}/file"
    kind = _file_kind(item.name, bool(item.is_folder))
    media_html = ""
    if kind == "pdf":
        suffix = "#toolbar=0&navpanes=0" if view_only else ""
        media_html = f'<iframe src="{dl_url}{suffix}" style="width:100%;height:72vh;border:1px solid #334155;border-radius:12px;background:#fff"></iframe>'
    elif kind == "image":
        media_html = f'<img src="{dl_url}" style="max-width:100%;max-height:72vh;border-radius:12px" oncontextmenu="return {str(not view_only).lower()}">'
    elif kind == "audio":
        ctl = 'controls controlsList="nodownload"' if view_only else "controls"
        media_html = f'<audio {ctl} src="{dl_url}" style="width:100%"></audio>'
    elif kind == "video":
        ctl = 'controls controlsList="nodownload"' if view_only else "controls"
        media_html = f'<video {ctl} src="{dl_url}" style="width:100%;max-height:72vh;border-radius:12px"></video>'
    elif kind in ("markdown", "text"):
        p = _disk_path(item)
        txt = p.read_text(encoding="utf-8", errors="replace")[:50000] if p.is_file() else ""
        media_html = f'<pre style="max-height:70vh;overflow:auto;background:#0b1222;padding:16px;border-radius:12px;border:1px solid #1e293b;white-space:pre-wrap;font-size:13.5px">{html.escape(txt)}</pre>'

    meta_badges = []
    if view_only:
        meta_badges.append("👁️ Nur Vorschau (Download deaktiviert)")
    if meta.get("expires_at"):
        meta_badges.append("⏳ Gültig bis " + meta["expires_at"].replace("T", " "))
    if int(meta.get("max_downloads") or 0) > 0:
        meta_badges.append(f"🔢 Aufrufe: {int(meta.get('downloads_count') or 0)} / {int(meta['max_downloads'])}")
    badges_html = "".join(f'<span style="display:inline-block;padding:3px 9px;border-radius:999px;background:#1e293b;color:#93c5fd;font-size:12px;margin-right:6px">{html.escape(b)}</span>' for b in meta_badges)

    dl_btn_html = "" if view_only else f'<p style="margin-top:16px"><a class="btn" href="{dl_url}?download=1">⬇ Herunterladen</a></p>'
    return HTMLResponse(
        f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{html.escape(display_title)} – SAL Cloud</title>
        <style>body{{margin:0;padding:24px;background:#090e1a;color:#f8fafc;font:15px/1.5 Inter,system-ui,sans-serif}}
        main{{max-width:920px;margin:0 auto;background:#111827;border:1px solid rgba(148,163,184,.2);border-radius:16px;padding:24px}}
        a.btn{{display:inline-block;padding:10px 16px;background:linear-gradient(135deg,#3b82f6,#06b6d4);color:#fff;border-radius:10px;text-decoration:none;font-weight:700}}</style></head>
        <body><main><small style="color:#5eead4;letter-spacing:.1em;font-weight:800">SAL CLOUD · FREIGABE</small>
        <h1 style="margin:8px 0 10px">{html.escape(display_title)}</h1>
        <div style="margin-bottom:14px">{badges_html}</div>{media_html}{dl_btn_html}</main></body></html>""",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/s/{token}/file")
def public_share_file(token: str, request: Request, download: int = 0, db: Session = Depends(get_db)):
    sh = db.get(CloudShare, token)
    item = db.get(CloudItem, sh.item_id) if sh else db.query(CloudItem).filter(CloudItem.share_token == token).first()
    if not item or item.is_folder:
        raise HTTPException(404, "Datei nicht gefunden.")
    meta = _share_meta_get(db, token) if sh else {}
    if _share_is_expired(meta):
        raise HTTPException(410, "Freigabe abgelaufen.")
    if _share_limit_reached(meta):
        raise HTTPException(410, "Download-Limit erreicht.")
    if meta.get("password_hash") and not _share_unlocked(request, token, meta):
        raise HTTPException(403, "Passwort erforderlich.")
    if sh and sh.view_only and download:
        raise HTTPException(403, "Download ist für diese Freigabe deaktiviert (Nur Vorschau).")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt.")
    if sh and (download or int(meta.get("max_downloads") or 0) > 0):
        meta["downloads_count"] = int(meta.get("downloads_count") or 0) + 1
        _share_meta_save(db, token, meta)
    if download:
        return FileResponse(str(p), filename=meta.get("custom_name") or item.name)
    ext = Path(item.name).suffix.lower()
    ctype = MEDIA_TYPES.get(ext) or mimetypes.guess_type(item.name)[0] or "application/octet-stream"
    return FileResponse(str(p), media_type=ctype, headers={"Content-Disposition": f'inline; filename="{urllib.parse.quote(item.name)}"'})


# ---------------- EURO-OFFICE INTEGRATION ----------------

@app.get("/api/files/{item_id}/office-config")
def api_office_config(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(403, "Kein Zugriff auf diese Datei.")
    ext = Path(item.name).suffix.lower().lstrip(".")
    if ext not in OFFICE_EDIT_EXT:
        raise HTTPException(415, "Dieses Format kann nicht in Euro-Office bearbeitet werden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    doc_type = "cell" if ext in ("xlsx", "xls", "ods", "csv") else ("slide" if ext in ("pptx", "ppt", "odp") else "word")
    disk_name = f"{item.id}_{item.name}"
    mtime = p.stat().st_mtime_ns
    doc_key = f"sal_cloud_{item.id}_{mtime}"
    doc_url = (
        f"{CLOUD_INTERNAL_URL}/office/raw/{urllib.parse.quote(disk_name)}?"
        + urllib.parse.urlencode({"access": _office_access_code(disk_name)})
    )
    config = {
        "documentType": doc_type,
        "width": "100%",
        "height": "100%",
        "document": {
            "fileType": ext,
            "key": doc_key,
            "title": item.name,
            "url": doc_url,
            "permissions": {"edit": True, "download": True, "print": True},
        },
        "editorConfig": {
            "mode": "edit",
            "callbackUrl": f"{CLOUD_INTERNAL_URL}/office/callback/{item.id}",
            "user": {"id": str(user["id"]), "name": user["username"]},
            "lang": "de",
        },
    }
    config["token"] = jwt.encode(config, OFFICE_JWT_SECRET, algorithm="HS256")
    return JSONResponse({"config": config, "api_js": "/ds-vpath/web-apps/apps/api/documents/api.js"})


@app.get("/office/raw/{filename}")
def office_raw_download(filename: str, access: str = ""):
    if not _valid_filename(filename) or not hmac.compare_digest(access or "", _office_access_code(filename)):
        raise HTTPException(403, "Ungültiger Zugriffscode.")
    p = CLOUD_DIR / filename
    if not p.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    return FileResponse(str(p))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@app.post("/office/callback/{item_id}")
def office_callback(item_id: int, request: Request, data: dict, db: Session = Depends(get_db)):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        signed = jwt.decode(token if scheme.lower() == "bearer" else "", OFFICE_JWT_SECRET, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return JSONResponse({"error": 1}, status_code=403)
    payload = signed.get("payload", signed)
    if not isinstance(payload, dict) or any(payload.get(k) != data.get(k) for k in ("status", "key", "url")):
        return JSONResponse({"error": 1}, status_code=403)
    if data.get("status") not in (2, 6):
        return JSONResponse({"error": 0})
    item = db.get(CloudItem, item_id)
    url = data.get("url")
    key = data.get("key")
    if not item or item.is_folder or not isinstance(url, str) or not isinstance(key, str) or not key.startswith(f"sal_cloud_{item_id}_"):
        return JSONResponse({"error": 1})
    parts = urllib.parse.urlsplit(url)
    cache_path = parts.path.removeprefix("/ds-vpath")
    decoded = urllib.parse.unquote(cache_path)
    if not decoded.startswith("/cache/files/") or "\\" in decoded or any(seg in (".", "..") for seg in decoded.split("/")):
        return JSONResponse({"error": 1})
    internal_url = urllib.parse.urlunsplit(("http", EUROOFFICE_INTERNAL_HOST, cache_path, parts.query, ""))
    dest = _disk_path(item)
    tmp = None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(internal_url, timeout=30) as dl:
            with tempfile.NamedTemporaryFile(dir=str(CLOUD_DIR), delete=False) as out:
                tmp = out.name
                shutil.copyfileobj(dl, out)
        item.file_size = os.path.getsize(tmp)
        os.replace(tmp, str(dest))
        db.commit()
    except OSError:
        return JSONResponse({"error": 1})
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return JSONResponse({"error": 0})


# ---------------- CALDAV (KALENDER) & CARDDAV (ADRESSBUCH) ----------------

def _dav_headers(username: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    h = {"X-Remote-User": username}
    if extra:
        h.update(extra)
    return h


def _ensure_dav_collection(username: str, slug: str, kind: str, display_name: str) -> str:
    col_url = f"{CALENDAR_INTERNAL_URL}/{urllib.parse.quote(username)}/{slug}/"
    r = httpx.request("PROPFIND", col_url, headers=_dav_headers(username, {"Depth": "0"}), timeout=5.0)
    if r.status_code in (200, 207):
        return col_url
    tag = "<C:calendar xmlns:C=\"urn:ietf:params:xml:ns:caldav\"/>" if kind == "calendar" else "<CR:addressbook xmlns:CR=\"urn:ietf:params:xml:ns:carddav\"/>"
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:mkcol xmlns:D="DAV:"><D:set><D:prop>'
        f"<D:resourcetype><D:collection/>{tag}</D:resourcetype>"
        f"<D:displayname>{html.escape(display_name)}</D:displayname>"
        "</D:prop></D:set></D:mkcol>"
    )
    httpx.request("MKCOL", col_url, headers=_dav_headers(username, {"Content-Type": "application/xml"}), content=body.encode("utf-8"), timeout=5.0)
    return col_url


def _unfold_dav_lines(text_data: str) -> List[str]:
    out: List[str] = []
    for line in text_data.replace("\r\n", "\n").splitlines():
        if (line.startswith(" ") or line.startswith("\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _parse_ics_event(raw: str, href: str) -> Optional[Dict[str, Any]]:
    lines = _unfold_dav_lines(raw)
    in_ev = False
    ev: Dict[str, Any] = {"href": href, "uid": "", "summary": "", "start": "", "end": "", "location": "", "description": ""}
    for line in lines:
        if line == "BEGIN:VEVENT":
            in_ev = True
            continue
        if line == "END:VEVENT":
            break
        if not in_ev or ":" not in line:
            continue
        k_part, val = line.split(":", 1)
        k = k_part.split(";", 1)[0].upper()
        if k == "UID":
            ev["uid"] = val.strip()
        elif k == "SUMMARY":
            ev["summary"] = val.replace("\\n", "\n").replace("\\,", ",").strip()
        elif k == "DTSTART":
            ev["start"] = val.strip()
        elif k == "DTEND":
            ev["end"] = val.strip()
        elif k == "LOCATION":
            ev["location"] = val.replace("\\,", ",").strip()
        elif k == "DESCRIPTION":
            ev["description"] = val.replace("\\n", "\n").replace("\\,", ",").strip()
    return ev if ev["summary"] or ev["uid"] else None


def _parse_vcard(raw: str, href: str) -> Optional[Dict[str, Any]]:
    lines = _unfold_dav_lines(raw)
    c: Dict[str, Any] = {"href": href, "uid": "", "name": "", "email": "", "phone": "", "org": "", "note": ""}
    for line in lines:
        if ":" not in line:
            continue
        k_part, val = line.split(":", 1)
        k = k_part.split(";", 1)[0].upper()
        if k == "UID":
            c["uid"] = val.strip()
        elif k == "FN":
            c["name"] = val.strip()
        elif k == "EMAIL" and not c["email"]:
            c["email"] = val.strip()
        elif k == "TEL" and not c["phone"]:
            c["phone"] = val.strip()
        elif k == "ORG":
            c["org"] = val.replace(";", " ").strip()
        elif k == "NOTE":
            c["note"] = val.replace("\\n", "\n").strip()
    return c if c["name"] or c["email"] or c["uid"] else None


_CAL_PALETTE = ("#3b82f6", "#10b981", "#a855f7", "#f59e0b", "#ef4444", "#06b6d4", "#ec4899")


def _dav_principals(user: Dict[str, Any]) -> List[str]:
    principals = [f"u{int(user['id'])}"]
    uname = str(user.get("username") or "").strip()
    if uname and uname not in principals:
        principals.append(uname)
    return principals


def _discover_dav_calendars(dav_user: str) -> List[Dict[str, Any]]:
    base_url = f"{CALENDAR_INTERNAL_URL}/{urllib.parse.quote(dav_user)}/"
    prop_body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:propfind xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:A="http://apple.com/ns/ical/">'
        "<D:prop><D:displayname/><D:resourcetype/><A:calendar-color/></D:prop>"
        "</D:propfind>"
    )
    r = httpx.request(
        "PROPFIND",
        base_url,
        headers=_dav_headers(dav_user, {"Depth": "1", "Content-Type": "application/xml"}),
        content=prop_body.encode("utf-8"),
        timeout=5.0,
    )
    if r.status_code not in (200, 207):
        return []
    found: List[Dict[str, Any]] = []
    root = ET.fromstring(r.text)
    for resp in root.findall(".//{DAV:}response"):
        href = (resp.findtext("{DAV:}href") or "").strip()
        if not href:
            continue
        is_cal = resp.find(".//{urn:ietf:params:xml:ns:caldav}calendar") is not None
        if not is_cal:
            continue
        dname = (resp.findtext(".//{DAV:}displayname") or "").strip()
        color = (resp.findtext(".//{http://apple.com/ns/ical/}calendar-color") or "").strip()
        clean_href = "/" + href.lstrip("/")
        if not clean_href.endswith("/"):
            clean_href += "/"
        slug = clean_href.rstrip("/").split("/")[-1]
        found.append({
            "href": clean_href,
            "slug": slug,
            "name": dname or slug or "Kalender",
            "color": color[:9] if color.startswith("#") else "",
            "dav_user": dav_user,
            "dav_url": f"{SAL_PUBLIC_URL}/SALCalendar{clean_href}",
        })
    return found


@app.get("/api/calendar/events")
def api_calendar_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    primary_dav = f"u{int(user['id'])}"
    try:
        calendars: List[Dict[str, Any]] = []
        seen_hrefs: set[str] = set()
        for principal in _dav_principals(user):
            try:
                for cal in _discover_dav_calendars(principal):
                    if cal["href"] not in seen_hrefs:
                        seen_hrefs.add(cal["href"])
                        calendars.append(cal)
            except Exception:
                continue

        if not calendars:
            _ensure_dav_collection(primary_dav, "kalender", "calendar", "SAL Kalender")
            calendars = _discover_dav_calendars(primary_dav) or [{
                "href": f"/{primary_dav}/kalender/",
                "slug": "kalender",
                "name": "SAL Kalender",
                "color": _CAL_PALETTE[0],
                "dav_user": primary_dav,
                "dav_url": f"{SAL_PUBLIC_URL}/SALCalendar/{primary_dav}/kalender/",
            }]

        for idx, cal in enumerate(calendars):
            if not cal.get("color"):
                cal["color"] = _CAL_PALETTE[idx % len(_CAL_PALETTE)]

        report_body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
            "<D:prop><D:getetag/><C:calendar-data/></D:prop>"
            '<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT"/></C:comp-filter></C:filter>'
            "</C:calendar-query>"
        )
        events = []
        for cal in calendars:
            col_url = CALENDAR_INTERNAL_URL + cal["href"]
            try:
                r = httpx.request(
                    "REPORT",
                    col_url,
                    headers=_dav_headers(cal["dav_user"], {"Depth": "1", "Content-Type": "application/xml"}),
                    content=report_body.encode("utf-8"),
                    timeout=6.0,
                )
                if r.status_code in (200, 207):
                    root = ET.fromstring(r.text)
                    for resp in root.findall(".//{DAV:}response"):
                        href = resp.findtext("{DAV:}href") or ""
                        cdata = resp.findtext(".//{urn:ietf:params:xml:ns:caldav}calendar-data") or ""
                        if cdata:
                            ev = _parse_ics_event(cdata, href)
                            if ev:
                                ev["calendar_href"] = cal["href"]
                                ev["calendar_name"] = cal["name"]
                                ev["calendar_color"] = cal["color"]
                                events.append(ev)
            except Exception:
                continue

        events.sort(key=lambda x: x.get("start") or "")
        return JSONResponse({
            "ok": True,
            "calendars": calendars,
            "events": events,
            "dav_url": f"{SAL_PUBLIC_URL}/SALCalendar/{primary_dav}/",
        }, headers={"Cache-Control": "no-store"})
    except Exception as exc:
        return JSONResponse({"ok": False, "calendars": [], "events": [], "error": f"Kalenderserver nicht erreichbar: {exc}"})


@app.post("/api/calendar/calendars")
async def api_calendar_create_collection(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    name = str(data.get("name") or "").strip()[:100]
    color = str(data.get("color") or "#3b82f6").strip()
    if not name:
        raise HTTPException(422, "Bitte einen Kalendernamen eingeben.")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#3b82f6"
    slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")[:48] or ("cal-" + secrets.token_hex(4))
    dav_user = f"u{int(user['id'])}"
    col_url = f"{CALENDAR_INTERNAL_URL}/{dav_user}/{slug}/"
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:mkcol xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:A="http://apple.com/ns/ical/">'
        "<D:set><D:prop>"
        "<D:resourcetype><D:collection/><C:calendar/></D:resourcetype>"
        f"<D:displayname>{html.escape(name)}</D:displayname>"
        f"<A:calendar-color>{color}</A:calendar-color>"
        "</D:prop></D:set></D:mkcol>"
    )
    r = httpx.request("MKCOL", col_url, headers=_dav_headers(dav_user, {"Content-Type": "application/xml"}), content=body.encode("utf-8"), timeout=6.0)
    if r.status_code not in (200, 201, 204):
        raise HTTPException(502, f"Kalender konnte nicht erstellt werden (HTTP {r.status_code}).")
    return JSONResponse({"ok": True, "href": f"/{dav_user}/{slug}/"})


@app.post("/api/calendar/events")
async def api_calendar_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    summary = str(data.get("summary") or "").strip()[:160]
    start_raw = str(data.get("start") or "").strip()
    end_raw = str(data.get("end") or "").strip()
    location = str(data.get("location") or "").strip()[:160]
    description = str(data.get("description") or "").strip()[:600]
    cal_href = str(data.get("calendar_href") or "").strip()
    if not summary or not start_raw:
        raise HTTPException(422, "Titel und Startzeit sind erforderlich.")

    def _to_ics_dt(val: str) -> str:
        clean = re.sub(r"[-:]", "", val).replace(" ", "T")
        if len(clean) == 13:  # YYYYMMDDTHHMM
            clean += "00"
        return clean

    uid = secrets.token_hex(12) + "@sal-cloud"
    dtstart = _to_ics_dt(start_raw)
    dtend = _to_ics_dt(end_raw or start_raw)
    now_stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//SAL Cloud//DE",
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{now_stamp}",
            f"DTSTART:{dtstart}",
            f"DTEND:{dtend}",
            f"SUMMARY:{summary}",
            *( [f"LOCATION:{location}"] if location else [] ),
            *( [f"DESCRIPTION:{description.replace(chr(10), '\\n')}"] if description else [] ),
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    allowed_principals = _dav_principals(user)
    target_dav_user = f"u{int(user['id'])}"
    if cal_href:
        clean_cal = "/" + cal_href.lstrip("/")
        if not clean_cal.endswith("/"):
            clean_cal += "/"
        matched_principal = next((p for p in allowed_principals if clean_cal.startswith(f"/{p}/")), None)
        if not matched_principal:
            raise HTTPException(403, "Ungültiger Kalenderpfad.")
        target_dav_user = matched_principal
        col_url = CALENDAR_INTERNAL_URL + clean_cal
    else:
        col_url = _ensure_dav_collection(target_dav_user, "kalender", "calendar", "SAL Kalender")

    r = httpx.put(
        col_url + urllib.parse.quote(uid) + ".ics",
        headers=_dav_headers(target_dav_user, {"Content-Type": "text/calendar; charset=utf-8"}),
        content=ics.encode("utf-8"),
        timeout=6.0,
    )
    if r.status_code not in (200, 201, 204):
        raise HTTPException(502, f"Kalender-Speicherung fehlgeschlagen (HTTP {r.status_code}).")
    return JSONResponse({"ok": True, "uid": uid})


@app.delete("/api/calendar/events")
def api_calendar_delete(request: Request, href: str = "", db: Session = Depends(get_db)):
    user = _require_user(request, db)
    clean_href = "/" + href.lstrip("/")
    matched_principal = next((p for p in _dav_principals(user) if clean_href.startswith(f"/{p}/")), None)
    if not matched_principal:
        raise HTTPException(403, "Ungültiger Kalenderpfad.")
    r = httpx.delete(CALENDAR_INTERNAL_URL + clean_href, headers=_dav_headers(matched_principal), timeout=6.0)
    if r.status_code not in (200, 204, 404):
        raise HTTPException(502, f"Löschen fehlgeschlagen (HTTP {r.status_code}).")
    return JSONResponse({"ok": True})


@app.get("/api/contacts")
def api_contacts_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    try:
        col_url = _ensure_dav_collection(user["username"], "kontakte", "addressbook", "SAL Adressbuch")
        report_body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<CR:addressbook-query xmlns:D="DAV:" xmlns:CR="urn:ietf:params:xml:ns:carddav">'
            "<D:prop><D:getetag/><CR:address-data/></D:prop>"
            "</CR:addressbook-query>"
        )
        r = httpx.request(
            "REPORT",
            col_url,
            headers=_dav_headers(user["username"], {"Depth": "1", "Content-Type": "application/xml"}),
            content=report_body.encode("utf-8"),
            timeout=6.0,
        )
        contacts = []
        if r.status_code in (200, 207):
            root = ET.fromstring(r.text)
            for resp in root.findall(".//{DAV:}response"):
                href = resp.findtext("{DAV:}href") or ""
                vdata = resp.findtext(".//{urn:ietf:params:xml:ns:carddav}address-data") or ""
                if vdata:
                    c = _parse_vcard(vdata, href)
                    if c:
                        contacts.append(c)
        contacts.sort(key=lambda x: (x.get("name") or "").casefold())
        return JSONResponse({"ok": True, "contacts": contacts, "dav_url": f"{SAL_PUBLIC_URL}/SALCalendar/{urllib.parse.quote(user['username'])}/kontakte/"})
    except Exception as exc:
        return JSONResponse({"ok": False, "contacts": [], "error": f"Adressbuchserver nicht erreichbar: {exc}"})


@app.post("/api/contacts")
async def api_contacts_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    name = str(data.get("name") or "").strip()[:120]
    email = str(data.get("email") or "").strip()[:160]
    phone = str(data.get("phone") or "").strip()[:60]
    org = str(data.get("org") or "").strip()[:120]
    note = str(data.get("note") or "").strip()[:400]
    if not name:
        raise HTTPException(422, "Name ist erforderlich.")
    uid = secrets.token_hex(12) + "@sal-cloud"
    vcard = "\r\n".join(
        [
            "BEGIN:VCARD",
            "VERSION:3.0",
            f"UID:{uid}",
            f"FN:{name}",
            f"N:{name};;;;",
            *( [f"EMAIL;TYPE=INTERNET:{email}"] if email else [] ),
            *( [f"TEL;TYPE=CELL:{phone}"] if phone else [] ),
            *( [f"ORG:{org}"] if org else [] ),
            *( [f"NOTE:{note.replace(chr(10), '\\n')}"] if note else [] ),
            "END:VCARD",
            "",
        ]
    )
    col_url = _ensure_dav_collection(user["username"], "kontakte", "addressbook", "SAL Adressbuch")
    r = httpx.put(
        col_url + urllib.parse.quote(uid) + ".vcf",
        headers=_dav_headers(user["username"], {"Content-Type": "text/vcard; charset=utf-8"}),
        content=vcard.encode("utf-8"),
        timeout=6.0,
    )
    if r.status_code not in (200, 201, 204):
        raise HTTPException(502, f"Kontakt-Speicherung fehlgeschlagen (HTTP {r.status_code}).")
    return JSONResponse({"ok": True, "uid": uid})


@app.delete("/api/contacts")
def api_contacts_delete(request: Request, href: str = "", db: Session = Depends(get_db)):
    user = _require_user(request, db)
    clean_href = "/" + href.lstrip("/")
    if not clean_href.startswith(f"/{user['username']}/"):
        raise HTTPException(403, "Ungültiger Adressbuchpfad.")
    r = httpx.delete(CALENDAR_INTERNAL_URL + clean_href, headers=_dav_headers(user["username"]), timeout=6.0)
    if r.status_code not in (200, 204, 404):
        raise HTTPException(502, f"Löschen fehlgeschlagen (HTTP {r.status_code}).")
    return JSONResponse({"ok": True})


# ---------------- MARKDOWN & FILE DETAILS ----------------

@app.post("/api/files/new-markdown")
async def api_new_markdown(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    raw_name = str(data.get("name") or "").strip() or "Neue Notiz"
    if not raw_name.lower().endswith((".md", ".markdown")):
        raw_name += ".md"
    if not _valid_filename(raw_name):
        raise HTTPException(422, "Ungültiger Dateiname.")
    parent_id = data.get("parent_id")
    if parent_id is not None:
        parent = db.get(CloudItem, int(parent_id))
        if not parent or not parent.is_folder or not _has_access(db, parent, user):
            raise HTTPException(404, "Zielordner nicht gefunden.")
        parent_id = int(parent.id)
    settings = _load_settings(db)
    def_perm = settings.get("sec_default_perm", "private")
    perm = str(data.get("perm_type") or def_perm)
    if perm not in ("private", "public", "group", "user"):
        perm = "private"
    content = str(data.get("content") or f"# {Path(raw_name).stem}\n\n")
    item = CloudItem(
        name=raw_name,
        is_folder=False,
        parent_id=parent_id,
        owner=user.get("owner_key") or user["username"],
        perm_type=perm,
        file_size=0,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    dest = _disk_path(item)
    dest.write_text(content, encoding="utf-8")
    item.file_size = dest.stat().st_size
    db.commit()
    return JSONResponse({"ok": True, "item": _serialize_item(item, user, set(), _base_prefix(request))})


@app.get("/api/files/{item_id}/content")
def api_read_text_content(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(404, "Datei nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt auf dem Datenträger.")
    if p.stat().st_size > 4 * 1024 * 1024:
        raise HTTPException(413, "Datei zu groß für den Text-/Markdown-Editor (max. 4 MB).")
    txt = p.read_text(encoding="utf-8", errors="replace")
    return JSONResponse({"ok": True, "id": int(item.id), "name": item.name, "content": txt})


@app.put("/api/files/{item_id}/content")
async def api_save_text_content(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(403, "Kein Zugriff auf diese Datei.")
    data = await request.json()
    content = str(data.get("content") or "")
    if len(content.encode("utf-8")) > 4 * 1024 * 1024:
        raise HTTPException(413, "Inhalt zu groß (max. 4 MB).")
    p = _disk_path(item)
    p.write_text(content, encoding="utf-8")
    item.file_size = p.stat().st_size
    db.commit()
    return JSONResponse({"ok": True, "file_size": int(item.file_size)})


@app.get("/api/files/{item_id}/details")
def api_file_details(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or not _has_access(db, item, user):
        raise HTTPException(404, "Datei nicht gefunden.")
    prefix = _base_prefix(request)
    fav_ids = {int(r.item_id) for r in db.query(CloudFavorite).filter(CloudFavorite.user_id == int(user["id"])).all()}
    shares = []
    for sh in db.query(CloudShare).filter(CloudShare.item_id == item.id).order_by(CloudShare.created_at.desc()).all():
        meta = _share_meta_get(db, sh.token)
        shares.append({
            "token": sh.token,
            "custom_name": meta.get("custom_name") or "",
            "view_only": bool(sh.view_only),
            "has_password": bool(meta.get("password_hash")),
            "max_downloads": int(meta.get("max_downloads") or 0),
            "downloads_count": int(meta.get("downloads_count") or 0),
            "expires_at": meta.get("expires_at") or "",
            "url": f"{prefix}/s/{sh.token}",
            "created_at": sh.created_at.isoformat() if sh.created_at else "",
        })
    return JSONResponse(
        {
            "item": _serialize_item(item, user, fav_ids, prefix),
            "shares": shares,
            "public_shares_enabled": _load_settings(db).get("sec_public_shares", "true") == "true",
        },
        headers={"Cache-Control": "no-store"},
    )


# ---------------- PROFIL & AVATAR (CLOUD / SSO / STANDARD) ----------------

@app.get("/api/avatar/{user_id}")
def api_user_avatar(user_id: int, db: Session = Depends(get_db)):
    cloud_av = _avatar_path(user_id)
    if cloud_av.is_file():
        return FileResponse(str(cloud_av), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})
    row = db.query(User).filter(User.id == user_id).first()
    if row and row.profile_image:
        img = str(row.profile_image).strip()
        if img.startswith("http://") or img.startswith("https://"):
            return RedirectResponse(img, status_code=302)
        if img.startswith("/"):
            return RedirectResponse(f"{SAL_PUBLIC_URL}{img}", status_code=302)
        return RedirectResponse(f"{SAL_PUBLIC_URL}/uploads/{urllib.parse.quote(img)}", status_code=302)
    # Standard-Profilbild (sauberes SVG mit Initialen)
    label = (row.display_name or row.username) if row else f"U{user_id}"
    initial = html.escape((label.strip()[:1] or "U").upper())
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="#3b82f6"/><stop offset="100%" stop-color="#06b6d4"/>'
        "</linearGradient></defs>"
        '<rect width="96" height="96" rx="48" fill="url(#g)"/>'
        f'<text x="48" y="61" text-anchor="middle" fill="#fff" font-family="Inter,system-ui,sans-serif" font-size="40" font-weight="800">{initial}</text>'
        "</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


SOCIAL_LINK_KEYS = (
    "website",
    "instagram",
    "youtube",
    "tiktok",
    "twitter",
    "facebook",
    "linkedin",
    "github",
    "spotify",
    "discord",
)


def _clean_social_links(raw: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for k in SOCIAL_LINK_KEYS:
        val = str(raw.get(k) or "").strip()[:300]
        if not val:
            continue
        if k == "discord":
            out[k] = val
        else:
            if not val.startswith(("http://", "https://")) and "." in val:
                val = "https://" + val.lstrip("/")
            if val.startswith(("http://", "https://")) or val.startswith("@"):
                out[k] = val
    return out


def _fetch_sal_network_connections(user_id: int) -> Dict[str, Any]:
    """Lädt verknüpfte Kanäle/Profile im SAL-Netzwerk inkl. Verbinden-Links falls noch nicht verbunden."""
    secret = os.getenv("SAL_SESSION_SECRET") or SSO_SECRET
    video_key = (os.getenv("SAL_VIDEO_SSO_SECRET") or secret).strip()
    music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
    music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret).strip()
    social_base = (os.getenv("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
    sso_url = (os.getenv("SAL_SSO_URL") or "https://sso.sal-sys.de").strip().rstrip("/")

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

    platforms = [
        {
            "key": "videos",
            "name": "SAL Videos",
            "icon": "📺",
            "desc": "Videokanäle & Livestreams",
            "connected": len(raw["channels"]) > 0,
            "connect_url": f"{SAL_PUBLIC_URL}/SALVideos/sso/start",
            "manage_url": f"{sso_url}/",
            "items": [
                {
                    "id": str(c.get("id")),
                    "name": str(c.get("title") or c.get("name") or f"Kanal {c.get('id')}").strip(),
                    "handle": str(c.get("name") or "").strip(),
                    "visibility": str(c.get("channel_visibility") or "public"),
                    "url": f"{SAL_PUBLIC_URL}/SALVideos/",
                }
                for c in raw["channels"]
            ],
        },
        {
            "key": "music",
            "name": "SAL Music",
            "icon": "🎵",
            "desc": "Künstlerprofil, Releases & Streams",
            "connected": len(raw["artists"]) > 0,
            "connect_url": f"{SAL_PUBLIC_URL}/SALMUSIC/sso/start",
            "manage_url": f"{sso_url}/",
            "items": [
                {
                    "id": str(a.get("id")),
                    "name": str(a.get("name") or f"Artist {a.get('id')}").strip(),
                    "handle": str(a.get("handle") or "").strip(),
                    "visibility": "public",
                    "url": f"{SAL_PUBLIC_URL}/SALMUSIC/",
                }
                for a in raw["artists"]
            ],
        },
        {
            "key": "social",
            "name": "SAL Social",
            "icon": "📣",
            "desc": "Fanpages, Community & Beiträge",
            "connected": len(raw["fanpages"]) > 0,
            "connect_url": f"{SAL_PUBLIC_URL}/SALSocial/suite/login",
            "manage_url": f"{sso_url}/",
            "items": [
                {
                    "id": str(fp.get("id")),
                    "name": str(fp.get("name") or fp.get("title") or f"Fanpage {fp.get('id')}").strip(),
                    "handle": str(fp.get("slug") or fp.get("handle") or "").strip(),
                    "visibility": "public",
                    "url": f"{SAL_PUBLIC_URL}/SALSocial/",
                }
                for fp in raw["fanpages"]
            ],
        },
    ]
    return {"sso_url": sso_url, "platforms": platforms}


@app.get("/api/profile")
def api_get_profile(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    prof = user.get("active_profile") or {}
    sal_network = _fetch_sal_network_connections(int(user["id"]))

    if prof.get("type") in ("channel", "artist", "fanpage"):
        ptype, pid = prof["type"], str(prof["id"])
        pfile = AVATARS_DIR / f"page_{ptype}_{pid}.img"
        saved_meta_row = db.get(CloudSetting, f"page_profile:{ptype}:{pid}")
        saved_meta = {}
        if saved_meta_row and saved_meta_row.value:
            try:
                saved_meta = json.loads(saved_meta_row.value)
            except Exception:
                pass
        return JSONResponse({
            "profile": {
                "id": pid,
                "type": ptype,
                "icon": prof.get("icon") or "📄",
                "username": prof.get("handle") or f"{ptype}_{pid}",
                "display_name": saved_meta.get("display_name") or prof.get("label") or f"{ptype} {pid}",
                "email": saved_meta.get("email") or "",
                "short_bio": saved_meta.get("short_bio") or prof.get("bio") or "",
                "about_me": saved_meta.get("about_me") or "",
                "my_story": saved_meta.get("my_story") or "",
                "social_links": _clean_social_links(saved_meta.get("social_links")),
                "sso_fallback_used": False,
                "role": {"channel": "SAL Videos Channel", "artist": "SAL Music Artist", "fanpage": "SAL Social Fanpage"}[ptype],
                "department": "",
                "groups": [],
                "has_cloud_avatar": pfile.is_file(),
                "profile_image": "",
                "avatar_url": f"{prefix}/api/avatar/page/{ptype}/{urllib.parse.quote(pid)}",
                "calendar_dav_url": f"{SAL_PUBLIC_URL}/SALCalendar/{urllib.parse.quote(user['username'])}/",
                "sal_network": sal_network,
            }
        }, headers={"Cache-Control": "no-store"})

    row = db.query(User).filter(User.id == int(user["id"])).first()
    ext_row = db.get(CloudSetting, f"user_profile_ext:{int(user['id'])}")
    ext: Dict[str, Any] = {}
    if ext_row and ext_row.value:
        try:
            parsed = json.loads(ext_row.value)
            if isinstance(parsed, dict):
                ext = parsed
        except Exception:
            pass

    sso_display = str(getattr(row, "display_name", "") or "").strip() if row else ""
    sso_email = str(getattr(row, "email", "") or "").strip() if row else ""
    sso_bio = str(getattr(row, "short_bio", "") or "").strip() if row else ""
    sso_about = str(getattr(row, "about_me", "") or "").strip() if row else ""
    sso_story = str(getattr(row, "my_story", "") or "").strip() if row else ""

    cloud_display = str(ext.get("display_name") or "").strip()
    cloud_email = str(ext.get("email") or "").strip()
    cloud_bio = str(ext.get("short_bio") or "").strip()
    cloud_about = str(ext.get("about_me") or "").strip()
    cloud_story = str(ext.get("my_story") or "").strip()

    sso_fallback_used = bool(
        (not cloud_display and sso_display)
        or (not cloud_bio and sso_bio)
        or (not cloud_about and sso_about)
        or (not cloud_story and sso_story)
    )

    user["type"] = "user"
    user["display_name"] = cloud_display or sso_display or user.get("display_name") or ""
    user["email"] = cloud_email or sso_email or user.get("email") or ""
    user["short_bio"] = cloud_bio or sso_bio or user.get("short_bio") or ""
    user["about_me"] = cloud_about or sso_about
    user["my_story"] = cloud_story or sso_story
    user["social_links"] = _clean_social_links(ext.get("social_links"))
    user["sso_fallback_used"] = sso_fallback_used
    user["avatar_url"] = _user_avatar_url(user["id"], prefix)
    user["groups"] = sorted(_user_groups(db, user))
    user["calendar_dav_url"] = f"{SAL_PUBLIC_URL}/SALCalendar/{urllib.parse.quote(user['username'])}/"
    user["sal_network"] = sal_network
    return JSONResponse({"profile": user}, headers={"Cache-Control": "no-store"})


@app.put("/api/profile")
async def api_update_profile(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    prof = user.get("active_profile") or {}
    social_links = _clean_social_links(data.get("social_links"))

    if prof.get("type") in ("channel", "artist", "fanpage"):
        key = f"page_profile:{prof['type']}:{prof['id']}"
        payload = json.dumps({
            "display_name": str(data.get("display_name") or prof.get("label") or "").strip()[:80],
            "email": str(data.get("email") or "").strip()[:320],
            "short_bio": str(data.get("short_bio") or "").strip()[:280],
            "about_me": str(data.get("about_me") or "").strip()[:4000],
            "my_story": str(data.get("my_story") or "").strip()[:8000],
            "social_links": social_links,
        }, ensure_ascii=False)
        row = db.get(CloudSetting, key)
        if row:
            row.value = payload
            row.updated_at = datetime.now()
        else:
            db.add(CloudSetting(key=key, value=payload, updated_at=datetime.now()))
        db.commit()
        return JSONResponse({"ok": True})

    row = db.query(User).filter(User.id == int(user["id"])).first()
    if not row:
        raise HTTPException(404, "Benutzer nicht gefunden.")

    ext_key = f"user_profile_ext:{int(user['id'])}"
    ext_payload = {
        "display_name": str(data.get("display_name") or "").strip()[:80],
        "email": str(data.get("email") or "").strip()[:320],
        "short_bio": str(data.get("short_bio") or "").strip()[:280],
        "about_me": str(data.get("about_me") or "").strip()[:4000],
        "my_story": str(data.get("my_story") or "").strip()[:8000],
        "social_links": social_links,
    }
    ext_row = db.get(CloudSetting, ext_key)
    raw_ext = json.dumps(ext_payload, ensure_ascii=False)
    if ext_row:
        ext_row.value = raw_ext
        ext_row.updated_at = datetime.now()
    else:
        db.add(CloudSetting(key=ext_key, value=raw_ext, updated_at=datetime.now()))

    if "display_name" in data:
        row.display_name = ext_payload["display_name"] or None
    if "email" in data:
        row.email = ext_payload["email"] or None
    if "short_bio" in data:
        row.short_bio = ext_payload["short_bio"] or None
    if "about_me" in data:
        row.about_me = ext_payload["about_me"] or None
    if "my_story" in data:
        row.my_story = ext_payload["my_story"] or None
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/api/profile/sync-sso")
def api_sync_profile_from_sso(request: Request, db: Session = Depends(get_db)):
    """Übernimmt alle Profildaten frisch aus dem SAL SSO Profil (setzt lokale Cloud-Textfelder zurück)."""
    user = _require_user(request, db)
    ext_key = f"user_profile_ext:{int(user['id'])}"
    ext_row = db.get(CloudSetting, ext_key)
    if ext_row and ext_row.value:
        try:
            cur = json.loads(ext_row.value)
        except Exception:
            cur = {}
        # Social-Media-Links behalten, Textfelder wieder aus SSO laden
        kept = {"social_links": _clean_social_links(cur.get("social_links"))}
        ext_row.value = json.dumps(kept, ensure_ascii=False)
        ext_row.updated_at = datetime.now()
        db.commit()
    return JSONResponse({"ok": True})


@app.post("/api/profile/avatar")
async def api_upload_avatar(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    user = _require_user(request, db)
    ctype = (file.content_type or "").lower()
    if not ctype.startswith("image/"):
        raise HTTPException(422, "Bitte eine Bilddatei (JPG, PNG, WebP) auswählen.")
    blob = await file.read()
    if not blob or len(blob) > 8 * 1024 * 1024:
        raise HTTPException(422, "Profilbild darf maximal 8 MB groß sein.")
    prof = user.get("active_profile") or {}
    prefix = _base_prefix(request)
    if prof.get("type") in ("channel", "artist", "fanpage"):
        pfile = AVATARS_DIR / f"page_{prof['type']}_{prof['id']}.img"
        pfile.write_bytes(blob)
        return JSONResponse({"ok": True, "avatar_url": f"{prefix}/api/avatar/page/{prof['type']}/{urllib.parse.quote(str(prof['id']))}?v={int(time.time())}"})
    _avatar_path(int(user["id"])).write_bytes(blob)
    return JSONResponse({"ok": True, "avatar_url": _user_avatar_url(int(user["id"]), prefix) + f"?v={int(time.time())}"})


@app.delete("/api/profile/avatar")
def api_delete_avatar(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prof = user.get("active_profile") or {}
    if prof.get("type") in ("channel", "artist", "fanpage"):
        (AVATARS_DIR / f"page_{prof['type']}_{prof['id']}.img").unlink(missing_ok=True)
        return JSONResponse({"ok": True})
    _avatar_path(int(user["id"])).unlink(missing_ok=True)
    return JSONResponse({"ok": True})


# ---------------- ADMIN: BENUTZER, NACHAHMUNG, MAIL & SICHERHEIT ----------------

@app.get("/api/admin/users")
def api_admin_users(request: Request, db: Session = Depends(get_db)):
    _require_admin(request, db)
    prefix = _base_prefix(request)
    rows = db.query(User).order_by(User.id.asc()).all()
    out = []
    for r in rows:
        out.append(
            {
                "id": int(r.id),
                "username": str(r.username),
                "display_name": str(r.display_name or ""),
                "email": str(r.email or ""),
                "role": str(r.role or "user"),
                "department": str(r.department or ""),
                "allowed_groups": str(r.allowed_groups or ""),
                "avatar_url": _user_avatar_url(int(r.id), prefix),
            }
        )
    return JSONResponse({"users": out}, headers={"Cache-Control": "no-store"})


@app.put("/api/admin/users/{user_id}")
async def api_admin_update_user(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    row = db.query(User).filter(User.id == user_id).first()
    if not row:
        raise HTTPException(404, "Benutzer nicht gefunden.")
    data = await request.json()
    if "role" in data and str(data["role"]) in ("admin", "edit", "user", "viewer"):
        row.role = str(data["role"])
    if "department" in data:
        row.department = str(data.get("department") or "").strip()[:120]
    if "allowed_groups" in data:
        row.allowed_groups = str(data.get("allowed_groups") or "").strip()[:300]
    if "display_name" in data:
        row.display_name = str(data.get("display_name") or "").strip()[:80] or None
    if "email" in data:
        row.email = str(data.get("email") or "").strip()[:320] or None
    db.commit()
    _log_audit(db, admin["username"], "user_update", row.username, f"Rolle={row.role}, Gruppen={row.allowed_groups}")
    return JSONResponse({"ok": True})


@app.post("/api/admin/impersonate/{user_id}")
def api_admin_impersonate(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    if _load_settings(db).get("sec_allow_impersonation", "true") != "true":
        raise HTTPException(403, "Benutzer-Nachahmung ist in den Sicherheitseinstellungen deaktiviert.")
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(404, "Zielbenutzer nicht gefunden.")
    if int(target.id) == int(admin["id"]):
        request.session.pop("impersonate_user", None)
        return JSONResponse({"ok": True})
    request.session["impersonate_user"] = {"id": int(target.id), "username": str(target.username), "role": str(target.role or "user")}
    _log_audit(db, admin["username"], "impersonate_start", str(target.username), f"Admin {admin['username']} ahmt {target.username} nach")
    return JSONResponse({"ok": True, "target": str(target.username)})


@app.post("/api/admin/impersonate/stop")
def api_admin_impersonate_stop(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    prev = request.session.pop("impersonate_user", None)
    if isinstance(prev, dict) and prev.get("username"):
        _log_audit(db, admin["username"], "impersonate_stop", str(prev["username"]), "Nachahmung beendet")
    return JSONResponse({"ok": True})


@app.get("/api/admin/settings")
def api_admin_get_settings(request: Request, db: Session = Depends(get_db)):
    _require_admin(request, db)
    cfg = _load_settings(db)
    safe = dict(cfg)
    safe["smtp_password_set"] = bool(cfg.get("smtp_password"))
    safe["smtp_password"] = ""
    return JSONResponse({"settings": safe}, headers={"Cache-Control": "no-store"})


@app.put("/api/admin/settings")
async def api_admin_save_settings(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    data = await request.json()
    changed = []
    for k in DEFAULT_CLOUD_SETTINGS:
        if k not in data:
            continue
        val = str(data.get(k) if data.get(k) is not None else "").strip()
        if k == "smtp_password" and not val:
            continue  # bestehendes Passwort behalten
        row = db.get(CloudSetting, k)
        if row:
            row.value = val
            row.updated_at = datetime.now()
        else:
            db.add(CloudSetting(key=k, value=val, updated_at=datetime.now()))
        changed.append(k)
    db.commit()
    if changed:
        _log_audit(db, admin["username"], "settings_update", ",".join(changed), "Admin-Einstellungen gespeichert")
    return JSONResponse({"ok": True, "site": _public_site_config(db, _base_prefix(request))})


@app.get("/api/site-config")
def api_site_config(request: Request, db: Session = Depends(get_db)):
    return JSONResponse({"site": _public_site_config(db, _base_prefix(request))}, headers={"Cache-Control": "no-store"})


@app.get("/api/site-logo")
def api_get_site_logo():
    if not SITE_LOGO_PATH.is_file():
        raise HTTPException(404, "Kein Logo hinterlegt.")
    mime = "image/png"
    if SITE_LOGO_META.is_file():
        try:
            mime = SITE_LOGO_META.read_text(encoding="utf-8").strip() or "image/png"
        except Exception:
            pass
    return FileResponse(str(SITE_LOGO_PATH), media_type=mime, headers={"Cache-Control": "public, max-age=300"})


@app.post("/api/admin/logo")
async def api_admin_upload_logo(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    allowed = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml"}
    ctype = (file.content_type or "").split(";")[0].strip().lower()
    if ctype not in allowed:
        raise HTTPException(422, "Nur Bildformate (PNG, JPG, WEBP, GIF, SVG) sind erlaubt.")
    blob = await file.read()
    if len(blob) > 4 * 1024 * 1024:
        raise HTTPException(413, "Logo darf maximal 4 MB groß sein.")
    SITE_LOGO_PATH.write_bytes(blob)
    SITE_LOGO_META.write_text(ctype, encoding="utf-8")
    _log_audit(db, admin["username"], "logo_update", "site-logo", "Plattform-Logo aktualisiert")
    return JSONResponse({"ok": True, "site": _public_site_config(db, _base_prefix(request))})


@app.delete("/api/admin/logo")
def api_admin_delete_logo(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    SITE_LOGO_PATH.unlink(missing_ok=True)
    SITE_LOGO_META.unlink(missing_ok=True)
    _log_audit(db, admin["username"], "logo_delete", "site-logo", "Plattform-Logo entfernt")
    return JSONResponse({"ok": True, "site": _public_site_config(db, _base_prefix(request))})


@app.get("/api/roadmap")
def api_get_roadmap(db: Session = Depends(get_db)):
    items = _load_roadmap_items(db)
    return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})


@app.post("/api/admin/roadmap")
async def api_admin_create_roadmap(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    data = await request.json()
    version = str(data.get("version") or "v1.0").strip()[:32]
    title = str(data.get("title") or "").strip()[:160]
    description = str(data.get("description") or "").strip()[:1000]
    progress = max(0, min(100, int(data.get("progress") or 0)))
    if not title:
        raise HTTPException(422, "Bitte einen Titel für den Roadmap-Eintrag angeben.")
    items = _load_roadmap_items(db)
    next_id = max([int(x.get("id") or 0) for x in items] + [0]) + 1
    entry = {"id": next_id, "version": version, "title": title, "description": description, "progress": progress}
    items.append(entry)
    _save_roadmap_items(db, items)
    _log_audit(db, admin["username"], "roadmap_create", title, f"{version} ({progress}%)")
    return JSONResponse({"ok": True, "item": entry, "items": items})


@app.put("/api/admin/roadmap/{item_id}")
async def api_admin_update_roadmap(item_id: int, request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    data = await request.json()
    items = _load_roadmap_items(db)
    target = next((x for x in items if int(x.get("id") or 0) == item_id), None)
    if not target:
        raise HTTPException(404, "Roadmap-Eintrag nicht gefunden.")
    if "version" in data:
        target["version"] = str(data.get("version") or "").strip()[:32] or target["version"]
    if "title" in data:
        t = str(data.get("title") or "").strip()[:160]
        if not t:
            raise HTTPException(422, "Titel darf nicht leer sein.")
        target["title"] = t
    if "description" in data:
        target["description"] = str(data.get("description") or "").strip()[:1000]
    if "progress" in data:
        target["progress"] = max(0, min(100, int(data.get("progress") or 0)))
    _save_roadmap_items(db, items)
    _log_audit(db, admin["username"], "roadmap_update", target["title"], f"{target['version']} ({target['progress']}%)")
    return JSONResponse({"ok": True, "item": target, "items": items})


@app.delete("/api/admin/roadmap/{item_id}")
def api_admin_delete_roadmap(item_id: int, request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    items = _load_roadmap_items(db)
    new_items = [x for x in items if int(x.get("id") or 0) != item_id]
    if len(new_items) == len(items):
        raise HTTPException(404, "Roadmap-Eintrag nicht gefunden.")
    _save_roadmap_items(db, new_items)
    _log_audit(db, admin["username"], "roadmap_delete", str(item_id), "Roadmap-Eintrag gelöscht")
    return JSONResponse({"ok": True, "items": new_items})


@app.get("/api/changelog")
def api_get_changelog(db: Session = Depends(get_db)):
    cfg = _load_settings(db)
    return JSONResponse(
        {
            "title": cfg.get("footer_changelog_label") or "Changelog",
            "site_title": cfg.get("site_title") or "SAL Cloud",
            "content": cfg.get("changelog_text") or "",
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/admin/mail/test")
async def api_admin_mail_test(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    data = await request.json()
    to_addr = str(data.get("to") or admin.get("email") or "").strip()
    if not to_addr or "@" not in to_addr:
        raise HTTPException(422, "Bitte eine gültige Empfänger-E-Mail-Adresse angeben.")
    cfg = _load_settings(db)
    host = cfg.get("smtp_host", "").strip()
    if not host:
        raise HTTPException(422, "Bitte zuerst einen SMTP-Host speichern.")
    port = int(cfg.get("smtp_port") or 587)
    sec = cfg.get("smtp_security", "starttls").lower()
    from_addr = cfg.get("smtp_from") or cfg.get("smtp_username") or f"cloud@{host}"
    msg = EmailMessage()
    msg["Subject"] = "SAL Cloud – Test-E-Mail"
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(f"Hallo {admin['username']},\n\ndies ist eine Test-E-Mail aus den SAL Cloud Mail-Einstellungen.\n")
    try:
        if sec == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=10, context=ssl.create_default_context()) as srv:
                if cfg.get("smtp_username"):
                    srv.login(cfg["smtp_username"], cfg.get("smtp_password", ""))
                srv.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as srv:
                if sec == "starttls":
                    srv.starttls(context=ssl.create_default_context())
                if cfg.get("smtp_username"):
                    srv.login(cfg["smtp_username"], cfg.get("smtp_password", ""))
                srv.send_message(msg)
    except Exception as exc:
        raise HTTPException(502, f"SMTP-Versand fehlgeschlagen: {exc}")
    _log_audit(db, admin["username"], "mail_test", to_addr, f"Test-E-Mail über {host}:{port} gesendet")
    return JSONResponse({"ok": True})


@app.get("/api/admin/audit")
def api_admin_audit(request: Request, db: Session = Depends(get_db)):
    _require_admin(request, db)
    rows = db.query(CloudAuditLog).order_by(CloudAuditLog.id.desc()).limit(60).all()
    return JSONResponse(
        {
            "logs": [
                {
                    "id": int(r.id),
                    "actor": r.actor,
                    "action": r.action,
                    "target": r.target,
                    "detail": r.detail,
                    "created_at": r.created_at.isoformat() if r.created_at else "",
                }
                for r in rows
            ]
        }
    )


# ---------------- VERSTECKTE PLATTFORM-ORDNER (.SAL Pictures, .SAL Videos, .SAL Music) ----------------

PICTURES_DIR = Path(os.getenv("SAL_PICTURES_DIR", "/app/pictures_files"))
SAL_VIDEOS_DIR = Path(os.getenv("SAL_VIDEOS_DIR", "/sal-videos-data/videos"))
SAL_VIDEO_DATABASE_URL = os.getenv("SAL_VIDEO_DATABASE_URL", "").strip()
SAL_MUSIC_API_URL = os.getenv("SAL_MUSIC_API_URL", "http://sal-music:8000").strip().rstrip("/")

_video_engine = create_engine(SAL_VIDEO_DATABASE_URL, pool_pre_ping=True) if SAL_VIDEO_DATABASE_URL else None


@app.get("/api/platform-folder")
def api_platform_folder(
    request: Request,
    root: str = "",
    path: str = "",
    q: str = "",
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    clean_root = root.strip()
    parts = [p for p in path.strip("/").split("/") if p and p not in (".", "..")]

    if clean_root == ".SAL Pictures":
        owner_clause = "" if user.get("role") == "admin" else "WHERE owner = :owner"
        params: Dict[str, Any] = {"owner": user["username"]}
        items: List[Dict[str, Any]] = []
        try:
            if len(parts) == 0:
                rows = db.execute(
                    text(f"SELECT year, COUNT(*) AS cnt FROM pictures_media {owner_clause} GROUP BY year ORDER BY year DESC"),
                    params,
                ).fetchall()
                for r in rows:
                    y = f"{int(r[0]):04d}"
                    items.append({
                        "virtual": True, "root": ".SAL Pictures", "vpath": y,
                        "name": y, "is_folder": True, "kind": "folder",
                        "file_size": 0, "meta_label": f"{int(r[1])} Medien",
                    })
            elif len(parts) == 1 and parts[0].isdigit():
                params["y"] = int(parts[0])
                w = ("AND " if owner_clause else "WHERE ") + "year = :y"
                rows = db.execute(
                    text(f"SELECT month, COUNT(*) AS cnt FROM pictures_media {owner_clause} {w} GROUP BY month ORDER BY month DESC"),
                    params,
                ).fetchall()
                for r in rows:
                    m = f"{int(r[0]):02d}"
                    items.append({
                        "virtual": True, "root": ".SAL Pictures", "vpath": f"{parts[0]}/{m}",
                        "name": m, "is_folder": True, "kind": "folder",
                        "file_size": 0, "meta_label": f"{int(r[1])} Medien",
                    })
            elif len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                params["y"], params["m"] = int(parts[0]), int(parts[1])
                w = ("AND " if owner_clause else "WHERE ") + "year = :y AND month = :m"
                rows = db.execute(
                    text(f"SELECT day, COUNT(*) AS cnt FROM pictures_media {owner_clause} {w} GROUP BY day ORDER BY day DESC"),
                    params,
                ).fetchall()
                for r in rows:
                    d = f"{int(r[0]):02d}"
                    items.append({
                        "virtual": True, "root": ".SAL Pictures", "vpath": f"{parts[0]}/{parts[1]}/{d}",
                        "name": d, "is_folder": True, "kind": "folder",
                        "file_size": 0, "meta_label": f"{int(r[1])} Medien",
                    })
            elif len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
                params["y"], params["m"], params["d"] = int(parts[0]), int(parts[1]), int(parts[2])
                w = ("AND " if owner_clause else "WHERE ") + "year = :y AND month = :m AND day = :d"
                rows = db.execute(
                    text(
                        f"SELECT id, filename, media_type, file_size, owner, taken_at, caption FROM pictures_media "
                        f"{owner_clause} {w} ORDER BY taken_at DESC, id DESC"
                    ),
                    params,
                ).fetchall()
                for r in rows:
                    mid = int(r[0])
                    mtype = str(r[2] or "image")
                    items.append({
                        "virtual": True, "platform": "pictures", "id": mid,
                        "name": str(r[1]), "is_folder": False,
                        "kind": "video" if mtype == "video" else "image",
                        "file_size": int(r[3] or 0), "owner": str(r[4] or ""),
                        "caption": str(r[6] or ""),
                        "can_manage": True,
                        "preview_url": f"{prefix}/api/platform/pictures/{mid}/file",
                        "download_url": f"{prefix}/api/platform/pictures/{mid}/file?download=1",
                    })
        except Exception as exc:
            return JSONResponse({"items": [], "root": clean_root, "parts": parts, "error": f"SAL Pictures noch nicht initialisiert: {exc}"})
        return JSONResponse({"items": items, "root": clean_root, "parts": parts})

    if clean_root == ".SAL Videos":
        if not _video_engine:
            return JSONResponse({"items": [], "root": clean_root, "parts": [], "error": "SAL Videos Datenbank ist nicht verbunden."})
        items = []
        try:
            with _video_engine.connect() as vconn:
                if user.get("role") == "admin":
                    rows = vconn.execute(
                        text(
                            "SELECT v.id, v.title, COALESCE(v.description,''), v.filename, COALESCE(v.visibility,'private'), "
                            "COALESCE(c.title,''), COALESCE(u.username,'') "
                            "FROM videos v JOIN channels c ON c.id=v.channel_id LEFT JOIN users u ON u.id=c.user_id "
                            "ORDER BY v.created_at DESC LIMIT 250"
                        )
                    ).fetchall()
                else:
                    rows = vconn.execute(
                        text(
                            "SELECT v.id, v.title, COALESCE(v.description,''), v.filename, COALESCE(v.visibility,'private'), "
                            "COALESCE(c.title,''), COALESCE(u.username,'') "
                            "FROM videos v JOIN channels c ON c.id=v.channel_id JOIN users u ON u.id=c.user_id "
                            "WHERE lower(u.username) = lower(:uname) "
                            "ORDER BY v.created_at DESC LIMIT 250"
                        ),
                        {"uname": user["username"]},
                    ).fetchall()
            ql = (q or "").strip().lower()
            for r in rows:
                vid, title, desc, fname, vis, ch_title, owner_u = str(r[0]), str(r[1]), str(r[2]), str(r[3] or ""), str(r[4]), str(r[5]), str(r[6])
                if ql and ql not in f"{title} {ch_title} {desc}".lower():
                    continue
                fp = SAL_VIDEOS_DIR / fname if fname else None
                fsize = fp.stat().st_size if (fp and fp.is_file()) else 0
                items.append({
                    "virtual": True, "platform": "videos", "id": vid,
                    "name": title, "description": desc, "visibility": vis,
                    "channel": ch_title, "owner": owner_u,
                    "is_folder": False, "kind": "video", "file_size": fsize,
                    "can_manage": True,
                    "preview_url": f"{prefix}/api/platform/videos/{urllib.parse.quote(vid)}/file",
                    "download_url": f"{prefix}/api/platform/videos/{urllib.parse.quote(vid)}/file?download=1",
                })
        except Exception as exc:
            return JSONResponse({"items": [], "root": clean_root, "parts": [], "error": f"SAL Videos nicht lesbar: {exc}"})
        return JSONResponse({"items": items, "root": clean_root, "parts": []})

    if clean_root == ".SAL Music":
        items = []
        try:
            search_term = (q or "").strip() or "a"
            r = httpx.get(f"{SAL_MUSIC_API_URL}/api/search/studio-tracks", params={"q": search_term}, timeout=6.0)
            if r.status_code == 200:
                for t in (r.json() or [])[:120]:
                    tid = t.get("id")
                    artist = str(t.get("artist") or "SAL Music")
                    title = str(t.get("title") or f"Track {tid}")
                    items.append({
                        "virtual": True, "platform": "music", "id": tid,
                        "name": f"{artist} – {title}",
                        "artist": artist, "title": title,
                        "is_folder": False, "kind": "audio", "file_size": 0,
                        "owner": artist, "can_manage": False,
                        "preview_url": f"/SALMUSIC/stream/public/{tid}",
                        "download_url": f"/SALMUSIC/stream/public/{tid}",
                    })
        except Exception as exc:
            return JSONResponse({"items": [], "root": clean_root, "parts": [], "error": f"SAL Music nicht erreichbar: {exc}"})
        return JSONResponse({"items": items, "root": clean_root, "parts": []})

    raise HTTPException(404, "Unbekannter Plattform-Ordner.")


@app.get("/api/platform/pictures/{media_id}/file")
def api_platform_picture_file(media_id: int, request: Request, download: int = 0, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.execute(
        text("SELECT owner, filename, rel_path, mime_type FROM pictures_media WHERE id = :id"),
        {"id": media_id},
    ).fetchone()
    if not row or (user.get("role") != "admin" and str(row[0]) != user["username"]):
        raise HTTPException(404, "Bild/Video nicht gefunden.")
    p = PICTURES_DIR / str(row[2])
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt auf dem Datenträger.")
    if download:
        return FileResponse(str(p), filename=str(row[1]))
    return FileResponse(str(p), media_type=str(row[3] or "application/octet-stream"))


@app.patch("/api/platform/pictures/{media_id}")
async def api_platform_picture_rename(media_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.execute(
        text("SELECT owner, filename, rel_path FROM pictures_media WHERE id = :id"),
        {"id": media_id},
    ).fetchone()
    if not row or (user.get("role") != "admin" and str(row[0]) != user["username"]):
        raise HTTPException(403, "Keine Berechtigung.")
    data = await request.json()
    new_name = str(data.get("name") or "").strip()
    if not _valid_filename(new_name):
        raise HTTPException(422, "Ungültiger Dateiname.")
    old_rel = Path(str(row[2]))
    new_rel = (old_rel.parent / new_name).as_posix()
    old_p, new_p = PICTURES_DIR / old_rel, PICTURES_DIR / new_rel
    if old_p.is_file() and not new_p.exists():
        old_p.rename(new_p)
        db.execute(
            text("UPDATE pictures_media SET filename = :fn, rel_path = :rp WHERE id = :id"),
            {"fn": new_name, "rp": new_rel, "id": media_id},
        )
        db.commit()
    return JSONResponse({"ok": True})


@app.delete("/api/platform/pictures/{media_id}")
def api_platform_picture_delete(media_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.execute(
        text("SELECT owner, rel_path FROM pictures_media WHERE id = :id"),
        {"id": media_id},
    ).fetchone()
    if not row or (user.get("role") != "admin" and str(row[0]) != user["username"]):
        raise HTTPException(403, "Keine Berechtigung.")
    (PICTURES_DIR / str(row[1])).unlink(missing_ok=True)
    db.execute(text("DELETE FROM pictures_media WHERE id = :id"), {"id": media_id})
    db.commit()
    return JSONResponse({"ok": True})


@app.get("/api/platform/videos/{video_id}/file")
def api_platform_video_file(video_id: str, request: Request, download: int = 0, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    if not _video_engine:
        raise HTTPException(503, "SAL Videos nicht verbunden.")
    with _video_engine.connect() as vconn:
        row = vconn.execute(
            text("SELECT v.filename, v.title, COALESCE(u.username,'') FROM videos v JOIN channels c ON c.id=v.channel_id LEFT JOIN users u ON u.id=c.user_id WHERE v.id=:vid"),
            {"vid": video_id},
        ).fetchone()
    if not row or (user.get("role") != "admin" and str(row[2]).lower() != user["username"].lower()):
        raise HTTPException(404, "Video nicht gefunden.")
    p = SAL_VIDEOS_DIR / str(row[0] or "")
    if not p.is_file():
        raise HTTPException(404, "Videodatei fehlt.")
    if download:
        ext = p.suffix or ".mp4"
        return FileResponse(str(p), filename=f"{row[1]}{ext}")
    return FileResponse(str(p), media_type=MEDIA_TYPES.get(p.suffix.lower(), "video/mp4"))


@app.patch("/api/platform/videos/{video_id}")
async def api_platform_video_edit(video_id: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    if not _video_engine:
        raise HTTPException(503, "SAL Videos nicht verbunden.")
    data = await request.json()
    with _video_engine.begin() as vconn:
        row = vconn.execute(
            text("SELECT v.id, COALESCE(u.username,'') FROM videos v JOIN channels c ON c.id=v.channel_id LEFT JOIN users u ON u.id=c.user_id WHERE v.id=:vid"),
            {"vid": video_id},
        ).fetchone()
        if not row or (user.get("role") != "admin" and str(row[1]).lower() != user["username"].lower()):
            raise HTTPException(403, "Keine Berechtigung.")
        title = str(data.get("title") or "").strip()[:120]
        desc = str(data.get("description") or "").strip()[:5000]
        vis = str(data.get("visibility") or "private")
        if vis not in ("private", "public"):
            vis = "private"
        if title:
            vconn.execute(
                text("UPDATE videos SET title=:t, description=:d, visibility=:v WHERE id=:vid"),
                {"t": title, "d": desc, "v": vis, "vid": video_id},
            )
    return JSONResponse({"ok": True})


@app.delete("/api/platform/videos/{video_id}")
def api_platform_video_delete(video_id: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    if not _video_engine:
        raise HTTPException(503, "SAL Videos nicht verbunden.")
    with _video_engine.begin() as vconn:
        row = vconn.execute(
            text("SELECT v.filename, COALESCE(u.username,'') FROM videos v JOIN channels c ON c.id=v.channel_id LEFT JOIN users u ON u.id=c.user_id WHERE v.id=:vid"),
            {"vid": video_id},
        ).fetchone()
        if not row or (user.get("role") != "admin" and str(row[1]).lower() != user["username"].lower()):
            raise HTTPException(403, "Keine Berechtigung.")
        if row[0]:
            (SAL_VIDEOS_DIR / str(row[0])).unlink(missing_ok=True)
        vconn.execute(text("DELETE FROM videos WHERE id=:vid"), {"vid": video_id})
    return JSONResponse({"ok": True})


# ---------------- BACKEND-SYNCHRONISIERTE NOTIZEN & AUFGABEN ----------------

AGENCY_UPLOADS_DIR = Path(os.getenv("SAL_AGENCY_UPLOADS_DIR", "/app/agency_uploads"))


def _notes_user_dir(user_id: int) -> Path:
    d = AGENCY_UPLOADS_DIR / "private-cloud" / str(int(user_id))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _notes_root(db: Session, user_id: int) -> PersonalCloudItem:
    root = (
        db.query(PersonalCloudItem)
        .filter_by(owner_id=int(user_id), parent_id=None, name=".Notizen", is_folder=1)
        .order_by(PersonalCloudItem.id)
        .first()
    )
    if not root:
        root = PersonalCloudItem(owner_id=int(user_id), parent_id=None, name=".Notizen", is_folder=1)
        db.add(root)
        db.commit()
        db.refresh(root)
    return root


def _clean_note_name(raw: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", (raw or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:190]


@app.get("/api/notes")
def api_notes_list(request: Request, category: str = "all", q: str = "", db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    root = _notes_root(db, uid)
    cats = (
        db.query(PersonalCloudItem)
        .filter_by(owner_id=uid, parent_id=root.id, is_folder=1)
        .order_by(PersonalCloudItem.name.asc())
        .all()
    )
    cat_map = {c.id: c.name for c in cats}
    if category == "none":
        parent_ids = [root.id]
    elif category.isdigit() and int(category) in cat_map:
        parent_ids = [int(category)]
    else:
        parent_ids = [root.id] + list(cat_map.keys())

    rows = (
        db.query(PersonalCloudItem)
        .filter(
            PersonalCloudItem.owner_id == uid,
            PersonalCloudItem.parent_id.in_(parent_ids),
            PersonalCloudItem.is_folder == 0,
        )
        .order_by(PersonalCloudItem.id.desc())
        .all()
    )
    q_low = (q or "").strip().lower()
    notes = []
    udir = _notes_user_dir(uid)
    for r in rows:
        if not r.name.lower().endswith(".md"):
            continue
        title = r.name[:-3]
        preview = ""
        if r.storage_key:
            p = udir / r.storage_key
            if p.is_file():
                try:
                    preview = p.read_text(encoding="utf-8", errors="replace")[:180].replace("\n", " ").strip()
                except OSError:
                    pass
        if q_low and q_low not in title.lower() and q_low not in preview.lower():
            continue
        notes.append({
            "id": int(r.id),
            "title": title,
            "filename": r.name,
            "category_id": None if r.parent_id == root.id else int(r.parent_id),
            "category_name": cat_map.get(r.parent_id, "Ohne Kategorie"),
            "size": int(r.size or 0),
            "preview": preview,
        })
    return JSONResponse({
        "categories": [{"id": int(c.id), "name": c.name} for c in cats],
        "notes": notes,
    }, headers={"Cache-Control": "no-store"})


@app.post("/api/notes/categories")
async def api_notes_create_category(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    data = await request.json()
    name = _clean_note_name(str(data.get("name") or ""))[:100]
    if not name or name.startswith("."):
        raise HTTPException(422, "Bitte einen gültigen Kategorienamen eingeben.")
    root = _notes_root(db, uid)
    exists = db.query(PersonalCloudItem).filter_by(owner_id=uid, parent_id=root.id, name=name, is_folder=1).first()
    if exists:
        raise HTTPException(409, "Diese Kategorie existiert bereits.")
    row = PersonalCloudItem(owner_id=uid, parent_id=root.id, name=name, is_folder=1)
    db.add(row)
    db.commit()
    db.refresh(row)
    return JSONResponse({"ok": True, "category": {"id": int(row.id), "name": row.name}})


@app.post("/api/notes")
async def api_notes_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    data = await request.json()
    title = _clean_note_name(str(data.get("title") or ""))
    if not title:
        raise HTTPException(422, "Bitte einen Notiz-Titel eingeben.")
    content = str(data.get("content") or "")
    cat_id = data.get("category_id")
    root = _notes_root(db, uid)
    parent_id = root.id
    if cat_id is not None and str(cat_id).isdigit():
        folder = db.get(PersonalCloudItem, int(cat_id))
        if not folder or folder.owner_id != uid or not folder.is_folder or folder.parent_id != root.id:
            raise HTTPException(404, "Kategorie nicht gefunden.")
        parent_id = folder.id
    fname = title if title.lower().endswith(".md") else (title + ".md")
    if db.query(PersonalCloudItem).filter_by(owner_id=uid, parent_id=parent_id, name=fname).first():
        raise HTTPException(409, "Eine Notiz mit diesem Namen existiert bereits in dieser Kategorie.")
    udir = _notes_user_dir(uid)
    key = secrets.token_hex(32)
    raw = content.encode("utf-8")
    (udir / key).write_bytes(raw)
    row = PersonalCloudItem(owner_id=uid, parent_id=parent_id, name=fname, is_folder=0, storage_key=key, size=len(raw))
    db.add(row)
    db.commit()
    db.refresh(row)
    return JSONResponse({"ok": True, "note": {"id": int(row.id), "title": row.name[:-3], "content": content}})


@app.get("/api/notes/{note_id}")
def api_notes_get(note_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    row = db.get(PersonalCloudItem, note_id)
    if not row or row.owner_id != uid or row.is_folder:
        raise HTTPException(404, "Notiz nicht gefunden.")
    content = ""
    if row.storage_key:
        p = _notes_user_dir(uid) / row.storage_key
        if p.is_file():
            content = p.read_text(encoding="utf-8", errors="replace")
    root = _notes_root(db, uid)
    return JSONResponse({
        "note": {
            "id": int(row.id),
            "title": row.name[:-3] if row.name.lower().endswith(".md") else row.name,
            "category_id": None if row.parent_id == root.id else int(row.parent_id),
            "content": content,
        }
    }, headers={"Cache-Control": "no-store"})


@app.put("/api/notes/{note_id}")
async def api_notes_update(note_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    row = db.get(PersonalCloudItem, note_id)
    if not row or row.owner_id != uid or row.is_folder:
        raise HTTPException(404, "Notiz nicht gefunden.")
    data = await request.json()
    if "title" in data:
        clean = _clean_note_name(str(data.get("title") or ""))
        if clean:
            row.name = clean if clean.lower().endswith(".md") else (clean + ".md")
    if "category_id" in data:
        root = _notes_root(db, uid)
        cid = data.get("category_id")
        if cid is None or cid == "":
            row.parent_id = root.id
        elif str(cid).isdigit():
            folder = db.get(PersonalCloudItem, int(cid))
            if folder and folder.owner_id == uid and folder.is_folder and folder.parent_id == root.id:
                row.parent_id = folder.id
    if "content" in data:
        raw = str(data.get("content") or "").encode("utf-8")
        udir = _notes_user_dir(uid)
        if not row.storage_key:
            row.storage_key = secrets.token_hex(32)
        (udir / row.storage_key).write_bytes(raw)
        row.size = len(raw)
    db.commit()
    return JSONResponse({"ok": True})


@app.delete("/api/notes/{note_id}")
def api_notes_delete(note_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    row = db.get(PersonalCloudItem, note_id)
    if not row or row.owner_id != uid or row.is_folder:
        raise HTTPException(404, "Notiz nicht gefunden.")
    if row.storage_key:
        (_notes_user_dir(uid) / row.storage_key).unlink(missing_ok=True)
    db.delete(row)
    db.commit()
    return JSONResponse({"ok": True})


# ---------------- AUFGABEN (user_tasks + personal_task_lists) ----------------

@app.get("/api/tasks")
def api_tasks_list(request: Request, list_id: str = "", status: str = "all", q: str = "", db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uname = user["username"]
    lists = (
        db.query(PersonalTaskList)
        .filter(PersonalTaskList.owner_username == uname)
        .order_by(PersonalTaskList.name.asc())
        .all()
    )
    list_map = {l.id: l.name for l in lists}

    qry = db.query(UserTask).filter(UserTask.assigned_to == uname)
    if list_id == "none":
        qry = qry.filter(UserTask.list_id.is_(None))
    elif list_id.isdigit():
        qry = qry.filter(UserTask.list_id == int(list_id))
    if status == "open":
        qry = qry.filter(UserTask.is_done == False)  # noqa: E712
    elif status == "done":
        qry = qry.filter(UserTask.is_done == True)  # noqa: E712
    if q.strip():
        qry = qry.filter(UserTask.title.ilike(f"%{q.strip()}%"))

    rows = qry.order_by(UserTask.is_done.asc(), UserTask.due_at.asc().nullslast(), UserTask.id.desc()).limit(500).all()
    tasks = [
        {
            "id": int(t.id),
            "title": t.title or "",
            "list_id": int(t.list_id) if t.list_id is not None else None,
            "list_name": list_map.get(t.list_id, "Allgemein"),
            "due_at": t.due_at.isoformat(timespec="minutes") if t.due_at else "",
            "is_done": bool(t.is_done),
            "created_by": t.created_by or uname,
            "created_at": t.created_at.isoformat() if t.created_at else "",
            "completed_at": t.completed_at.isoformat() if t.completed_at else "",
        }
        for t in rows
    ]
    return JSONResponse({
        "lists": [{"id": int(l.id), "name": l.name} for l in lists],
        "tasks": tasks,
    }, headers={"Cache-Control": "no-store"})


@app.post("/api/tasks/lists")
async def api_tasks_create_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    name = str(data.get("name") or "").strip()[:120]
    if not name:
        raise HTTPException(422, "Bitte einen Listennamen eingeben.")
    row = PersonalTaskList(owner_username=user["username"], name=name, created_at=datetime.now())
    db.add(row)
    db.commit()
    db.refresh(row)
    return JSONResponse({"ok": True, "list": {"id": int(row.id), "name": row.name}})


@app.delete("/api/tasks/lists/{list_id}")
def api_tasks_delete_list(list_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.get(PersonalTaskList, list_id)
    if not row or row.owner_username != user["username"]:
        raise HTTPException(404, "Liste nicht gefunden.")
    db.query(UserTask).filter(UserTask.assigned_to == user["username"], UserTask.list_id == list_id).update({"list_id": None})
    db.delete(row)
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/api/tasks")
async def api_tasks_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    title = str(data.get("title") or "").strip()[:500]
    if not title:
        raise HTTPException(422, "Bitte einen Aufgabentitel eingeben.")
    lid = data.get("list_id")
    list_id_val = int(lid) if (lid is not None and str(lid).isdigit()) else None
    due_val = None
    raw_due = str(data.get("due_at") or "").strip()
    if raw_due:
        try:
            due_val = datetime.fromisoformat(raw_due)
        except ValueError:
            raise HTTPException(422, "Ungültiges Fälligkeitsdatum.")
    t = UserTask(
        assigned_to=user["username"],
        title=title,
        list_id=list_id_val,
        due_at=due_val,
        is_done=False,
        created_by=user["username"],
        created_at=datetime.now(),
    )
    db.add(t)
    db.commit()
    db.refresh(t)
    return JSONResponse({"ok": True, "task_id": int(t.id)})


@app.patch("/api/tasks/{task_id}")
async def api_tasks_update(task_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    t = db.get(UserTask, task_id)
    if not t or (t.assigned_to != user["username"] and user.get("role") != "admin"):
        raise HTTPException(404, "Aufgabe nicht gefunden.")
    data = await request.json()
    if "is_done" in data:
        t.is_done = bool(data.get("is_done"))
        t.completed_at = datetime.now() if t.is_done else None
    if "title" in data and str(data.get("title") or "").strip():
        t.title = str(data.get("title")).strip()[:500]
    if "list_id" in data:
        lid = data.get("list_id")
        t.list_id = int(lid) if (lid is not None and str(lid).isdigit()) else None
    if "due_at" in data:
        raw_due = str(data.get("due_at") or "").strip()
        if not raw_due:
            t.due_at = None
        else:
            try:
                t.due_at = datetime.fromisoformat(raw_due)
            except ValueError:
                raise HTTPException(422, "Ungültiges Fälligkeitsdatum.")
    db.commit()
    return JSONResponse({"ok": True})


@app.delete("/api/tasks/{task_id}")
def api_tasks_delete(task_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    t = db.get(UserTask, task_id)
    if not t or (t.assigned_to != user["username"] and user.get("role") != "admin"):
        raise HTTPException(404, "Aufgabe nicht gefunden.")
    db.delete(t)
    db.commit()
    return JSONResponse({"ok": True})


# ---------------- RECHTEVERWALTUNG & BENUTZERVERZEICHNIS ----------------

DEFAULT_USER_RIGHTS = {
    "can_upload": True,
    "can_share_public": True,
    "can_share_users": True,
    "can_sign": True,
    "can_forms": True,
    "can_delete": True,
}


def _get_user_rights(db: Session, user_id: int, role: str = "user") -> Dict[str, bool]:
    if role == "admin":
        return {k: True for k in DEFAULT_USER_RIGHTS}
    rights = dict(DEFAULT_USER_RIGHTS)
    if role == "viewer":
        rights = {k: False for k in DEFAULT_USER_RIGHTS}
    row = db.get(CloudSetting, f"user_rights:{int(user_id)}")
    if row and row.value:
        try:
            d = json.loads(row.value)
            if isinstance(d, dict):
                for k in DEFAULT_USER_RIGHTS:
                    if k in d:
                        rights[k] = bool(d[k])
        except Exception:
            pass
    return rights


def _require_right(db: Session, user: Dict[str, Any], key: str) -> None:
    if user.get("role") == "admin":
        return
    rights = _get_user_rights(db, int(user["id"]), str(user.get("role") or "user"))
    if not rights.get(key, True):
        raise HTTPException(403, f"Keine Berechtigung für diese Aktion ({key}).")


@app.get("/api/users/directory")
def api_users_directory(request: Request, db: Session = Depends(get_db)):
    """Liste aller Cloud-Benutzer zum gezielten Teilen an andere Cloud-Nutzer."""
    user = _require_user(request, db)
    rows = db.query(User).order_by(User.username.asc()).all()
    out = [
        {
            "id": int(r.id),
            "username": str(r.username),
            "display_name": str(r.display_name or r.username),
            "email": str(r.email or ""),
        }
        for r in rows
        if int(r.id) != int(user["id"])
    ]
    return JSONResponse({"users": out}, headers={"Cache-Control": "no-store"})


@app.get("/api/admin/rights")
def api_admin_rights_list(request: Request, db: Session = Depends(get_db)):
    _require_admin(request, db)
    rows = db.query(User).order_by(User.id.asc()).all()
    out = []
    for r in rows:
        q_row = db.get(CloudSetting, f"user_quota_bytes:{int(r.id)}")
        quota_bytes = int(q_row.value) if (q_row and str(q_row.value or "").isdigit()) else 0
        out.append({
            "id": int(r.id),
            "username": str(r.username),
            "display_name": str(r.display_name or r.username),
            "role": str(r.role or "user"),
            "quota_gb": round(quota_bytes / (1024 ** 3), 2) if quota_bytes > 0 else 0,
            "rights": _get_user_rights(db, int(r.id), str(r.role or "user")),
        })
    return JSONResponse({"users": out}, headers={"Cache-Control": "no-store"})


@app.put("/api/admin/rights/{user_id}")
async def api_admin_rights_update(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = _require_admin(request, db)
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(404, "Benutzer nicht gefunden.")
    data = await request.json()
    if "role" in data:
        role = str(data.get("role") or "").strip()
        if role in ("admin", "edit", "user", "viewer"):
            target.role = role
    if "quota_gb" in data:
        try:
            gb = max(0.0, float(data.get("quota_gb") or 0))
        except ValueError:
            gb = 0.0
        q_bytes = int(gb * (1024 ** 3))
        q_key = f"user_quota_bytes:{user_id}"
        q_row = db.get(CloudSetting, q_key)
        if q_row:
            q_row.value = str(q_bytes)
            q_row.updated_at = datetime.now()
        else:
            db.add(CloudSetting(key=q_key, value=str(q_bytes), updated_at=datetime.now()))
    if isinstance(data.get("rights"), dict):
        clean = {k: bool(data["rights"].get(k, True)) for k in DEFAULT_USER_RIGHTS}
        r_key = f"user_rights:{user_id}"
        r_row = db.get(CloudSetting, r_key)
        raw = json.dumps(clean)
        if r_row:
            r_row.value = raw
            r_row.updated_at = datetime.now()
        else:
            db.add(CloudSetting(key=r_key, value=raw, updated_at=datetime.now()))
    db.commit()
    _log_audit(db, admin["username"], "rights_update", target.username, f"Rolle={target.role}")
    return JSONResponse({"ok": True})


# ---------------- DIGITALES UNTERSCHREIBEN (LIBRESIGN-STYLE IN SAL CLOUD) ----------------

def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _public_origin(request: Request, prefix: str) -> str:
    if prefix and SAL_PUBLIC_URL:
        return SAL_PUBLIC_URL + prefix
    return str(request.base_url).rstrip("/") + prefix


def _sign_meta_get(db: Session, token: str) -> Dict[str, Any]:
    row = db.get(CloudSetting, f"sign_meta:{token}")
    if row and row.value:
        try:
            d = json.loads(row.value)
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def _sign_meta_save(db: Session, token: str, meta: Dict[str, Any]) -> None:
    key = f"sign_meta:{token}"
    raw = json.dumps(meta, ensure_ascii=False)
    row = db.get(CloudSetting, key)
    if row:
        row.value = raw
        row.updated_at = datetime.now()
    else:
        db.add(CloudSetting(key=key, value=raw, updated_at=datetime.now()))
    db.commit()


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    c = (hex_color or "#2563eb").strip().lstrip("#")
    if len(c) != 6:
        c = "2563eb"
    try:
        return int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0
    except ValueError:
        return 0.145, 0.388, 0.922


def _recolor_signature_for_pdf(sig_data_url: str) -> Optional[io.BytesIO]:
    """Convert transparent PNG signature (cyan on dark UI) to crisp dark-navy ink PNG for white PDF pages."""
    if not sig_data_url.startswith("data:image/png;base64,"):
        return None
    try:
        from PIL import Image

        raw = base64.b64decode(sig_data_url.split(",", 1)[1])
        img = Image.open(io.BytesIO(raw)).convert("RGBA")
        px = img.getdata()
        ink = []
        for r, g, b, a in px:
            if a > 12:
                ink.append((15, 38, 92, a))  # crisp dark ink blue
            else:
                ink.append((0, 0, 0, 0))
        img.putdata(ink)
        out = io.BytesIO()
        img.save(out, format="PNG")
        out.seek(0)
        return out
    except Exception:
        return None


def _render_signed_pdf(
    src_pdf: Path,
    out_pdf: Path,
    sig_data_url: str,
    signer_name: str,
    signed_at: datetime,
    doc_sha: str,
    fields: List[Dict[str, Any]],
    stamp_cfg: Dict[str, Any],
) -> bool:
    """Burn signature + configurable platform stamp directly into the PDF at the marked field positions."""
    if src_pdf.suffix.lower() != ".pdf" or not src_pdf.is_file():
        return False
    try:
        from pypdf import PdfReader, PdfWriter
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas as rl_canvas
    except Exception:
        return False

    try:
        reader = PdfReader(str(src_pdf))
        num_pages = len(reader.pages)
        if num_pages == 0:
            return False

        norm_fields = []
        for f in (fields or []):
            if not isinstance(f, dict):
                continue
            p_num = max(1, min(num_pages, int(f.get("page") or num_pages)))
            x = max(0.0, min(0.92, float(f.get("x") or 0.6)))
            y = max(0.0, min(0.92, float(f.get("y") or 0.8)))
            w = max(0.08, min(0.6, float(f.get("w") or 0.28)))
            h = max(0.04, min(0.3, float(f.get("h") or 0.1)))
            norm_fields.append({"page": p_num, "x": x, "y": y, "w": w, "h": h, "label": str(f.get("label") or "Unterschrift")[:60]})

        if not norm_fields:
            norm_fields = [{"page": num_pages, "x": 0.60, "y": 0.82, "w": 0.32, "h": 0.11, "label": "Unterschrift"}]

        by_page: Dict[int, List[Dict[str, Any]]] = {}
        for f in norm_fields:
            by_page.setdefault(f["page"], []).append(f)

        sig_buf = _recolor_signature_for_pdf(sig_data_url)
        sig_img = ImageReader(sig_buf) if sig_buf else None

        stamp_enabled = str(stamp_cfg.get("sign_stamp_enabled", "true")).lower() == "true"
        stamp_title = str(stamp_cfg.get("sign_stamp_title") or "SAL SIGN").strip()[:40] or "SAL SIGN"
        stamp_sub = str(stamp_cfg.get("sign_stamp_subtitle") or "SAL Unternehmensgruppe").strip()[:60]
        sr, sg, sb = _hex_to_rgb01(str(stamp_cfg.get("sign_stamp_color") or "#2563eb"))
        ts_str = signed_at.strftime("%d.%m.%Y %H:%M")
        short_hash = (doc_sha or "")[:12].upper()

        writer = PdfWriter()
        for page_idx, page in enumerate(reader.pages, start=1):
            if page_idx in by_page:
                pw = float(page.mediabox.width)
                ph = float(page.mediabox.height)
                ov_buf = io.BytesIO()
                c = rl_canvas.Canvas(ov_buf, pagesize=(pw, ph))

                for fld in by_page[page_idx]:
                    bx = fld["x"] * pw
                    bw = fld["w"] * pw
                    bh = fld["h"] * ph
                    # Browser y is top-down; PDF y is bottom-up
                    by = ph - (fld["y"] * ph) - bh
                    by = max(12.0, min(ph - bh - 12.0, by))
                    bx = max(12.0, min(pw - bw - 12.0, bx))

                    # 1) Platform Stamp BEHIND signature
                    if stamp_enabled:
                        c.saveState()
                        # Subtle translucent stamp background & double border
                        try:
                            c.setFillAlpha(0.10)
                            c.setStrokeAlpha(0.55)
                        except Exception:
                            pass
                        c.setFillColorRGB(sr, sg, sb)
                        c.setStrokeColorRGB(sr, sg, sb)
                        c.setLineWidth(1.4)
                        c.roundRect(bx, by, bw, bh, 6, stroke=1, fill=1)
                        c.setLineWidth(0.6)
                        c.roundRect(bx + 3, by + 3, max(4, bw - 6), max(4, bh - 6), 4, stroke=1, fill=0)

                        # Circular seal watermark on left/center behind signature
                        rad = min(bw, bh) * 0.36
                        cx = bx + bw * 0.5
                        cy = by + bh * 0.54
                        try:
                            c.setStrokeAlpha(0.32)
                            c.setFillAlpha(0.28)
                        except Exception:
                            pass
                        c.setLineWidth(1.2)
                        c.circle(cx, cy, rad, stroke=1, fill=0)
                        c.setLineWidth(0.5)
                        c.circle(cx, cy, max(2, rad - 3.5), stroke=1, fill=0)
                        c.setFont("Helvetica-Bold", max(7.0, min(12.0, bh * 0.18)))
                        c.drawCentredString(cx, cy + 2, stamp_title)
                        if stamp_sub:
                            c.setFont("Helvetica", max(5.5, min(8.0, bh * 0.11)))
                            c.drawCentredString(cx, cy - max(6.0, bh * 0.13), stamp_sub)
                        c.restoreState()

                    # 2) Signature Image ON TOP of stamp
                    if sig_img is not None:
                        pad_x = bw * 0.05
                        pad_top = bh * 0.06
                        footer_h = max(12.0, bh * 0.22)
                        c.drawImage(
                            sig_img,
                            bx + pad_x,
                            by + footer_h,
                            width=max(10, bw - 2 * pad_x),
                            height=max(10, bh - footer_h - pad_top),
                            mask="auto",
                            preserveAspectRatio=True,
                            anchor="c",
                        )

                    # 3) Verification footer line
                    c.saveState()
                    c.setFillColorRGB(0.18, 0.24, 0.34)
                    c.setFont("Helvetica", max(5.5, min(7.5, bh * 0.105)))
                    c.drawString(bx + 6, by + 4.5, f"{signer_name[:34]} · {ts_str}" + (f" · #{short_hash}" if short_hash else ""))
                    c.restoreState()

                c.save()
                ov_buf.seek(0)
                ov_page = PdfReader(ov_buf).pages[0]
                page.merge_page(ov_page)
            writer.add_page(page)

        with out_pdf.open("wb") as f_out:
            writer.write(f_out)
        return out_pdf.is_file()
    except Exception:
        return False


@app.get("/api/sign")
def api_sign_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    rows = (
        db.query(CloudSignRequest, CloudItem)
        .join(CloudItem, CloudItem.id == CloudSignRequest.item_id)
        .filter(CloudSignRequest.creator_id == int(user["id"]))
        .order_by(CloudSignRequest.created_at.desc())
        .all()
    )
    items = []
    for sr, itm in rows:
        meta = _sign_meta_get(db, sr.token)
        signed_path = CLOUD_DIR / f"signed_{sr.token}.pdf"
        items.append({
            "id": int(sr.id),
            "token": sr.token,
            "item_id": int(itm.id),
            "file_name": itm.name,
            "title": sr.title,
            "message": sr.message,
            "signer_name": sr.signer_name,
            "signer_email": sr.signer_email,
            "status": sr.status,
            "doc_sha256": sr.doc_sha256,
            "fields_count": len(meta.get("fields") or []),
            "has_signed_pdf": sr.status == "signed" and signed_path.is_file(),
            "signed_pdf_url": f"{prefix}/sign/{sr.token}/signed.pdf",
            "signed_at": sr.signed_at.isoformat(timespec="minutes") if sr.signed_at else "",
            "created_at": sr.created_at.isoformat(timespec="minutes") if sr.created_at else "",
            "sign_url": f"{prefix}/sign/{sr.token}",
            "cert_url": f"{prefix}/sign/{sr.token}/certificate",
        })
    # Also return signable files owned/accessible by user
    files = (
        db.query(CloudItem)
        .filter(CloudItem.is_folder == False)  # noqa: E712
        .order_by(CloudItem.created_at.desc())
        .limit(200)
        .all()
    )
    file_opts = [{"id": int(f.id), "name": f.name, "is_pdf": f.name.lower().endswith(".pdf")} for f in files if _has_access(db, f, user)]
    return JSONResponse({"requests": items, "files": file_opts}, headers={"Cache-Control": "no-store"})


@app.post("/api/sign")
async def api_sign_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    _require_right(db, user, "can_sign")
    data = await request.json()
    item_id = int(data.get("item_id") or 0)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(404, "Dokument nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Dokument fehlt auf dem Datenträger.")
    title = str(data.get("title") or item.name).strip()[:200]
    signer_name = str(data.get("signer_name") or "").strip()[:120]
    signer_email = str(data.get("signer_email") or "").strip()[:320]
    message = str(data.get("message") or "").strip()[:1500]
    raw_fields = data.get("fields") if isinstance(data.get("fields"), list) else []
    clean_fields = []
    for f in raw_fields[:20]:
        if not isinstance(f, dict):
            continue
        clean_fields.append({
            "page": max(1, int(f.get("page") or 1)),
            "x": round(max(0.0, min(0.95, float(f.get("x") or 0.5))), 4),
            "y": round(max(0.0, min(0.95, float(f.get("y") or 0.8))), 4),
            "w": round(max(0.08, min(0.6, float(f.get("w") or 0.28))), 4),
            "h": round(max(0.04, min(0.3, float(f.get("h") or 0.1))), 4),
            "label": str(f.get("label") or "Unterschrift")[:60],
        })

    token = secrets.token_urlsafe(18)
    sr = CloudSignRequest(
        token=token,
        item_id=item.id,
        creator_id=int(user["id"]),
        title=title,
        message=message,
        signer_name=signer_name,
        signer_email=signer_email,
        status="pending",
        doc_sha256=_file_sha256(p),
        created_at=datetime.now(),
    )
    db.add(sr)
    db.commit()
    if clean_fields:
        _sign_meta_save(db, token, {"fields": clean_fields})
    prefix = _base_prefix(request)
    return JSONResponse({"ok": True, "token": token, "sign_url": f"{prefix}/sign/{token}"})


@app.post("/api/sign/{token}/email")
async def api_sign_email(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr or (sr.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Signatur-Anfrage nicht gefunden.")
    data = await request.json()
    to_addr = str(data.get("to") or sr.signer_email or "").strip()
    prefix = _base_prefix(request)
    url = f"{_public_origin(request, prefix)}/sign/{token}"
    body = (
        f"Hallo {sr.signer_name or ''},\n\n"
        f"{user.get('display_name') or user['username']} bittet dich um deine digitale Unterschrift in der SAL Cloud:\n\n"
        f"Dokument: {sr.title}\nSignatur-Link: {url}\n"
        + (f"\nNachricht:\n{sr.message}\n" if sr.message else "")
        + "\nViele Grüße\nSAL Cloud"
    )
    _send_cloud_email(db, to_addr, f"Bitte unterschreiben: {sr.title}", body)
    return JSONResponse({"ok": True})


@app.delete("/api/sign/{token}")
def api_sign_delete(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr or (sr.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Signatur-Anfrage nicht gefunden.")
    db.delete(sr)
    db.commit()
    return JSONResponse({"ok": True})


@app.get("/sign/{token}/file")
def public_sign_file(token: str, db: Session = Depends(get_db)):
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr:
        raise HTTPException(404, "Signatur-Anfrage nicht gefunden.")
    item = db.get(CloudItem, sr.item_id)
    if not item or item.is_folder:
        raise HTTPException(404, "Dokument nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Dokument fehlt.")
    ext = Path(item.name).suffix.lower()
    ctype = MEDIA_TYPES.get(ext) or mimetypes.guess_type(item.name)[0] or "application/octet-stream"
    return FileResponse(str(p), media_type=ctype, headers={"Content-Disposition": f'inline; filename="{urllib.parse.quote(item.name)}"'})


_SIGN_PAD_JS = """
const pad = document.getElementById('sigPad');
const ctx = pad.getContext('2d');
ctx.lineWidth = 2.6; ctx.lineCap = 'round'; ctx.strokeStyle = '#38bdf8';
let drawing = false, hasDrawn = false;
function pt(ev){const r=pad.getBoundingClientRect();const t=ev.touches?ev.touches[0]:ev;return{x:(t.clientX-r.left)*(pad.width/r.width),y:(t.clientY-r.top)*(pad.height/r.height)};}
pad.addEventListener('pointerdown', ev=>{drawing=true;hasDrawn=true;const p=pt(ev);ctx.beginPath();ctx.moveTo(p.x,p.y);pad.setPointerCapture?.(ev.pointerId);});
pad.addEventListener('pointermove', ev=>{if(!drawing)return;const p=pt(ev);ctx.lineTo(p.x,p.y);ctx.stroke();});
pad.addEventListener('pointerup', ()=>{drawing=false;});
document.getElementById('clearSig').onclick=()=>{ctx.clearRect(0,0,pad.width,pad.height);hasDrawn=false;};
function collectSig(){
  const typed = (document.getElementById('typedSig')?.value || '').trim();
  if (hasDrawn) return pad.toDataURL('image/png');
  if (typed) {
    ctx.clearRect(0,0,pad.width,pad.height);
    ctx.fillStyle='#38bdf8'; ctx.font='italic 36px Georgia, serif';
    ctx.fillText(typed, 24, 92);
    return pad.toDataURL('image/png');
  }
  return '';
}
"""


@app.get("/sign/{token}", response_class=HTMLResponse)
def public_sign_page(token: str, request: Request, db: Session = Depends(get_db)):
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr:
        return _share_error_page("Signatur-Link ungültig", "Diese Signatur-Anfrage wurde nicht gefunden.", 404)
    item = db.get(CloudItem, sr.item_id)
    if not item:
        return _share_error_page("Dokument fehlt", "Das zugehörige Dokument wurde entfernt.", 404)
    prefix = _base_prefix(request)
    file_url = f"{prefix}/sign/{urllib.parse.quote(token)}/file"
    kind = _file_kind(item.name, False)
    if kind == "pdf":
        preview = f'<iframe src="{file_url}" style="width:100%;height:58vh;border:1px solid #334155;border-radius:12px;background:#fff"></iframe>'
    elif kind == "image":
        preview = f'<img src="{file_url}" style="max-width:100%;max-height:58vh;border-radius:12px">'
    else:
        preview = f'<p><a class="btn" href="{file_url}" target="_blank">📄 Dokument öffnen ({html.escape(item.name)})</a></p>'

    if sr.status == "signed":
        signed_pdf_path = CLOUD_DIR / f"signed_{sr.token}.pdf"
        if signed_pdf_path.is_file():
            preview = f'<iframe src="{prefix}/sign/{urllib.parse.quote(token)}/signed.pdf" style="width:100%;height:62vh;border:1px solid #22c55e;border-radius:12px;background:#fff"></iframe>'
        sig_img = f'<img src="{sr.signature_data}" alt="Unterschrift" style="max-height:110px;background:#090e1a;border:1px solid #334155;border-radius:10px;padding:8px">' if sr.signature_data.startswith("data:image/") else ""
        signed_btn = f'<a class="btn" href="{prefix}/sign/{urllib.parse.quote(token)}/signed.pdf?download=1" style="margin-right:8px">⬇ Signierte PDF herunterladen</a>' if signed_pdf_path.is_file() else ""
        action_html = f"""
        <div style="padding:18px;border-radius:14px;background:#052e16;border:1px solid #22c55e;margin-top:16px">
          <strong style="color:#86efac;font-size:16px">✅ Dokument digital unterschrieben &amp; gestempelt</strong>
          <p style="margin:6px 0;color:#dcfce7;font-size:13.5px">Unterzeichnet von <strong>{html.escape(sr.signer_name)}</strong> ({html.escape(sr.signer_email or '—')}) am {html.escape(sr.signed_at.strftime('%d.%m.%Y %H:%M') if sr.signed_at else '')}</p>
          <p style="margin:4px 0 10px;font-size:12px;color:#bbf7d0;word-break:break-all">SHA-256 Dokument-Prüfsumme: <code>{html.escape(sr.doc_sha256)}</code></p>
          {sig_img}
          <p style="margin:12px 0 0">{signed_btn}<a class="btn sec" href="{prefix}/sign/{urllib.parse.quote(token)}/certificate" target="_blank">🖨️ Signatur-Zertifikat</a></p>
        </div>"""
    else:
        action_html = f"""
        <form id="signForm" style="display:grid;gap:12px;margin-top:18px;padding:18px;border-radius:14px;background:#0b1222;border:1px solid #334155">
          <h3 style="margin:0">✍️ Digital unterschreiben</h3>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <label>Ihr vollständiger Name <input id="signerName" value="{html.escape(sr.signer_name, quote=True)}" required></label>
            <label>Ihre E-Mail-Adresse <input id="signerEmail" type="email" value="{html.escape(sr.signer_email, quote=True)}"></label>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <span style="font-size:13px;color:#94a3b8">Unterschrift zeichnen (Maus/Touch) oder unten eintippen:</span>
              <button type="button" id="clearSig" class="btn sec">↺ Löschen</button>
            </div>
            <canvas id="sigPad" width="680" height="150" style="width:100%;height:150px;background:#020617;border:1px dashed #475569;border-radius:10px;touch-action:none;cursor:crosshair"></canvas>
            <input id="typedSig" placeholder="Optional: Name als Schreibschrift-Signatur eintippen" style="margin-top:8px">
          </div>
          <label style="display:flex;align-items:center;gap:8px;font-size:13px;color:#cbd5e1"><input type="checkbox" required style="width:auto"> Ich bestätige, das Dokument gelesen zu haben und verbindlich digital zu unterzeichnen.</label>
          <button type="submit" class="btn">✅ Verbindlich unterschreiben</button>
          <div id="signMsg" style="font-size:13px;color:#fca5a5"></div>
        </form>
        <script>{_SIGN_PAD_JS}
        document.getElementById('signForm').onsubmit = async (ev) => {{
          ev.preventDefault();
          const sig = collectSig();
          if (!sig) {{ document.getElementById('signMsg').textContent = 'Bitte unterschreiben oder Namen eintippen.'; return; }}
          const r = await fetch('{prefix}/sign/{urllib.parse.quote(token)}', {{
            method:'POST', headers:{{'Content-Type':'application/json'}},
            body: JSON.stringify({{signer_name: document.getElementById('signerName').value.trim(), signer_email: document.getElementById('signerEmail').value.trim(), signature_data: sig}})
          }});
          if (r.ok) location.reload();
          else document.getElementById('signMsg').textContent = 'Fehler beim Speichern der Signatur.';
        }};
        </script>"""

    return HTMLResponse(
        f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Signieren: {html.escape(sr.title)} – SAL Cloud</title>
        <style>body{{margin:0;padding:24px;background:#090e1a;color:#f8fafc;font:15px/1.5 Inter,system-ui,sans-serif}}
        main{{max-width:920px;margin:0 auto;background:#111827;border:1px solid rgba(148,163,184,.2);border-radius:16px;padding:24px}}
        label{{display:grid;gap:5px;font-size:13px;color:#94a3b8}}
        input{{padding:9px 11px;border-radius:9px;border:1px solid #334155;background:#020617;color:#fff;font:inherit;width:100%;box-sizing:border-box}}
        .btn{{display:inline-flex;align-items:center;justify-content:center;padding:10px 16px;border:0;border-radius:10px;background:linear-gradient(135deg,#3b82f6,#06b6d4);color:#fff;font-weight:700;cursor:pointer;text-decoration:none;font:inherit}}
        .btn.sec{{background:#1e293b;border:1px solid #334155;padding:6px 10px;font-size:12.5px}}</style></head>
        <body><main><small style="color:#5eead4;letter-spacing:.1em;font-weight:800">SAL CLOUD · DIGITALE SIGNATUR</small>
        <h1 style="margin:8px 0 6px">{html.escape(sr.title)}</h1>
        {f'<p style="color:#cbd5e1;margin:0 0 14px">{html.escape(sr.message)}</p>' if sr.message else ''}
        {preview}{action_html}</main></body></html>""",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/sign/{token}")
async def public_sign_submit(token: str, request: Request, db: Session = Depends(get_db)):
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr:
        raise HTTPException(404, "Signatur-Anfrage nicht gefunden.")
    if sr.status == "signed":
        raise HTTPException(409, "Dokument wurde bereits unterschrieben.")
    data = await request.json()
    sname = str(data.get("signer_name") or "").strip()[:120]
    semail = str(data.get("signer_email") or "").strip()[:320]
    sig = str(data.get("signature_data") or "").strip()
    if not sname or not sig.startswith("data:image/png;base64,") or len(sig) > 350000:
        raise HTTPException(422, "Ungültige Signaturdaten.")
    sr.signer_name = sname
    sr.signer_email = semail
    sr.signature_data = sig
    sr.status = "signed"
    sr.signed_at = datetime.now()
    sr.signed_ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    db.commit()

    # Burn signature + configurable platform stamp directly into the PDF
    item = db.get(CloudItem, sr.item_id)
    if item and item.name.lower().endswith(".pdf"):
        src_pdf = _disk_path(item)
        out_pdf = CLOUD_DIR / f"signed_{sr.token}.pdf"
        meta = _sign_meta_get(db, sr.token)
        stamp_cfg = _load_settings(db)
        ok_pdf = _render_signed_pdf(
            src_pdf=src_pdf,
            out_pdf=out_pdf,
            sig_data_url=sig,
            signer_name=sname,
            signed_at=sr.signed_at,
            doc_sha=sr.doc_sha256,
            fields=meta.get("fields") or [],
            stamp_cfg=stamp_cfg,
        )
        if ok_pdf:
            # Also save a signed copy into the owner's SAL Cloud folder
            try:
                signed_name = f"{Path(item.name).stem} (signiert).pdf"
                new_item = CloudItem(
                    name=signed_name,
                    is_folder=False,
                    parent_id=item.parent_id,
                    owner=item.owner,
                    perm_type=item.perm_type,
                    allowed_group=item.allowed_group,
                    allowed_users=item.allowed_users,
                    file_size=out_pdf.stat().st_size,
                    created_at=datetime.now(),
                )
                db.add(new_item)
                db.commit()
                db.refresh(new_item)
                shutil.copy2(str(out_pdf), str(_disk_path(new_item)))
            except Exception:
                db.rollback()
    return JSONResponse({"ok": True})


@app.get("/sign/{token}/signed.pdf")
def public_sign_signed_pdf(token: str, download: int = 0, db: Session = Depends(get_db)):
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr or sr.status != "signed":
        raise HTTPException(404, "Signierte PDF nicht verfügbar.")
    out_pdf = CLOUD_DIR / f"signed_{sr.token}.pdf"
    if not out_pdf.is_file():
        raise HTTPException(404, "Signierte PDF fehlt.")
    item = db.get(CloudItem, sr.item_id)
    fname = f"{Path(item.name).stem} (signiert).pdf" if item else f"{sr.title} (signiert).pdf"
    if download:
        return FileResponse(str(out_pdf), filename=fname, media_type="application/pdf")
    return FileResponse(str(out_pdf), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{urllib.parse.quote(fname)}"'})


@app.get("/sign/{token}/certificate", response_class=HTMLResponse)
def public_sign_certificate(token: str, db: Session = Depends(get_db)):
    sr = db.query(CloudSignRequest).filter(CloudSignRequest.token == token).first()
    if not sr or sr.status != "signed":
        return _share_error_page("Zertifikat nicht verfügbar", "Dieses Dokument wurde noch nicht unterschrieben.", 404)
    item = db.get(CloudItem, sr.item_id)
    return HTMLResponse(
        f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>Signatur-Zertifikat – {html.escape(sr.title)}</title>
        <style>body{{margin:0;padding:30px;background:#090e1a;color:#f8fafc;font:14.5px/1.6 Inter,system-ui,sans-serif}}
        .cert{{max-width:760px;margin:0 auto;background:#111827;border:2px solid #22c55e;border-radius:16px;padding:28px}}
        .kv{{display:grid;grid-template-columns:180px 1fr;gap:8px 14px;margin:16px 0}}
        @media print{{body{{background:#fff;color:#000}}.cert{{background:#fff;border-color:#16a34a}}.no-print{{display:none}}}}</style></head>
        <body><div class="cert"><small style="color:#22c55e;font-weight:800;letter-spacing:.1em">SAL CLOUD · DIGITALES SIGNATUR-ZERTIFIKAT</small>
        <h1 style="margin:6px 0 12px">{html.escape(sr.title)}</h1>
        <div class="kv">
          <span>Dateiname:</span><strong>{html.escape(item.name if item else '—')}</strong>
          <span>Unterzeichner:</span><strong>{html.escape(sr.signer_name)} ({html.escape(sr.signer_email or '—')})</strong>
          <span>Signiert am:</span><strong>{html.escape(sr.signed_at.strftime('%d.%m.%Y %H:%M:%S') if sr.signed_at else '')}</strong>
          <span>IP-Adresse:</span><strong>{html.escape(sr.signed_ip or '—')}</strong>
          <span>Dokument SHA-256:</span><code style="word-break:break-all">{html.escape(sr.doc_sha256)}</code>
        </div>
        <div style="margin-top:16px"><strong>Unterschrift:</strong><br><img src="{sr.signature_data}" style="max-height:120px;margin-top:8px;border:1px solid #334155;border-radius:10px;padding:8px;background:#090e1a"></div>
        <p class="no-print" style="margin-top:20px"><button onclick="window.print()" style="padding:10px 16px;border:0;border-radius:10px;background:#2563eb;color:#fff;font-weight:700;cursor:pointer">🖨️ Drucken / Als PDF speichern</button></p>
        </div></body></html>"""
    )


# ---------------- AUSFÜHRLICHE FORMULARE UNTERSCHREIBEN (DOCUSEAL-STYLE IN SAL CLOUD) ----------------

@app.get("/api/forms")
def api_forms_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    rows = db.query(CloudFormTemplate).filter(CloudFormTemplate.creator_id == int(user["id"])).order_by(CloudFormTemplate.created_at.desc()).all()
    out = []
    for f in rows:
        cnt = db.query(CloudFormSubmission).filter(CloudFormSubmission.template_id == f.id).count()
        try:
            fields = json.loads(f.fields_json or "[]")
        except Exception:
            fields = []
        out.append({
            "id": int(f.id),
            "token": f.token,
            "title": f.title,
            "description": f.description,
            "body_text": f.body_text,
            "fields": fields,
            "require_signature": bool(f.require_signature),
            "submissions_count": cnt,
            "form_url": f"{prefix}/form/{f.token}",
            "created_at": f.created_at.isoformat(timespec="minutes") if f.created_at else "",
        })
    return JSONResponse({"forms": out}, headers={"Cache-Control": "no-store"})


@app.post("/api/forms")
async def api_forms_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    _require_right(db, user, "can_forms")
    data = await request.json()
    title = str(data.get("title") or "").strip()[:200]
    if not title:
        raise HTTPException(422, "Bitte einen Formular-Titel eingeben.")
    description = str(data.get("description") or "").strip()[:1000]
    body_text = str(data.get("body_text") or "").strip()[:20000]
    raw_fields = data.get("fields") if isinstance(data.get("fields"), list) else []
    clean_fields = []
    for idx, fld in enumerate(raw_fields[:40]):
        if not isinstance(fld, dict):
            continue
        lbl = str(fld.get("label") or "").strip()[:120]
        if not lbl:
            continue
        ftype = str(fld.get("type") or "text").strip()
        if ftype not in ("text", "textarea", "email", "date", "checkbox", "select"):
            ftype = "text"
        opts = [str(o).strip()[:80] for o in (fld.get("options") or []) if str(o).strip()][:20]
        clean_fields.append({
            "key": f"f_{idx + 1}",
            "label": lbl,
            "type": ftype,
            "required": bool(fld.get("required", True)),
            "options": opts,
        })
    token = secrets.token_urlsafe(16)
    tpl = CloudFormTemplate(
        token=token,
        creator_id=int(user["id"]),
        title=title,
        description=description,
        body_text=body_text,
        fields_json=json.dumps(clean_fields, ensure_ascii=False),
        require_signature=bool(data.get("require_signature", True)),
        created_at=datetime.now(),
    )
    db.add(tpl)
    db.commit()
    prefix = _base_prefix(request)
    return JSONResponse({"ok": True, "token": token, "form_url": f"{prefix}/form/{token}"})


@app.post("/api/forms/{token}/email")
async def api_forms_email(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    tpl = db.query(CloudFormTemplate).filter(CloudFormTemplate.token == token).first()
    if not tpl or (tpl.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Formular nicht gefunden.")
    data = await request.json()
    to_addr = str(data.get("to") or "").strip()
    note = str(data.get("message") or "").strip()[:1000]
    prefix = _base_prefix(request)
    url = f"{_public_origin(request, prefix)}/form/{token}"
    body = (
        f"Hallo,\n\n{user.get('display_name') or user['username']} hat dir ein Formular zum Ausfüllen und Unterschreiben in der SAL Cloud gesendet:\n\n"
        f"Formular: {tpl.title}\nLink: {url}\n"
        + (f"\nNachricht:\n{note}\n" if note else "")
        + "\nViele Grüße\nSAL Cloud"
    )
    _send_cloud_email(db, to_addr, f"Formular ausfüllen & unterschreiben: {tpl.title}", body)
    return JSONResponse({"ok": True})


@app.get("/api/forms/{token}/submissions")
def api_forms_submissions(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    tpl = db.query(CloudFormTemplate).filter(CloudFormTemplate.token == token).first()
    if not tpl or (tpl.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Formular nicht gefunden.")
    prefix = _base_prefix(request)
    subs = db.query(CloudFormSubmission).filter(CloudFormSubmission.template_id == tpl.id).order_by(CloudFormSubmission.created_at.desc()).all()
    out = []
    for s in subs:
        try:
            ans = json.loads(s.answers_json or "{}")
        except Exception:
            ans = {}
        out.append({
            "id": int(s.id),
            "signer_name": s.signer_name,
            "signer_email": s.signer_email,
            "answers": ans,
            "has_signature": bool(s.signature_data),
            "submission_sha256": s.submission_sha256,
            "created_at": s.created_at.isoformat(timespec="minutes") if s.created_at else "",
            "print_url": f"{prefix}/form/submission/{s.id}/print",
            "pdf_url": f"{prefix}/form/submission/{s.id}/pdf",
        })
    return JSONResponse({"title": tpl.title, "submissions": out}, headers={"Cache-Control": "no-store"})


@app.get("/form/submission/{sub_id}/pdf")
def form_submission_certified_pdf(sub_id: int, request: Request, db: Session = Depends(get_db)):
    """Exportiert ein ausgefülltes Formular als PDF inkl. kryptografischem SAL-Cloud-Zertifikat."""
    user = _require_user(request, db)
    sub = db.get(CloudFormSubmission, sub_id)
    if not sub:
        raise HTTPException(404, "Einreichung nicht gefunden.")
    tpl = db.get(CloudFormTemplate, sub.template_id)
    if not tpl or (tpl.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(403, "Kein Zugriff.")
    try:
        answers = json.loads(sub.answers_json or "{}")
    except Exception:
        answers = {}
    try:
        fields = json.loads(tpl.fields_json or "[]")
    except Exception:
        fields = []

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.utils import ImageReader

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    y = h - 54

    c.setTitle(f"{tpl.title} - Zertifiziertes Formular #{sub.id}")
    c.setFont("Helvetica-Bold", 17)
    c.drawString(48, y, f"{tpl.title[:80]}")
    y -= 20
    c.setFont("Helvetica", 10)
    c.setFillColorRGB(0.35, 0.42, 0.5)
    c.drawString(48, y, f"SAL Cloud Forms · Einreichung #{sub.id} · Eingereicht am {(sub.created_at.strftime('%d.%m.%Y %H:%M UTC') if sub.created_at else '-')}")
    y -= 14
    c.setStrokeColorRGB(0.8, 0.85, 0.9)
    c.line(48, y, w - 48, y)
    y -= 22

    c.setFillColorRGB(0.06, 0.09, 0.16)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(48, y, f"Ausgefüllt von: {sub.signer_name or '-'} ({sub.signer_email or '-'})")
    y -= 20

    if tpl.description:
        c.setFont("Helvetica", 10)
        c.drawString(48, y, tpl.description[:110])
        y -= 18

    field_labels = {str(f.get("key") or ""): str(f.get("label") or f.get("key") or "") for f in fields if isinstance(f, dict)}
    for k, v in answers.items():
        if y < 140:
            c.showPage()
            y = h - 54
        lbl = field_labels.get(str(k), str(k))
        val = str(v if v is not None else "-")
        c.setFont("Helvetica-Bold", 10)
        c.drawString(48, y, f"{lbl}:")
        y -= 14
        c.setFont("Helvetica", 10)
        for chunk in [val[i:i + 95] for i in range(0, max(1, len(val)), 95)]:
            if y < 130:
                c.showPage()
                y = h - 54
            c.drawString(58, y, chunk)
            y -= 13
        y -= 6

    if sub.signature_data and "," in str(sub.signature_data):
        try:
            sig_b64 = str(sub.signature_data).split(",", 1)[1]
            sig_bytes = base64.b64decode(sig_b64)
            if y < 160:
                c.showPage()
                y = h - 54
            c.setFont("Helvetica-Bold", 10)
            c.drawString(48, y, "Digitale Unterschrift:")
            y -= 70
            c.drawImage(ImageReader(io.BytesIO(sig_bytes)), 48, y, width=200, height=62, preserveAspectRatio=True, mask="auto")
            y -= 16
        except Exception:
            pass

    # Digitales Zertifikats-Siegel (SHA-256 + HMAC-SHA256)
    if y < 115:
        c.showPage()
        y = h - 54
    doc_hash = sub.submission_sha256 or hashlib.sha256(f"{tpl.id}|{sub.id}|{sub.signer_name}|{sub.answers_json}".encode("utf-8")).hexdigest()
    cert_sig = hmac.new(SESSION_SECRET.encode("utf-8"), doc_hash.encode("utf-8"), hashlib.sha256).hexdigest()
    box_h = 78
    c.setFillColorRGB(0.95, 0.98, 1.0)
    c.setStrokeColorRGB(0.15, 0.39, 0.92)
    c.roundRect(48, y - box_h, w - 96, box_h, 6, fill=1, stroke=1)
    c.setFillColorRGB(0.08, 0.25, 0.65)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(58, y - 18, "DIGITALES ZERTIFIKAT · SAL CLOUD CERTIFICATE AUTHORITY")
    c.setFillColorRGB(0.15, 0.2, 0.3)
    c.setFont("Helvetica", 8.5)
    c.drawString(58, y - 34, f"Dokument-SHA256: {doc_hash}")
    c.drawString(58, y - 48, f"Zertifikat-Signatur (HMAC-SHA256): {cert_sig}")
    c.drawString(58, y - 62, f"Ausgestellt für: {sub.signer_name or '-'} · Aussteller: SAL Cloud ({SAL_PUBLIC_URL}) · Verifiziert: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")

    c.showPage()
    c.save()
    pdf_bytes = buf.getvalue()
    safe_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", tpl.title)[:60] or f"Formular_{sub.id}"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_fn}_#{sub.id}_zertifiziert.pdf"'},
    )


@app.delete("/api/forms/{token}")
def api_forms_delete(token: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    tpl = db.query(CloudFormTemplate).filter(CloudFormTemplate.token == token).first()
    if not tpl or (tpl.creator_id != int(user["id"]) and user.get("role") != "admin"):
        raise HTTPException(404, "Formular nicht gefunden.")
    db.delete(tpl)
    db.commit()
    return JSONResponse({"ok": True})


@app.get("/form/{token}", response_class=HTMLResponse)
def public_form_page(token: str, request: Request, db: Session = Depends(get_db)):
    tpl = db.query(CloudFormTemplate).filter(CloudFormTemplate.token == token).first()
    if not tpl:
        return _share_error_page("Formular nicht gefunden", "Dieser Formular-Link ist ungültig.", 404)
    prefix = _base_prefix(request)
    try:
        fields = json.loads(tpl.fields_json or "[]")
    except Exception:
        fields = []
    field_blocks = []
    for f in fields:
        key = html.escape(str(f.get("key") or ""), quote=True)
        lbl = html.escape(str(f.get("label") or ""))
        req = "required" if f.get("required") else ""
        ftype = f.get("type") or "text"
        if ftype == "textarea":
            field_blocks.append(f'<label>{lbl}<textarea data-fkey="{key}" rows="3" {req}></textarea></label>')
        elif ftype == "checkbox":
            field_blocks.append(f'<label style="display:flex;align-items:center;gap:8px;color:#e2e8f0"><input type="checkbox" data-fkey="{key}" {req} style="width:auto"> {lbl}</label>')
        elif ftype == "select":
            opts = "".join(f'<option value="{html.escape(o, quote=True)}">{html.escape(o)}</option>' for o in (f.get("options") or []))
            field_blocks.append(f'<label>{lbl}<select data-fkey="{key}" {req}>{opts}</select></label>')
        else:
            field_blocks.append(f'<label>{lbl}<input type="{html.escape(ftype, quote=True)}" data-fkey="{key}" {req}></label>')

    sig_section = ""
    if tpl.require_signature:
        sig_section = """
        <div style="margin-top:8px">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
            <span style="font-size:13px;color:#94a3b8">Digitale Unterschrift (zeichnen oder unten eintippen):</span>
            <button type="button" id="clearSig" class="btn sec">↺ Löschen</button>
          </div>
          <canvas id="sigPad" width="680" height="150" style="width:100%;height:150px;background:#020617;border:1px dashed #475569;border-radius:10px;touch-action:none;cursor:crosshair"></canvas>
          <input id="typedSig" placeholder="Optional: Name als Schreibschrift-Signatur eintippen" style="margin-top:8px">
        </div>"""

    return HTMLResponse(
        f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{html.escape(tpl.title)} – SAL Cloud Formular</title>
        <style>body{{margin:0;padding:24px;background:#090e1a;color:#f8fafc;font:15px/1.5 Inter,system-ui,sans-serif}}
        main{{max-width:820px;margin:0 auto;background:#111827;border:1px solid rgba(148,163,184,.2);border-radius:16px;padding:26px}}
        label{{display:grid;gap:5px;font-size:13.5px;color:#cbd5e1}}
        input,textarea,select{{padding:9px 11px;border-radius:9px;border:1px solid #334155;background:#020617;color:#fff;font:inherit;width:100%;box-sizing:border-box}}
        .btn{{display:inline-flex;align-items:center;justify-content:center;padding:11px 18px;border:0;border-radius:10px;background:linear-gradient(135deg,#3b82f6,#06b6d4);color:#fff;font-weight:700;cursor:pointer;font:inherit}}
        .btn.sec{{background:#1e293b;border:1px solid #334155;padding:6px 10px;font-size:12.5px}}</style></head>
        <body><main><small style="color:#5eead4;letter-spacing:.1em;font-weight:800">SAL CLOUD · FORMULAR &amp; VERTRAG</small>
        <h1 style="margin:8px 0 6px">{html.escape(tpl.title)}</h1>
        {f'<p style="color:#94a3b8;margin:0 0 14px">{html.escape(tpl.description)}</p>' if tpl.description else ''}
        {f'<div style="white-space:pre-wrap;padding:14px 16px;border-radius:12px;background:#0b1222;border:1px solid #1e293b;margin-bottom:16px;font-size:14px;color:#e2e8f0">{html.escape(tpl.body_text)}</div>' if tpl.body_text else ''}
        <form id="pubForm" style="display:grid;gap:12px">
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <label>Ihr vollständiger Name <input id="signerName" required></label>
            <label>Ihre E-Mail-Adresse <input id="signerEmail" type="email"></label>
          </div>
          {''.join(field_blocks)}
          {sig_section}
          <button type="submit" class="btn">✅ Formular absenden &amp; unterschreiben</button>
          <div id="fMsg" style="font-size:13.5px"></div>
        </form></main>
        <script>{_SIGN_PAD_JS if tpl.require_signature else 'function collectSig(){return "";}'}
        document.getElementById('pubForm').onsubmit = async (ev) => {{
          ev.preventDefault();
          const sig = collectSig();
          if ({'true' if tpl.require_signature else 'false'} && !sig) {{ document.getElementById('fMsg').innerHTML = '<span style="color:#fca5a5">Bitte unterschreiben Sie das Formular.</span>'; return; }}
          const answers = {{}};
          document.querySelectorAll('[data-fkey]').forEach(el => {{
            answers[el.dataset.fkey] = el.type === 'checkbox' ? (el.checked ? 'Ja' : 'Nein') : el.value;
          }});
          const r = await fetch('{prefix}/form/{urllib.parse.quote(token)}', {{
            method:'POST', headers:{{'Content-Type':'application/json'}},
            body: JSON.stringify({{signer_name: document.getElementById('signerName').value.trim(), signer_email: document.getElementById('signerEmail').value.trim(), answers, signature_data: sig}})
          }});
          if (r.ok) {{
            const d = await r.json();
            document.getElementById('pubForm').innerHTML = '<div style="padding:18px;border-radius:12px;background:#052e16;border:1px solid #22c55e;color:#dcfce7"><strong>✅ Vielen Dank!</strong><p>Das Formular wurde erfolgreich gespeichert und digital signiert.</p><a class="btn" href="' + d.print_url + '" target="_blank">🖨️ Bestätigung / PDF anzeigen</a></div>';
          }} else {{
            document.getElementById('fMsg').innerHTML = '<span style="color:#fca5a5">Fehler beim Absenden.</span>';
          }}
        }};
        </script></body></html>""",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/form/{token}")
async def public_form_submit(token: str, request: Request, db: Session = Depends(get_db)):
    tpl = db.query(CloudFormTemplate).filter(CloudFormTemplate.token == token).first()
    if not tpl:
        raise HTTPException(404, "Formular nicht gefunden.")
    data = await request.json()
    sname = str(data.get("signer_name") or "").strip()[:120]
    semail = str(data.get("signer_email") or "").strip()[:320]
    answers = data.get("answers") if isinstance(data.get("answers"), dict) else {}
    sig = str(data.get("signature_data") or "").strip()
    if not sname:
        raise HTTPException(422, "Name erforderlich.")
    if tpl.require_signature and (not sig.startswith("data:image/png;base64,") or len(sig) > 350000):
        raise HTTPException(422, "Unterschrift erforderlich.")
    ans_raw = json.dumps(answers, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(f"{tpl.token}:{sname}:{semail}:{ans_raw}".encode("utf-8")).hexdigest()
    sub = CloudFormSubmission(
        template_id=tpl.id,
        signer_name=sname,
        signer_email=semail,
        answers_json=ans_raw,
        signature_data=sig,
        submission_sha256=digest,
        signed_ip=request.headers.get("x-real-ip") or (request.client.host if request.client else ""),
        created_at=datetime.now(),
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    prefix = _base_prefix(request)
    return JSONResponse({"ok": True, "id": int(sub.id), "print_url": f"{prefix}/form/submission/{sub.id}/print"})


@app.get("/form/submission/{sub_id}/print", response_class=HTMLResponse)
def public_form_submission_print(sub_id: int, db: Session = Depends(get_db)):
    sub = db.get(CloudFormSubmission, sub_id)
    if not sub:
        return _share_error_page("Eintrag nicht gefunden", "Diese Formular-Einreichung existiert nicht.", 404)
    tpl = db.get(CloudFormTemplate, sub.template_id)
    try:
        fields = json.loads(tpl.fields_json or "[]") if tpl else []
    except Exception:
        fields = []
    try:
        answers = json.loads(sub.answers_json or "{}")
    except Exception:
        answers = {}
    rows_html = "".join(
        f'<tr><td style="padding:8px;border-bottom:1px solid #334155;color:#94a3b8">{html.escape(str(f.get("label") or f.get("key")))}</td>'
        f'<td style="padding:8px;border-bottom:1px solid #334155;font-weight:600">{html.escape(str(answers.get(f.get("key"), "—")))}</td></tr>'
        for f in fields
    )
    sig_html = f'<div style="margin-top:16px"><strong>Digitale Unterschrift:</strong><br><img src="{sub.signature_data}" style="max-height:110px;margin-top:8px;border:1px solid #334155;border-radius:10px;padding:8px;background:#090e1a"></div>' if sub.signature_data else ""
    return HTMLResponse(
        f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>{html.escape(tpl.title if tpl else 'Formular')} – SAL Cloud</title>
        <style>body{{margin:0;padding:28px;background:#090e1a;color:#f8fafc;font:14.5px/1.6 Inter,system-ui,sans-serif}}
        .box{{max-width:780px;margin:0 auto;background:#111827;border:1px solid #334155;border-radius:16px;padding:26px}}
        table{{width:100%;border-collapse:collapse;margin-top:14px}}
        @media print{{body{{background:#fff;color:#000}}.box{{background:#fff;border-color:#ccc}}.no-print{{display:none}}}}</style></head>
        <body><div class="box"><small style="color:#5eead4;font-weight:800;letter-spacing:.1em">SAL CLOUD · AUSGEFÜLLTES FORMULAR</small>
        <h1 style="margin:6px 0 8px">{html.escape(tpl.title if tpl else 'Formular')}</h1>
        <p style="color:#94a3b8;font-size:13px">Ausgefüllt von <strong>{html.escape(sub.signer_name)}</strong> ({html.escape(sub.signer_email or '—')}) am {html.escape(sub.created_at.strftime('%d.%m.%Y %H:%M') if sub.created_at else '')}</p>
        {f'<div style="white-space:pre-wrap;padding:12px;border-radius:10px;background:#0b1222;border:1px solid #1e293b;margin:12px 0;font-size:13.5px">{html.escape(tpl.body_text)}</div>' if (tpl and tpl.body_text) else ''}
        <table>{rows_html}</table>
        {sig_html}
        <p style="font-size:11.5px;color:#94a3b8;margin-top:16px;word-break:break-all">SHA-256 Nachweis: <code>{html.escape(sub.submission_sha256)}</code></p>
        <p class="no-print"><button onclick="window.print()" style="padding:10px 16px;border:0;border-radius:10px;background:#2563eb;color:#fff;font-weight:700;cursor:pointer">🖨️ Drucken / Als PDF speichern</button></p>
        </div></body></html>"""
    )


# ---------------- MEHRFACHAUSWAHL (BULK: KOPIEREN / VERSCHIEBEN / LÖSCHEN / ZIP) & ZIP-BROWSER ----------------

def _is_descendant_folder(db: Session, candidate_parent_id: Optional[int], folder_id: int) -> bool:
    cur = candidate_parent_id
    seen = set()
    while cur is not None and cur not in seen:
        if cur == folder_id:
            return True
        seen.add(cur)
        row = db.get(CloudItem, cur)
        cur = row.parent_id if row else None
    return False


def _unique_child_name(db: Session, parent_id: Optional[int], owner: str, name: str) -> str:
    existing = {
        r.name.casefold()
        for r in db.query(CloudItem.name).filter(CloudItem.parent_id == parent_id, CloudItem.owner == owner).all()
    }
    if name.casefold() not in existing:
        return name
    stem = Path(name).stem
    suf = Path(name).suffix
    for i in range(1, 500):
        cand = f"{stem} ({i}){suf}"
        if cand.casefold() not in existing:
            return cand
    return f"{stem}_{secrets.token_hex(3)}{suf}"


@app.get("/api/folders/tree")
def api_folders_tree(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    folders = db.query(CloudItem).filter(CloudItem.is_folder == True).order_by(CloudItem.name.asc()).all()  # noqa: E712
    by_id = {f.id: f for f in folders if _has_access(db, f, user)}
    out = [{"id": None, "name": "Hauptordner", "path": "☁️ Hauptordner"}]
    for fid, f in by_id.items():
        parts = []
        cur = f
        guard = 0
        while cur and guard < 20:
            parts.append(cur.name)
            cur = by_id.get(cur.parent_id) if cur.parent_id else None
            guard += 1
        parts.reverse()
        out.append({"id": int(fid), "name": f.name, "path": "📁 " + " / ".join(parts)})
    out[1:] = sorted(out[1:], key=lambda x: x["path"].casefold())
    return JSONResponse({"folders": out}, headers={"Cache-Control": "no-store"})


@app.post("/api/files/bulk")
async def api_files_bulk(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    action = str(data.get("action") or "").strip().lower()
    raw_ids = data.get("ids") if isinstance(data.get("ids"), list) else []
    ids = []
    for x in raw_ids[:500]:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    if not ids:
        raise HTTPException(422, "Keine Dateien oder Ordner ausgewählt.")

    items = [db.get(CloudItem, i) for i in ids]
    items = [it for it in items if it is not None and _has_access(db, it, user)]
    if not items:
        raise HTTPException(404, "Keine zugänglichen Elemente gefunden.")

    if action == "delete":
        _require_right(db, user, "can_delete")
        removed = 0
        deleted_ids: set[int] = set()
        for it in items:
            if not _can_manage(it, user):
                raise HTTPException(403, f"Keine Berechtigung zum Löschen von „{it.name}“.")
            removed += _safe_delete_cloud_item(db, it, deleted_ids)
        db.commit()
        return JSONResponse({"ok": True, "deleted": removed})

    if action == "move":
        raw_target = data.get("target_folder_id")
        target_id = int(raw_target) if (raw_target is not None and str(raw_target).strip().isdigit()) else None
        if target_id is not None:
            tf = db.get(CloudItem, target_id)
            if not tf or not tf.is_folder or not _has_access(db, tf, user):
                raise HTTPException(404, "Zielordner nicht gefunden.")
        moved = 0
        for it in items:
            if not _can_manage(it, user):
                raise HTTPException(403, f"Keine Berechtigung zum Verschieben von „{it.name}“.")
            if it.is_folder and _is_descendant_folder(db, target_id, it.id):
                raise HTTPException(422, f"Ordner „{it.name}“ kann nicht in sich selbst verschoben werden.")
            it.parent_id = target_id
            moved += 1
        db.commit()
        return JSONResponse({"ok": True, "moved": moved})

    if action == "copy":
        _require_right(db, user, "can_upload")
        raw_target = data.get("target_folder_id")
        target_id = int(raw_target) if (raw_target is not None and str(raw_target).strip().isdigit()) else None
        if target_id is not None:
            tf = db.get(CloudItem, target_id)
            if not tf or not tf.is_folder or not _has_access(db, tf, user):
                raise HTTPException(404, "Zielordner nicht gefunden.")

        def _clone_rec(src: CloudItem, dest_parent_id: Optional[int], depth: int = 0) -> int:
            if depth > 20:
                return 0
            new_name = _unique_child_name(db, dest_parent_id, user["owner_key"], src.name)
            cloned = CloudItem(
                name=new_name,
                is_folder=bool(src.is_folder),
                parent_id=dest_parent_id,
                owner=user["owner_key"],
                perm_type=src.perm_type,
                allowed_group=src.allowed_group,
                allowed_users=src.allowed_users,
                file_size=int(src.file_size or 0),
                created_at=datetime.now(),
            )
            db.add(cloned)
            db.flush()
            count = 1
            if src.is_folder:
                for ch in db.query(CloudItem).filter(CloudItem.parent_id == src.id).all():
                    if _has_access(db, ch, user):
                        count += _clone_rec(ch, cloned.id, depth + 1)
            else:
                src_p = _disk_path(src)
                if src_p.is_file():
                    shutil.copy2(str(src_p), str(_disk_path(cloned)))
            return count

        copied = 0
        for it in items:
            if it.is_folder and _is_descendant_folder(db, target_id, it.id):
                raise HTTPException(422, f"Ordner „{it.name}“ kann nicht in sich selbst kopiert werden.")
            copied += _clone_rec(it, target_id)
        db.commit()
        return JSONResponse({"ok": True, "copied": copied})

    if action == "zip":
        _require_right(db, user, "can_upload")
        raw_parent = data.get("parent_id")
        parent_id = int(raw_parent) if (raw_parent is not None and str(raw_parent).strip().isdigit()) else None
        raw_zname = str(data.get("zip_name") or "Archiv.zip").strip()[:160]
        if not raw_zname.lower().endswith(".zip"):
            raw_zname += ".zip"
        if not _valid_filename(raw_zname):
            raw_zname = "Archiv.zip"
        final_name = _unique_child_name(db, parent_id, user["owner_key"], raw_zname)

        zip_item = CloudItem(
            name=final_name,
            is_folder=False,
            parent_id=parent_id,
            owner=user["owner_key"],
            perm_type="private",
            file_size=0,
            created_at=datetime.now(),
        )
        db.add(zip_item)
        db.flush()
        zip_path = _disk_path(zip_item)
        written_files = 0

        def _add_to_zip(zf: zipfile.ZipFile, node: CloudItem, rel_prefix: str = "", depth: int = 0) -> None:
            nonlocal written_files
            if depth > 20 or written_files > 2000:
                return
            arc = f"{rel_prefix}/{node.name}".lstrip("/")
            if node.is_folder:
                children = db.query(CloudItem).filter(CloudItem.parent_id == node.id).all()
                if not children:
                    zf.writestr(arc + "/", b"")
                for ch in children:
                    if _has_access(db, ch, user):
                        _add_to_zip(zf, ch, arc, depth + 1)
            else:
                p = _disk_path(node)
                if p.is_file():
                    zf.write(str(p), arcname=arc)
                    written_files += 1

        try:
            with zipfile.ZipFile(str(zip_path), "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for it in items:
                    _add_to_zip(zf, it)
            zip_item.file_size = zip_path.stat().st_size if zip_path.is_file() else 0
            db.commit()
        except Exception as exc:
            db.rollback()
            zip_path.unlink(missing_ok=True)
            raise HTTPException(500, f"ZIP-Erstellung fehlgeschlagen: {exc}")
        return JSONResponse({"ok": True, "item_id": int(zip_item.id), "name": zip_item.name, "files_packed": written_files})

    raise HTTPException(422, "Unbekannte Bulk-Aktion.")


def _safe_zip_member_name(name: str) -> Optional[str]:
    clean = (name or "").replace("\\", "/").lstrip("/")
    if not clean or clean.startswith("../") or "/../" in clean or clean == "..":
        return None
    parts = [p for p in clean.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


@app.get("/api/files/{item_id}/zip/list")
def api_zip_list(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(404, "ZIP-Archiv nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file() or not zipfile.is_zipfile(str(p)):
        raise HTTPException(422, "Diese Datei ist kein gültiges ZIP-Archiv.")
    entries = []
    with zipfile.ZipFile(str(p), "r") as zf:
        for info in zf.infolist()[:2000]:
            safe = _safe_zip_member_name(info.filename)
            if not safe:
                continue
            dt = f"{info.date_time[0]:04d}-{info.date_time[1]:02d}-{info.date_time[2]:02d} {info.date_time[3]:02d}:{info.date_time[4]:02d}"
            ext = Path(safe).suffix.lower()
            entries.append({
                "name": safe,
                "is_dir": info.is_dir(),
                "size": int(info.file_size),
                "compressed_size": int(info.compress_size),
                "modified": dt,
                "previewable": (not info.is_dir()) and ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".md", ".json", ".csv", ".log"),
            })
    return JSONResponse({"ok": True, "name": item.name, "entries": entries}, headers={"Cache-Control": "no-store"})


@app.get("/api/files/{item_id}/zip/entry")
def api_zip_entry(item_id: int, entry: str, request: Request, download: int = 0, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(404, "ZIP-Archiv nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file() or not zipfile.is_zipfile(str(p)):
        raise HTTPException(422, "Kein gültiges ZIP-Archiv.")
    safe = _safe_zip_member_name(entry)
    if not safe:
        raise HTTPException(400, "Ungültiger Archivpfad.")
    with zipfile.ZipFile(str(p), "r") as zf:
        match = next((i for i in zf.infolist() if _safe_zip_member_name(i.filename) == safe and not i.is_dir()), None)
        if not match:
            raise HTTPException(404, "Datei im Archiv nicht gefunden.")
        if match.file_size > 80 * 1024 * 1024:
            raise HTTPException(413, "Datei im Archiv ist zu groß für Direktvorschau (> 80 MB).")
        blob = zf.read(match.filename)
    fname = Path(safe).name
    ext = Path(fname).suffix.lower()
    ctype = MEDIA_TYPES.get(ext) or mimetypes.guess_type(fname)[0] or "application/octet-stream"
    disp = f'attachment; filename="{urllib.parse.quote(fname)}"' if download else f'inline; filename="{urllib.parse.quote(fname)}"'
    return Response(content=blob, media_type=ctype, headers={"Content-Disposition": disp, "Cache-Control": "private, no-store"})


@app.post("/api/files/{item_id}/zip/extract")
async def api_zip_extract(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    _require_right(db, user, "can_upload")
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user):
        raise HTTPException(404, "ZIP-Archiv nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file() or not zipfile.is_zipfile(str(p)):
        raise HTTPException(422, "Kein gültiges ZIP-Archiv.")

    folder_name = _unique_child_name(db, item.parent_id, user["owner_key"], Path(item.name).stem or "Entpackt")
    root_folder = CloudItem(
        name=folder_name,
        is_folder=True,
        parent_id=item.parent_id,
        owner=user["owner_key"],
        perm_type="private",
        file_size=0,
        created_at=datetime.now(),
    )
    db.add(root_folder)
    db.flush()

    folder_cache: Dict[str, int] = {"": root_folder.id}
    extracted = 0
    total_bytes = 0
    max_total_bytes = 500 * 1024 * 1024

    def _ensure_subfolders(parts: List[str]) -> int:
        acc = ""
        parent = root_folder.id
        for seg in parts:
            acc = f"{acc}/{seg}" if acc else seg
            if acc not in folder_cache:
                f_row = CloudItem(
                    name=seg[:180],
                    is_folder=True,
                    parent_id=parent,
                    owner=user["owner_key"],
                    perm_type="private",
                    file_size=0,
                    created_at=datetime.now(),
                )
                db.add(f_row)
                db.flush()
                folder_cache[acc] = f_row.id
            parent = folder_cache[acc]
        return parent

    with zipfile.ZipFile(str(p), "r") as zf:
        for info in zf.infolist():
            if extracted >= 1500:
                break
            safe = _safe_zip_member_name(info.filename)
            if not safe:
                continue
            segs = safe.split("/")
            if info.is_dir():
                _ensure_subfolders(segs)
                continue
            if total_bytes + info.file_size > max_total_bytes:
                raise HTTPException(413, "ZIP-Archiv überschreitet das Entpack-Limit (500 MB).")
            parent_id = _ensure_subfolders(segs[:-1])
            fname = segs[-1][:180]
            blob = zf.read(info.filename)
            total_bytes += len(blob)
            rec = CloudItem(
                name=fname,
                is_folder=False,
                parent_id=parent_id,
                owner=user["owner_key"],
                perm_type="private",
                file_size=len(blob),
                created_at=datetime.now(),
            )
            db.add(rec)
            db.flush()
            _disk_path(rec).write_bytes(blob)
            extracted += 1

    db.commit()
    return JSONResponse({"ok": True, "folder_id": int(root_folder.id), "folder_name": folder_name, "extracted_files": extracted})


# =============================================================================
# NOTIFICATIONS & 2-FACTOR AUTH PUSH API (Android Cloud App & Clients)
# =============================================================================

def _notif_2fa_key(cid: str) -> str:
    return f"notif_2fa:{cid}"


def _cleanup_and_list_2fa(db: Session, user_id: int) -> List[Dict[str, Any]]:
    now = datetime.now()
    out: List[Dict[str, Any]] = []
    rows = db.query(CloudSetting).filter(CloudSetting.key.like("notif_2fa:%")).all()
    dirty = False
    for r in rows:
        try:
            d = json.loads(r.value or "{}")
        except Exception:
            continue
        exp_str = str(d.get("expires_at") or "")
        try:
            exp_dt = datetime.fromisoformat(exp_str)
        except Exception:
            exp_dt = now
        if now > exp_dt and d.get("status") == "pending":
            d["status"] = "expired"
            r.value = json.dumps(d)
            dirty = True
        if int(d.get("user_id") or 0) == int(user_id) and d.get("status") == "pending":
            out.append(d)
    if dirty:
        db.commit()
    out.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return out


@app.get("/api/notifications/pending")
def api_notifications_pending(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    twofa = _cleanup_and_list_2fa(db, int(user["id"]))
    q_row = db.get(CloudSetting, f"notif_queue:{int(user['id'])}")
    alerts: List[Dict[str, Any]] = []
    if q_row and q_row.value:
        try:
            alerts = [a for a in json.loads(q_row.value) if isinstance(a, dict) and not a.get("read")]
        except Exception:
            alerts = []
    return JSONResponse(
        {
            "twofa": twofa,
            "alerts": alerts[:50],
            "server_time": datetime.now().isoformat(timespec="seconds"),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/notifications/2fa/create")
async def api_notifications_2fa_create(request: Request, db: Session = Depends(get_db)):
    """Erstellt eine 2FA-Bestätigungsanfrage (intern über SSO-Secret oder vom angemeldeten Benutzer z.B. als Test)."""
    data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    auth = (request.headers.get("authorization") or "").strip()
    internal_ok = False
    if auth.startswith("Bearer "):
        tok = auth[7:].strip()
        for candidate in (os.getenv("SAL_SESSION_SECRET", ""), SSO_SECRET):
            if candidate and hmac.compare_digest(candidate.strip(), tok):
                internal_ok = True
                break
    if internal_ok and data.get("user_id"):
        target_uid = int(data["user_id"])
    else:
        u = _require_user(request, db)
        target_uid = int(u["id"])
    cid = secrets.token_urlsafe(12)
    code = f"{secrets.randbelow(900000) + 100000}"
    now = datetime.now()
    expires = now + timedelta(minutes=max(1, min(15, int(data.get("ttl_minutes") or 5))))
    payload = {
        "id": cid,
        "user_id": target_uid,
        "code": str(data.get("code") or code),
        "app_name": str(data.get("app_name") or "SAL Cloud Login")[:80],
        "device": str(data.get("device") or request.headers.get("user-agent", "Unbekanntes Gerät"))[:120],
        "ip": str(data.get("ip") or (request.client.host if request.client else ""))[:64],
        "message": str(data.get("message") or "Bitte Anmeldung bestätigen")[:200],
        "status": "pending",
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": expires.isoformat(timespec="seconds"),
    }
    row = CloudSetting(key=_notif_2fa_key(cid), value=json.dumps(payload))
    db.merge(row)
    db.commit()
    return JSONResponse({"ok": True, "challenge": payload}, headers={"Cache-Control": "no-store"})


@app.post("/api/notifications/2fa/{challenge_id}/respond")
async def api_notifications_2fa_respond(challenge_id: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.get(CloudSetting, _notif_2fa_key(challenge_id))
    if not row or not row.value:
        raise HTTPException(404, "2FA-Anfrage nicht gefunden.")
    d = json.loads(row.value)
    if int(d.get("user_id") or 0) != int(user["id"]):
        raise HTTPException(403, "Nicht berechtigt.")
    data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    decision = str(data.get("decision") or "").strip().lower()
    if decision not in ("approve", "deny"):
        raise HTTPException(422, "decision muss 'approve' oder 'deny' sein.")
    d["status"] = "approved" if decision == "approve" else "denied"
    d["responded_at"] = datetime.now().isoformat(timespec="seconds")
    row.value = json.dumps(d)
    db.commit()
    return JSONResponse({"ok": True, "status": d["status"], "challenge": d})


@app.get("/api/notifications/2fa/{challenge_id}/status")
def api_notifications_2fa_status(challenge_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CloudSetting, _notif_2fa_key(challenge_id))
    if not row or not row.value:
        raise HTTPException(404, "2FA-Anfrage nicht gefunden.")
    d = json.loads(row.value)
    try:
        if d.get("status") == "pending" and datetime.now() > datetime.fromisoformat(str(d.get("expires_at") or "")):
            d["status"] = "expired"
            row.value = json.dumps(d)
            db.commit()
    except Exception:
        pass
    return JSONResponse({"id": challenge_id, "status": d.get("status", "expired"), "expires_at": d.get("expires_at")})


# =============================================================================
# WINDOWS CLOUD CLIENT — DEVICE AUTH & CHUNKED RESUMABLE SYNC API
# =============================================================================

CHUNKS_DIR = CLOUD_DIR / "_chunks"
CHUNKS_DIR.mkdir(parents=True, exist_ok=True)


def _mint_client_token(db: Session, user: Dict[str, Any], device_name: str) -> str:
    raw = "salc_" + secrets.token_urlsafe(36)
    tok_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    meta = {
        "user_id": int(user["id"]),
        "username": str(user["username"]),
        "role": str(user.get("role") or "user"),
        "device": str(device_name or "Windows Client")[:100],
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    db.merge(CloudSetting(key=f"client_token:{tok_hash}", value=json.dumps(meta)))
    db.commit()
    return raw


def _resolve_sync_profile(user: Dict[str, Any], profile_key: str, prefix: str) -> Dict[str, Any]:
    profiles = _owned_profiles_for_account(user, prefix)
    if not profile_key or profile_key in ("user", "personal", user["username"], f"user:{user['id']}"):
        return profiles[0]
    for p in profiles:
        if profile_key == p["owner_key"] or profile_key in _profile_owner_keys(p) or profile_key == f"{p['type']}:{p['id']}":
            return p
    raise HTTPException(403, f"Profil '{profile_key}' gehört nicht zu deinem Konto.")


@app.get("/api/client/auth/start")
def api_client_auth_start(request: Request, redirect_port: int = 0, device: str = "SAL Cloud Windows", db: Session = Depends(get_db)):
    prefix = _base_prefix(request)
    if redirect_port < 1024 or redirect_port > 65535:
        raise HTTPException(422, "Ungültiger lokaler Callback-Port.")
    real = _real_user(request, db)
    if not real:
        request.session["client_auth_port"] = int(redirect_port)
        request.session["client_auth_device"] = str(device)[:100]
        return RedirectResponse((prefix or "") + "/sso/start", status_code=303)
    token = _mint_client_token(db, real, device)
    qs = urllib.parse.urlencode({
        "token": token,
        "username": real["username"],
        "display_name": real.get("display_name") or real["username"],
    })
    return RedirectResponse(f"http://127.0.0.1:{int(redirect_port)}/callback?{qs}", status_code=303)


@app.post("/api/client/token")
async def api_client_create_token(request: Request, db: Session = Depends(get_db)):
    """Erstellt einen App-/Geräte-Token für den Windows Cloud Client oder die Android App."""
    user = _require_user(request, db)
    data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    device = str(data.get("device") or "SAL Cloud Client")[:100]
    token = _mint_client_token(db, user, device)
    return JSONResponse({"ok": True, "token": token, "username": user["username"]})


@app.get("/api/sync/profiles")
def api_sync_profiles(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prefix = _base_prefix(request)
    profiles = _owned_profiles_for_account(user, prefix)
    return JSONResponse({"profiles": profiles, "username": user["username"]}, headers={"Cache-Control": "no-store"})


@app.get("/api/sync/tree")
def api_sync_tree(request: Request, profile: str = "", db: Session = Depends(get_db)):
    user = _require_user(request, db)
    prof = _resolve_sync_profile(user, profile, _base_prefix(request))
    okeys = _profile_owner_keys(prof)
    rows = (
        db.query(CloudItem)
        .filter(CloudItem.owner.in_(okeys))
        .order_by(CloudItem.is_folder.desc(), CloudItem.id.asc())
        .all()
    )
    items = []
    for itm in rows:
        mtime = 0
        if not itm.is_folder:
            p = _disk_path(itm)
            try:
                mtime = int(p.stat().st_mtime) if p.is_file() else 0
            except OSError:
                mtime = 0
        if not mtime and itm.created_at:
            try:
                mtime = int(itm.created_at.timestamp())
            except Exception:
                mtime = 0
        items.append({
            "id": int(itm.id),
            "parent_id": int(itm.parent_id) if itm.parent_id is not None else None,
            "name": itm.name,
            "is_folder": bool(itm.is_folder),
            "size": int(itm.file_size or 0),
            "mtime": mtime,
            "owner": itm.owner,
        })
    return JSONResponse({"profile": prof, "items": items}, headers={"Cache-Control": "no-store"})


@app.post("/api/sync/folders")
async def api_sync_create_folder(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    prof = _resolve_sync_profile(user, str(data.get("profile") or ""), _base_prefix(request))
    name = str(data.get("name") or "")
    if not _valid_filename(name):
        raise HTTPException(422, "Ungültiger Ordnername.")
    parent_id = data.get("parent_id")
    okeys = set(_profile_owner_keys(prof))
    if parent_id is not None:
        parent = db.get(CloudItem, int(parent_id))
        if not parent or not parent.is_folder or parent.owner not in okeys:
            raise HTTPException(404, "Zielordner nicht gefunden.")
        parent_id = int(parent.id)
    existing = (
        db.query(CloudItem)
        .filter(CloudItem.owner.in_(list(okeys)), CloudItem.parent_id == parent_id, CloudItem.name == name, CloudItem.is_folder == True)  # noqa: E712
        .first()
    )
    if existing:
        return JSONResponse({"ok": True, "id": int(existing.id), "name": existing.name, "parent_id": existing.parent_id})
    item = CloudItem(
        name=name,
        is_folder=True,
        parent_id=parent_id,
        owner=prof["owner_key"],
        perm_type="private",
        file_size=0,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return JSONResponse({"ok": True, "id": int(item.id), "name": item.name, "parent_id": item.parent_id})


@app.post("/api/sync/upload/init")
async def api_sync_upload_init(request: Request, db: Session = Depends(get_db)):
    """Initialisiert einen Chunked Upload für beliebig große Dateien & Sonderzeichen-Dateinamen."""
    user = _require_user(request, db)
    data = await request.json()
    prof = _resolve_sync_profile(user, str(data.get("profile") or ""), _base_prefix(request))
    name = str(data.get("name") or "")
    if not _valid_filename(name):
        raise HTTPException(422, "Ungültiger Dateiname.")
    parent_id = data.get("parent_id")
    okeys = set(_profile_owner_keys(prof))
    if parent_id is not None:
        parent = db.get(CloudItem, int(parent_id))
        if not parent or not parent.is_folder or parent.owner not in okeys:
            raise HTTPException(404, "Zielordner nicht gefunden.")
        parent_id = int(parent.id)
    total_size = max(0, int(data.get("total_size") or 0))
    chunk_size = max(256 * 1024, min(32 * 1024 * 1024, int(data.get("chunk_size") or (8 * 1024 * 1024))))
    upload_id = secrets.token_urlsafe(18)
    up_dir = CHUNKS_DIR / upload_id
    up_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "upload_id": upload_id,
        "user_id": int(user["id"]),
        "profile_owner_key": prof["owner_key"],
        "profile_owner_keys": list(okeys),
        "parent_id": parent_id,
        "name": name,
        "total_size": total_size,
        "chunk_size": chunk_size,
        "expected_sha256": str(data.get("sha256") or "").strip().lower(),
        "item_id": int(data["item_id"]) if data.get("item_id") else None,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    (up_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return JSONResponse({"ok": True, "upload_id": upload_id, "chunk_size": chunk_size})


@app.put("/api/sync/upload/{upload_id}/chunk/{index}")
async def api_sync_upload_chunk(upload_id: str, index: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,64}", upload_id) or index < 0:
        raise HTTPException(422, "Ungültige Upload-ID oder Chunk-Index.")
    up_dir = CHUNKS_DIR / upload_id
    meta_path = up_dir / "meta.json"
    if not meta_path.is_file():
        raise HTTPException(404, "Upload-Sitzung nicht gefunden.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if int(meta.get("user_id") or 0) != int(user["id"]):
        raise HTTPException(403, "Nicht berechtigt.")
    chunk_path = up_dir / f"chunk_{index:08d}.part"
    written = 0
    with chunk_path.open("wb") as fh:
        async for blk in request.stream():
            if blk:
                fh.write(blk)
                written += len(blk)
    return JSONResponse({"ok": True, "index": index, "bytes": written})


@app.post("/api/sync/upload/{upload_id}/complete")
async def api_sync_upload_complete(upload_id: str, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,64}", upload_id):
        raise HTTPException(422, "Ungültige Upload-ID.")
    up_dir = CHUNKS_DIR / upload_id
    meta_path = up_dir / "meta.json"
    if not meta_path.is_file():
        raise HTTPException(404, "Upload-Sitzung nicht gefunden.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if int(meta.get("user_id") or 0) != int(user["id"]):
        raise HTTPException(403, "Nicht berechtigt.")

    okeys = set(meta.get("profile_owner_keys") or [meta["profile_owner_key"]])
    item: Optional[CloudItem] = None
    if meta.get("item_id"):
        cand = db.get(CloudItem, int(meta["item_id"]))
        if cand and not cand.is_folder and cand.owner in okeys:
            item = cand
    if not item:
        item = (
            db.query(CloudItem)
            .filter(
                CloudItem.owner.in_(list(okeys)),
                CloudItem.parent_id == meta.get("parent_id"),
                CloudItem.name == meta["name"],
                CloudItem.is_folder == False,  # noqa: E712
            )
            .first()
        )
    if not item:
        item = CloudItem(
            name=meta["name"],
            is_folder=False,
            parent_id=meta.get("parent_id"),
            owner=meta["profile_owner_key"],
            perm_type="private",
            file_size=0,
        )
        db.add(item)
        db.commit()
        db.refresh(item)

    dest = _disk_path(item)
    tmp_dest = dest.with_name(dest.name + f".{secrets.token_hex(4)}.tmp")
    chunk_files = sorted(up_dir.glob("chunk_*.part"))
    h = hashlib.sha256()
    total_written = 0
    try:
        with tmp_dest.open("wb") as out_f:
            for cf in chunk_files:
                with cf.open("rb") as in_f:
                    while True:
                        buf = in_f.read(1024 * 1024)
                        if not buf:
                            break
                        out_f.write(buf)
                        h.update(buf)
                        total_written += len(buf)
        digest = h.hexdigest()
        expected = meta.get("expected_sha256") or ""
        if expected and digest != expected:
            tmp_dest.unlink(missing_ok=True)
            raise HTTPException(409, "SHA-256 Prüfsumme stimmt nicht überein.")
        os.replace(str(tmp_dest), str(dest))
    finally:
        tmp_dest.unlink(missing_ok=True)
        shutil.rmtree(str(up_dir), ignore_errors=True)

    item.file_size = total_written
    db.commit()
    return JSONResponse({
        "ok": True,
        "id": int(item.id),
        "name": item.name,
        "parent_id": item.parent_id,
        "size": total_written,
        "sha256": digest,
        "mtime": int(dest.stat().st_mtime),
    })


@app.get("/api/sync/files/{item_id}/download")
def api_sync_download(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.is_folder or not _has_access(db, item, user, allow_other_own_profiles=True):
        raise HTTPException(404, "Datei nicht gefunden.")
    p = _disk_path(item)
    if not p.is_file():
        raise HTTPException(404, "Datei fehlt auf dem Datenträger.")
    return FileResponse(str(p), filename=item.name)


@app.delete("/api/sync/items/{item_id}")
def api_sync_delete_item(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    item = db.get(CloudItem, item_id)
    if not item or item.owner not in _all_account_owner_keys(user):
        raise HTTPException(404, "Element nicht gefunden.")

    def _del(node: CloudItem):
        if node.is_folder:
            for ch in db.query(CloudItem).filter(CloudItem.parent_id == node.id).all():
                _del(ch)
        else:
            p = _disk_path(node)
            if p.is_file():
                p.unlink(missing_ok=True)
        db.query(CloudFavorite).filter(CloudFavorite.item_id == node.id).delete()
        db.query(CloudShare).filter(CloudShare.item_id == node.id).delete()
        db.delete(node)

    _del(item)
    db.commit()
    return JSONResponse({"ok": True})


@app.get("/api/downloads/windows-client")
def api_download_windows_client():
    for cand in (
        Path("/app/app-downloads/SAL-Cloud-Setup.exe"),
        Path(__file__).resolve().parent.parent / "app-downloads" / "SAL-Cloud-Setup.exe",
        Path(__file__).resolve().parent / "windows-client" / "dist" / "SAL-Cloud-Setup.exe",
    ):
        if cand.is_file():
            return FileResponse(str(cand), filename="SAL-Cloud-Setup.exe", media_type="application/octet-stream")
    raise HTTPException(404, "Windows Cloud Client Installer noch nicht bereitgestellt.")


# =============================================================================
# PASSWORT-MANAGER (teilt verschlüsselten Tresor mit SAL Backend & Firefox-Addon)
# =============================================================================

def _pw_cipher():
    if Fernet is None:
        raise HTTPException(503, "Passwortspeicher (cryptography) ist nicht installiert.")
    secret = (os.getenv("SECRET_SALT") or os.getenv("SAL_SESSION_SECRET") or "").strip()
    if len(secret) < 16:
        raise HTTPException(503, "Passwortspeicher ist nicht konfiguriert.")
    key = base64.urlsafe_b64encode(hashlib.sha256(("sal-password-vault:" + secret).encode("utf-8")).digest())
    return Fernet(key)


def _pw_decrypt(token_val: Optional[str]) -> str:
    if not token_val:
        return ""
    try:
        return _pw_cipher().decrypt(str(token_val).encode("utf-8")).decode("utf-8")
    except Exception:
        return ""


def _pw_encrypt(plain: str) -> str:
    if not plain:
        return ""
    return _pw_cipher().encrypt(plain.encode("utf-8")).decode("utf-8")


def _compute_totp(secret_str: str) -> Optional[Dict[str, Any]]:
    raw = re.sub(r"[\s-]+", "", str(secret_str or "")).upper()
    if not raw:
        return None
    if raw.startswith("OTPAUTH://"):
        m = re.search(r"[?&]secret=([A-Z2-7=]+)", raw, re.IGNORECASE)
        if not m:
            return None
        raw = m.group(1).upper()
    pad = (-len(raw)) % 8
    try:
        key = base64.b32decode(raw + ("=" * pad), casefold=True)
        now = int(time.time())
        counter = now // 30
        rem = 30 - (now % 30)
        msg = struct.pack(">Q", counter)
        digest = hmac.new(key, msg, hashlib.sha1).digest()
        off = digest[-1] & 0x0F
        code_int = (struct.unpack(">I", digest[off : off + 4])[0] & 0x7FFFFFFF) % 1000000
        return {"code": f"{code_int:06d}", "remaining": rem}
    except Exception:
        return None


def _serialize_pw_entry(e: PasswordEntry) -> Dict[str, Any]:
    totp_secret = _pw_decrypt(e.totp_encrypted)
    totp_live = _compute_totp(totp_secret) if totp_secret else None
    return {
        "id": int(e.id),
        "folder_id": int(e.folder_id) if e.folder_id is not None else None,
        "name": e.name or "",
        "username": e.username or "",
        "password": _pw_decrypt(e.password_encrypted),
        "totp": totp_secret,
        "totp_code": totp_live["code"] if totp_live else "",
        "totp_remaining": totp_live["remaining"] if totp_live else 0,
        "uri": e.uri or "",
        "notes": e.notes or "",
        "custom_fields": e.custom_fields if isinstance(e.custom_fields, list) else [],
        "favorite": bool(e.favorite),
        "updated_at": e.updated_at.isoformat() if e.updated_at else "",
    }


@app.get("/api/passwords")
def api_passwords_list(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    folders = db.query(PasswordFolder).filter(PasswordFolder.owner_id == uid).order_by(PasswordFolder.name.asc()).all()
    entries = (
        db.query(PasswordEntry)
        .filter(PasswordEntry.owner_id == uid)
        .order_by(PasswordEntry.favorite.desc(), PasswordEntry.name.asc())
        .all()
    )
    return JSONResponse(
        {
            "folders": [{"id": int(f.id), "name": f.name} for f in folders],
            "entries": [_serialize_pw_entry(e) for e in entries],
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/passwords")
async def api_passwords_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    data = await request.json()
    name = str(data.get("name") or "").strip()[:200]
    if not name:
        raise HTTPException(422, "Bitte einen Namen für den Eintrag angeben.")
    folder_id = data.get("folder_id")
    if folder_id:
        f = db.get(PasswordFolder, int(folder_id))
        if not f or int(f.owner_id) != uid:
            raise HTTPException(404, "Ordner nicht gefunden.")
        folder_id = int(f.id)
    else:
        folder_id = None
    entry = PasswordEntry(
        owner_id=uid,
        folder_id=folder_id,
        name=name,
        username=str(data.get("username") or "").strip()[:320],
        password_encrypted=_pw_encrypt(str(data.get("password") or "")),
        totp_encrypted=_pw_encrypt(str(data.get("totp") or "").strip()),
        uri=str(data.get("uri") or "").strip()[:2048],
        notes=str(data.get("notes") or "")[:10000],
        custom_fields=data.get("custom_fields") if isinstance(data.get("custom_fields"), list) else [],
        favorite=1 if data.get("favorite") else 0,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return JSONResponse({"ok": True, "entry": _serialize_pw_entry(entry)}, headers={"Cache-Control": "no-store"})


@app.put("/api/passwords/{entry_id}")
async def api_passwords_update(entry_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    entry = db.get(PasswordEntry, entry_id)
    if not entry or int(entry.owner_id) != uid:
        raise HTTPException(404, "Eintrag nicht gefunden.")
    data = await request.json()
    if "name" in data:
        nm = str(data.get("name") or "").strip()[:200]
        if not nm:
            raise HTTPException(422, "Name darf nicht leer sein.")
        entry.name = nm
    if "username" in data:
        entry.username = str(data.get("username") or "").strip()[:320]
    if "password" in data:
        entry.password_encrypted = _pw_encrypt(str(data.get("password") or ""))
    if "totp" in data:
        entry.totp_encrypted = _pw_encrypt(str(data.get("totp") or "").strip())
    if "uri" in data:
        entry.uri = str(data.get("uri") or "").strip()[:2048]
    if "notes" in data:
        entry.notes = str(data.get("notes") or "")[:10000]
    if "favorite" in data:
        entry.favorite = 1 if data.get("favorite") else 0
    if "folder_id" in data:
        fid = data.get("folder_id")
        if fid:
            f = db.get(PasswordFolder, int(fid))
            if not f or int(f.owner_id) != uid:
                raise HTTPException(404, "Ordner nicht gefunden.")
            entry.folder_id = int(f.id)
        else:
            entry.folder_id = None
    entry.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(entry)
    return JSONResponse({"ok": True, "entry": _serialize_pw_entry(entry)}, headers={"Cache-Control": "no-store"})


@app.delete("/api/passwords/{entry_id}")
def api_passwords_delete(entry_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    entry = db.get(PasswordEntry, entry_id)
    if not entry or int(entry.owner_id) != int(user["id"]):
        raise HTTPException(404, "Eintrag nicht gefunden.")
    db.delete(entry)
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/api/passwords/folders")
async def api_passwords_folder_create(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    data = await request.json()
    name = str(data.get("name") or "").strip()[:100]
    if not name:
        raise HTTPException(422, "Bitte einen Ordnernamen angeben.")
    f = PasswordFolder(owner_id=int(user["id"]), name=name)
    db.add(f)
    db.commit()
    db.refresh(f)
    return JSONResponse({"ok": True, "folder": {"id": int(f.id), "name": f.name}})


@app.delete("/api/passwords/folders/{folder_id}")
def api_passwords_folder_delete(folder_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    uid = int(user["id"])
    f = db.get(PasswordFolder, folder_id)
    if not f or int(f.owner_id) != uid:
        raise HTTPException(404, "Ordner nicht gefunden.")
    db.query(PasswordEntry).filter(PasswordEntry.owner_id == uid, PasswordEntry.folder_id == f.id).update({"folder_id": None})
    db.delete(f)
    db.commit()
    return JSONResponse({"ok": True})


from sal_seo_suite import (
    SEO_SETTING_KEY as _SEO_SETTING_KEY,
    build_jsonld_webapp as _seo_build_webapp,
    build_jsonld_website as _seo_build_website,
    build_seo_head_html as _seo_build_head,
    inject_into_html as _seo_inject,
    install_fastapi_seo_routes as _install_cloud_seo_routes,
    resolve_base_url as _seo_resolve_base,
)


def _cloud_seo_load() -> Dict[str, Any]:
    db = SessionLocal()
    try:
        row = db.get(CloudSetting, _SEO_SETTING_KEY)
        if row and row.value:
            return json.loads(row.value)
    except Exception:
        pass
    finally:
        db.close()
    return {}


def _cloud_seo_save(cfg: Dict[str, Any]) -> None:
    db = SessionLocal()
    try:
        payload = json.dumps(cfg, ensure_ascii=False)
        row = db.get(CloudSetting, _SEO_SETTING_KEY)
        if row:
            row.value = payload
        else:
            db.add(CloudSetting(key=_SEO_SETTING_KEY, value=payload))
        db.commit()
    finally:
        db.close()


def _cloud_seo_require_admin(request: Request):
    db = SessionLocal()
    try:
        return _require_admin(request, db)
    finally:
        db.close()


CLOUD_SEO_HANDLE = _install_cloud_seo_routes(
    app,
    platform_name="SAL Cloud",
    platform_defaults={
        "site_name": "SAL Cloud",
        "default_title": "SAL Cloud – Dateien, Kalender, Kontakte & Freigaben",
        "default_description": "Sichere Cloud-Plattform der SAL Suite für Dateien, Dokumente, Kalender und Freigaben.",
        "canonical_base_url": f"{SAL_PUBLIC_URL}/SALCloud" if SAL_PUBLIC_URL else "",
        "og_badge_text": "SAL Cloud",
        "og_accent_color": "#38bdf8",
        "hub_title": "SAL Cloud – Link-Hub",
    },
    load_config=_cloud_seo_load,
    save_config=_cloud_seo_save,
    require_admin=_cloud_seo_require_admin,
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