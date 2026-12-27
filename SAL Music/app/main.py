from __future__ import annotations
from sqlalchemy import and_

import html
import hashlib
from contextlib import nullcontext
import mimetypes
import hmac
import json
import logging
import os
import re
import secrets
import uuid
import jwt
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from io import BytesIO
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps, UnidentifiedImageError
from mutagen import File as MutagenFile
from mutagen import MutagenError
from pwdlib import PasswordHash
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, inspect, or_, select, text, update
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FormUploadFile
from starlette.middleware.sessions import SessionMiddleware

from app.db import Base, SessionLocal, engine
from app.models import ProfileApiKey, AgencyArtistLink, AgencyMembership, AgencyReleaseLink, AgencyTrackLink, AgencyUserLink, Album, AlbumComment, AlbumParticipant, AlbumLabel, TrackParticipant, Artist, ArtistAccount, ArtistProfileSubscription, ArtistSubscription, Download, Favorite, Label, LabelManager, Playlist, PlaylistShare, PlaylistTrack, RoadmapItem, SiteSettings, Track, TrackComment, TrackDislike, User


BASE_DIR = Path(__file__).resolve().parent
AUDIO_DIR = Path(os.environ.get("AUDIO_DIR", "data/audio")).resolve()
ARTIST_IMAGE_DIR = Path(os.environ.get("ARTIST_IMAGE_DIR", "data/artists")).resolve()
AGENCY_RELEASE_AUDIO_DIR = Path(os.environ.get("AGENCY_RELEASE_AUDIO_DIR", "")).resolve() if os.environ.get("AGENCY_RELEASE_AUDIO_DIR") else None
INFO_DIR = AUDIO_DIR / '.info'
CHANGELOG_FILE = INFO_DIR / 'CHANGELOG.md'
ROADMAP_FILE = INFO_DIR / 'ROADMAP.md'
MAX_AUDIO_BYTES = 24 * 1024**3
MAX_BATCH_BYTES = 24 * 1024**3
MAX_BATCH_FILES = 30
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
ALLOWED_EXTENSIONS = {".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac"}
PASSWORD_HASHER = PasswordHash.recommended()
SITE_NAME = os.environ.get("SITE_NAME", "SAL Music")
SITE_FOOTER = os.environ.get("SITE_FOOTER", "SAL Music – Musik für alle")
logger = logging.getLogger(__name__)
IMPRESSUM_TEXT = os.environ.get(
    "IMPRESSUM_TEXT", "Bitte Impressumsangaben in der .env-Konfiguration ergänzen."
)
SESSION_SECRET = os.environ.get("SESSION_SECRET")
if not SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET muss gesetzt sein. Starte SAL Music über Docker Compose.")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
ARTIST_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
app = FastAPI(title=SITE_NAME)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    https_only=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
)
from starlette.middleware.cors import CORSMiddleware
app.add_middleware(CORSMiddleware, allow_origins=[os.environ.get("SAL_VIDEO_BROWSER_ORIGIN", "https://videos.sal-sys.de").rstrip("/")], allow_credentials=True, allow_methods=["GET", "POST"], allow_headers=["X-Requested-With", "Content-Type"])
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def get_db(request: Request):
    db = SessionLocal()
    request.state.music_db = db
    try:
        yield db
    finally:
        request.state.music_db = None
        db.close()


DbSession = Annotated[Session, Depends(get_db, scope="function")]


class AgencyArtistPayload(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    bio: str = Field(default="", max_length=12000)
    about_text: str = Field(default="", max_length=12000)
    website_url: str = Field(default="", max_length=500)
    instagram_url: str = Field(default="", max_length=500)
    youtube_url: str = Field(default="", max_length=500)
    tiktok_url: str = Field(default="", max_length=500)
    spotify_url: str = Field(default="", max_length=500)
    soundcloud_url: str = Field(default="", max_length=500)
    video_channel_id: int | None = Field(default=None, ge=1)


class AgencyTrackPayload(BaseModel):
    external_id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    position: int = Field(ge=1, le=9999)
    source_filename: str = Field(default="", max_length=80)
    source_cover_url: str = Field(default="", max_length=2048)
    show_in_video: bool = True


class AgencyReleasePayload(BaseModel):
    external_id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    release_type: str = Field(default="single", pattern="^(single|ep|album)$")
    release_date: str = Field(default="", max_length=10)
    tracks: list[AgencyTrackPayload] = Field(default_factory=list, max_length=30)


class AgencyReleaseManifest(BaseModel):
    releases: list[AgencyReleasePayload] = Field(default_factory=list, max_length=100)


class AgencyCatalogTrackEdit(BaseModel):
    access_level: str | None = Field(default=None, pattern="^(public|premium|vip)$")
    early_days: int | None = Field(default=None, ge=0, le=366)
    early_group: str | None = Field(default=None, pattern="^(premium|vip)$")
    is_technical: bool | None = None
    technical_vip_only: bool | None = None
    artist_id: int = Field(ge=1)
    title: str = Field(max_length=200)
    genre: str = Field(default="", max_length=100)
    lyrics: str = Field(default="", max_length=30000)
    release_date: str = Field(default="", max_length=10)
    album_id: int | None = Field(default=None, ge=1)
    download_allowed: bool = False
    status: str | None = Field(default=None, max_length=20)
    track_number: int | None = Field(default=None, ge=0, le=999)
    disc_number: int | None = Field(default=None, ge=1, le=99)
    version: str | None = Field(default=None, max_length=120)
    isrc: str | None = Field(default=None, max_length=32)
    explicit_content: bool | None = None
    is_instrumental: bool | None = None
    language: str | None = Field(default=None, max_length=40)
    preview_start_sec: int | None = Field(default=None, ge=0, le=3600)
    composers: str | None = Field(default=None, max_length=300)
    lyricists: str | None = Field(default=None, max_length=300)
    featuring_artists: str | None = Field(default=None, max_length=300)
    ai_used: bool | None = None


class AgencyCatalogAlbumEdit(BaseModel):
    release_type: str | None = Field(default=None, pattern="^(album|ep|single)$")
    access_level: str | None = Field(default=None, pattern="^(public|premium|vip)$")
    early_days: int | None = Field(default=None, ge=0, le=366)
    early_group: str | None = Field(default=None, pattern="^(premium|vip)$")
    is_technical: bool | None = None
    technical_vip_only: bool | None = None
    artist_id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    release_date: str = Field(default="", max_length=20)
    description: str = Field(default="", max_length=5000)
    version: str | None = Field(default=None, max_length=120)
    original_release_date: str | None = Field(default=None, max_length=20)
    upc_ean: str | None = Field(default=None, max_length=32)
    label_name: str | None = Field(default=None, max_length=150)
    c_line: str | None = Field(default=None, max_length=200)
    p_line: str | None = Field(default=None, max_length=200)
    primary_genre: str | None = Field(default=None, max_length=100)
    secondary_genre: str | None = Field(default=None, max_length=100)
    language: str | None = Field(default=None, max_length=40)
    apply_track_metadata: bool = False
    bulk_overwrite_existing: bool = False
    bulk_composers: str | None = Field(default=None, max_length=300)
    bulk_lyricists: str | None = Field(default=None, max_length=300)
    bulk_featuring_artists: str | None = Field(default=None, max_length=300)
    bulk_preview_start_sec: int | None = Field(default=None, ge=0, le=3600)
    bulk_explicit_content: bool | None = None
    bulk_is_instrumental: bool | None = None
    bulk_ai_used: bool | None = None


class AgencyCatalogAlbumCreate(BaseModel):
    artist_id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    release_type: str = Field(default="single", max_length=16)
    release_date: str = Field(default="", max_length=20)
    description: str = Field(default="", max_length=5000)
    version: str = Field(default="", max_length=120)
    original_release_date: str = Field(default="", max_length=20)
    upc_ean: str = Field(default="", max_length=32)
    label_name: str = Field(default="", max_length=150)
    c_line: str = Field(default="", max_length=200)
    p_line: str = Field(default="", max_length=200)
    primary_genre: str = Field(default="", max_length=100)
    secondary_genre: str = Field(default="", max_length=100)
    language: str = Field(default="Deutsch", max_length=40)


class AgencyCatalogReviewPayload(BaseModel):
    artist_id: int = Field(ge=1)
    action: str = Field(max_length=32)
    track_id: int | None = Field(default=None, ge=1)
    album_id: int | None = Field(default=None, ge=1)
    reason: str = Field(default="", max_length=2000)

class AgencyLabelUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    description: str = Field(default='', max_length=12000)
    website_url: str = Field(default='', max_length=500)

class AgencyUserUpdate(BaseModel):
    role: str | None = None
    membership: str | None = None
    status: str | None = None
    username: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=254)
    password: str = Field(default='', max_length=200)


class AgencyAdminArtistUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    real_name: str | None = Field(default=None, max_length=150)
    handle: str | None = Field(default=None, max_length=40)
    country: str | None = Field(default=None, max_length=8)
    bio: str | None = Field(default=None, max_length=5000)
    about_text: str | None = Field(default=None, max_length=10000)
    website_url: str | None = Field(default=None, max_length=500)
    instagram_url: str | None = Field(default=None, max_length=500)
    youtube_url: str | None = Field(default=None, max_length=500)
    tiktok_url: str | None = Field(default=None, max_length=500)
    spotify_url: str | None = Field(default=None, max_length=500)
    soundcloud_url: str | None = Field(default=None, max_length=500)
    social_fanpage_url: str | None = Field(default=None, max_length=500)


class VideoChannelAssignment(BaseModel):
    channel_id: int = Field(ge=0)

def agency_label_for_user(request: Request, db: Session, agency_user_id: int):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    link = db.get(AgencyUserLink, agency_user_id)
    labels = labels_for_user(db, link.music_user_id) if link else []
    primary = next((label for label in labels if label.linked_user_id == link.music_user_id), None) if link else None
    label = primary or (labels[0] if len(labels) == 1 else None)
    if not label and len(labels) > 1:
        raise HTTPException(409, 'Mehrere Labels zugeordnet; bitte das gewünschte Label in SAL Music verwalten.')
    if not label:
        raise HTTPException(404, 'Kein Label mit diesem Suite-Konto verknüpft.')
    return label

@app.get('/api/agency/v1/labels/by-user/{agency_user_id}')
def get_agency_label(agency_user_id: int, request: Request, db: DbSession):
    label = agency_label_for_user(request, db, agency_user_id)
    artists = db.scalars(select(Artist).where(Artist.label_id == label.id).order_by(Artist.name)).all()
    tracks = db.scalars(select(Track).join(Artist, Track.artist_id == Artist.id).where(Artist.label_id == label.id).order_by(Track.title)).all()
    return {'id':label.id, 'name':label.name, 'description':label.description or '', 'website_url':label.website_url or '',
            'artists':[{'id':a.id,'name':a.name} for a in artists], 'tracks':[{'id':t.id,'title':t.title} for t in tracks]}

@app.put('/api/agency/v1/labels/by-user/{agency_user_id}')
def update_agency_label(agency_user_id: int, payload: AgencyLabelUpdate, request: Request, db: DbSession):
    label = agency_label_for_user(request, db, agency_user_id)
    if not payload.name.strip():
        raise HTTPException(422, 'Bitte einen Labelnamen eingeben.')
    label.name = payload.name.strip()
    label.description = payload.description.strip()
    label.website_url = safe_http_url(payload.website_url, 'Label-Website') if payload.website_url.strip() else None
    db.commit()
    return {'ok':True}

@app.get('/api/federation/music')
def federation_music_catalog(q: str = ''):
    """Lädt föderierte Artists & Tracks von Partner-Instanzen (direkt abspielbar ohne Umleitung)."""
    try:
        with httpx.Client(timeout=4.0, trust_env=False) as client:
            r = client.get('http://sal-backend:8000/internal/federation/remote-catalog')
            if r.status_code == 200:
                d = r.json()
                ql = (q or '').strip().lower()
                artists = [a for a in d.get('music_artists', []) if not ql or ql in str(a.get('name', '')).lower() or ql in str(a.get('instance', '')).lower()]
                tracks = [
                    {**t, 'stream_url': '/SALBackend' + str(t.get('proxy_stream_url') or '')}
                    for t in d.get('music_tracks', [])
                    if not ql or ql in str(t.get('title', '')).lower() or ql in str(t.get('artist_name', '')).lower() or ql in str(t.get('instance', '')).lower()
                ]
                return {'ok': True, 'artists': artists, 'tracks': tracks}
    except Exception:
        pass
    return {'ok': False, 'artists': [], 'tracks': []}


@app.get('/api/albums/{album_id}/cover')
def public_album_cover(album_id: int, db: DbSession):
    album = db.get(Album, album_id)
    if not album:
        raise HTTPException(404)
    cand = album.cover_filename
    if not cand or not (AUDIO_DIR / cand).is_file():
        tr = db.scalar(select(Track).where(Track.album_id == album_id, Track.cover_filename.is_not(None)).limit(1))
        cand = tr.cover_filename if tr else None
    if not cand or not (AUDIO_DIR / cand).is_file():
        raise HTTPException(404)
    return FileResponse(AUDIO_DIR / cand, headers={'Cache-Control': 'public, max-age=3600'})


@app.get('/api/agency/v1/admin/overview')
def agency_admin_overview(request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    users = db.scalars(select(User).order_by(User.username)).all()
    artists = db.scalars(select(Artist).options(joinedload(Artist.linked_user), joinedload(Artist.label)).order_by(Artist.name)).all()
    albums = db.scalars(select(Album).order_by(Album.created_at.desc(), Album.id.desc())).all()
    tracks = db.scalars(select(Track).order_by(Track.album_id.asc().nullslast(), Track.track_number.asc(), Track.id.desc())).all()
    artist_name_map = {a.id: a.name for a in artists}
    album_title_map = {al.id: al.title for al in albums}
    album_track_counts: dict[int, int] = {}
    for t in tracks:
        if t.album_id:
            album_track_counts[t.album_id] = album_track_counts.get(t.album_id, 0) + 1
    track_counts = dict(db.execute(select(Track.artist_id, func.count(Track.id)).group_by(Track.artist_id)).all())
    album_counts = dict(db.execute(select(Album.artist_id, func.count(Album.id)).group_by(Album.artist_id)).all())
    settings = db.get(SiteSettings, 1)
    return {
        'users': [
            {
                'id': u.id,
                'username': u.username,
                'email': u.email or '',
                'role': u.role,
                'membership': u.membership,
                'status': getattr(u, 'status', None) or 'active',
            }
            for u in users
        ],
        'artists': [
            {
                'id': a.id,
                'name': a.name,
                'real_name': a.real_name or '',
                'handle': a.handle or '',
                'country': a.country or 'DE',
                'bio': a.bio or '',
                'about_text': a.about_text or '',
                'website_url': a.website_url or '',
                'instagram_url': a.instagram_url or '',
                'youtube_url': a.youtube_url or '',
                'tiktok_url': a.tiktok_url or '',
                'spotify_url': a.spotify_url or '',
                'soundcloud_url': a.soundcloud_url or '',
                'social_fanpage_url': a.social_fanpage_url or '',
                'linked_username': a.linked_user.username if a.linked_user else '',
                'label_name': a.label.name if getattr(a, 'label', None) else '',
                'video_channel_id': a.video_channel_id,
                'track_count': int(track_counts.get(a.id, 0)),
                'album_count': int(album_counts.get(a.id, 0)),
            }
            for a in artists
        ],
        'albums': [
            {
                'id': al.id,
                'title': al.title,
                'artist_id': al.artist_id,
                'artist_name': artist_name_map.get(al.artist_id, ''),
                'release_type': al.release_type or 'album',
                'version': al.version or '',
                'release_date': al.release_date or '',
                'label_name': al.label_name or '',
                'primary_genre': al.primary_genre or '',
                'upc_ean': al.upc_ean or '',
                'cover_filename': al.cover_filename or '',
                'cover_url': f'/api/albums/{al.id}/cover' if al.cover_filename else '',
                'track_count': int(album_track_counts.get(al.id, 0)),
            }
            for al in albums
        ],
        'tracks': [
            {
                'id': t.id,
                'title': t.title,
                'artist_id': t.artist_id,
                'artist_name': artist_name_map.get(t.artist_id, ''),
                'album_id': t.album_id,
                'album_title': album_title_map.get(t.album_id, 'Single') if t.album_id else 'Single',
                'genre': t.genre or '',
                'release_date': t.release_date or '',
                'track_number': int(t.track_number or 0),
                'status': t.status or 'approved',
                'play_count': int(t.play_count or 0),
                'isrc': t.isrc or '',
            }
            for t in tracks
        ],
        'settings': {
            'site_title': SITE_NAME,
            'site_footer': SITE_FOOTER,
            'github_url': settings.github_url if settings else '',
            'donation_url': settings.donation_url if settings else '',
        },
    }

@app.put('/api/agency/v1/admin/users/{user_id}')
def agency_update_user(user_id: int, payload: AgencyUserUpdate, request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    if payload.role is not None:
        if payload.role not in {'user', 'admin'}:
            raise HTTPException(422, 'Ungültige Rolle.')
        user.role = payload.role
    if payload.membership is not None:
        if payload.membership not in {'standard', 'premium', 'vip'}:
            raise HTTPException(422, 'Ungültige Mitgliedschaft.')
        user.membership = payload.membership
        user.is_premium = payload.membership == 'premium'
        user.is_vip = payload.membership == 'vip'
        agency_link = db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == user.id))
        if agency_link:
            store_shared_membership(db, agency_link.agency_user_id, user.is_premium, user.is_vip)
    if payload.status is not None:
        if payload.status not in {'active', 'inactive', 'blocked'}:
            raise HTTPException(422, 'Ungültiger Status.')
        user.status = payload.status
    if payload.username is not None:
        clean_u = payload.username.strip()
        if not clean_u:
            raise HTTPException(422, 'Benutzername darf nicht leer sein.')
        if clean_u != user.username:
            if db.scalar(select(User).where(User.username == clean_u, User.id != user.id)):
                raise HTTPException(409, 'Benutzername ist bereits vergeben.')
            user.username = clean_u
    if payload.email is not None:
        clean_e = payload.email.strip() or None
        if clean_e and clean_e != user.email:
            if db.scalar(select(User).where(User.email == clean_e, User.id != user.id)):
                raise HTTPException(409, 'E-Mail-Adresse ist bereits vergeben.')
        user.email = clean_e
    if payload.password:
        if len(payload.password) < 12:
            raise HTTPException(422, 'Das Passwort muss mindestens 12 Zeichen lang sein.')
        user.password_hash = PASSWORD_HASHER.hash(payload.password)
    db.commit()
    return {'ok': True}


@app.delete('/api/agency/v1/admin/users/{user_id}')
def agency_delete_user(user_id: int, request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    db.execute(text("UPDATE artists SET linked_user_id = NULL WHERE linked_user_id = :uid"), {"uid": user_id})
    db.execute(text("UPDATE labels SET linked_user_id = NULL WHERE linked_user_id = :uid"), {"uid": user_id})
    db.query(ArtistAccount).filter(ArtistAccount.user_id == user_id).delete()
    db.query(AgencyUserLink).filter(AgencyUserLink.music_user_id == user_id).delete()
    db.delete(user)
    db.commit()
    return {'ok': True, 'deleted': True}


@app.put('/api/agency/v1/admin/artists/{artist_id}')
def agency_admin_update_artist(artist_id: int, payload: AgencyAdminArtistUpdate, request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404)
    if payload.name is not None:
        clean_name = payload.name.strip()
        if not clean_name:
            raise HTTPException(422, 'Künstlername darf nicht leer sein.')
        artist.name = clean_name
    if payload.real_name is not None:
        artist.real_name = payload.real_name.strip()
    if payload.handle is not None:
        clean_handle = payload.handle.strip().lstrip('@') or None
        if clean_handle and (not re.fullmatch(r'[A-Za-z0-9._-]{2,40}', clean_handle)):
            raise HTTPException(422, 'Ungültiges Handle.')
        if clean_handle:
            conflict = db.scalar(select(Artist).where(func.lower(Artist.handle) == clean_handle.lower(), Artist.id != artist.id))
            if conflict:
                raise HTTPException(409, 'Handle ist bereits vergeben.')
        artist.handle = clean_handle
    if payload.country is not None:
        artist.country = (payload.country.strip().upper() or 'DE')[:8]
    if payload.bio is not None:
        artist.bio = payload.bio.strip()
    if payload.about_text is not None:
        artist.about_text = payload.about_text.strip()
    for field_name in ('website_url', 'instagram_url', 'youtube_url', 'tiktok_url', 'spotify_url', 'soundcloud_url', 'social_fanpage_url'):
        val = getattr(payload, field_name)
        if val is not None:
            cleaned = val.strip()
            setattr(artist, field_name, safe_http_url(cleaned, field_name) if cleaned else None)
    db.commit()
    return {'ok': True}


@app.delete('/api/agency/v1/admin/artists/{artist_id}')
def agency_admin_delete_artist(artist_id: int, request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404)
    delete_artist_profile_data(db, artist)
    return {'ok': True, 'deleted': True}


@app.post('/api/agency/v1/admin/demo/reset')
async def agency_admin_demo_reset(request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    payload = await request.json()
    demo_admin_user = str(payload.get('demo_admin_username') or 'demo-admin').strip()
    demo_admin_pass = str(payload.get('demo_admin_password') or 'DemoAdmin2026!')
    demo_user_name = str(payload.get('demo_user_username') or 'demo-user').strip()
    demo_user_pass = str(payload.get('demo_user_password') or 'DemoUser2026!')
    accounts = payload.get('accounts') or []
    preserve_usernames = {str(u).strip().casefold() for u in (payload.get('preserve_usernames') or [os.environ.get('SAL_ADMIN_USERNAME', 'admin')]) if str(u).strip()}

    # 1. Alte Demo-Konten & zugehörige Artist-Profile sauber entfernen
    all_users = db.scalars(select(User)).all()
    for u in all_users:
        low = (u.username or '').casefold()
        if low in preserve_usernames:
            continue
        if low in {demo_admin_user.casefold(), demo_user_name.casefold()} or low.startswith('demo_'):
            linked_artists = db.scalars(select(Artist).where(Artist.linked_user_id == u.id)).all()
            for a in linked_artists:
                delete_artist_profile_data(db, a)
            db.query(ArtistAccount).filter(ArtistAccount.user_id == u.id).delete()
            db.query(AgencyUserLink).filter(AgencyUserLink.music_user_id == u.id).delete()
            db.delete(u)
    db.commit()

    # 2. Neue Demo-Konten + zufällige Artist-Profile erstellen
    seed_list = [
        {'username': demo_admin_user, 'password': demo_admin_pass, 'email': f'{demo_admin_user}@demo.local', 'role': 'admin', 'artist_name': 'Demo Admin Artist', 'handle': 'demo_admin_artist', 'bio': 'Offizielles Demo-Admin-Künstlerprofil.'},
        {'username': demo_user_name, 'password': demo_user_pass, 'email': f'{demo_user_name}@demo.local', 'role': 'user', 'artist_name': 'Demo User Sound', 'handle': 'demo_user_sound', 'bio': 'Beispiel-Künstlerprofil für Demo-Besucher.'},
    ] + list(accounts)

    created_users = 0
    created_artists = []
    for item in seed_list:
        uname = str(item.get('username') or '').strip()[:50]
        if not uname or uname.casefold() in preserve_usernames:
            continue
        if db.scalar(select(User).where(func.lower(User.username) == uname.lower())):
            continue
        pw = str(item.get('password') or demo_user_pass)
        email = str(item.get('email') or f'{uname}@demo.local').strip()[:254]
        role = 'admin' if item.get('is_admin') or item.get('role') == 'admin' else 'user'
        u = User(username=uname, email=email, password_hash=PASSWORD_HASHER.hash(pw), role=role, status='active', membership='standard')
        db.add(u)
        db.flush()
        created_users += 1
        aname = str(item.get('artist_name') or item.get('channel_title') or uname).strip()[:150]
        handle = re.sub(r'[^a-z0-9._-]', '_', str(item.get('handle') or item.get('channel_slug') or uname).lower())[:34]
        if db.scalar(select(Artist).where(func.lower(Artist.handle) == handle.lower())):
            handle = f'{handle}_{secrets.token_hex(2)}'
        bio = str(item.get('bio') or 'Automatisch erstelltes Demo-Artist-Profil.').strip()[:2000]
        artist = Artist(name=aname, handle=handle, country='DE', bio=bio, linked_user_id=u.id)
        db.add(artist)
        db.flush()
        created_artists.append({'id': artist.id, 'name': artist.name, 'handle': artist.handle or ''})
    db.commit()
    return {'ok': True, 'users': created_users, 'artists': created_artists}


@app.post('/api/agency/v1/admin/demo/upload-track')
async def agency_admin_demo_upload_track(
    request: Request,
    db: DbSession,
    artist_id: int = Form(...),
    title: str = Form(...),
    genre: str = Form('Pop'),
    file: UploadFile = File(...),
):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, 'Artist nicht gefunden.')
    ext = Path(file.filename or 'demo.mp3').suffix.lower()
    if ext not in {'.mp3', '.wav', '.flac', '.ogg', '.m4a', '.opus', '.webm'}:
        raise HTTPException(422, 'Nicht unterstütztes Audioformat.')
    fname = f'{secrets.token_hex(16)}{ext}'
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    dest = AUDIO_DIR / fname
    dest.write_bytes(await file.read())
    track = Track(
        title=title.strip()[:200] or 'Demo Track',
        filename=fname,
        artist_id=artist.id,
        status='approved',
        genre=(genre or 'Pop').strip()[:100],
    )
    db.add(track)
    db.commit()
    return {'ok': True, 'track_id': track.id}


def require_video_platform_api(request: Request) -> None:
    """Allow SAL Videos to manage only the shared channel assignment."""
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401, 'Nicht autorisiert.')


class SharedMembershipUpdate(BaseModel):
    is_premium: bool
    is_vip: bool
    is_community_partner: bool = False
    creator_addon_slug: str = ""


def store_shared_membership(
    db: Session,
    agency_id: int,
    premium: bool,
    vip: bool,
    community_partner: bool = False,
    creator_addon_slug: str = "",
) -> AgencyMembership:
    shared = db.get(AgencyMembership, agency_id)
    if shared is None:
        shared = AgencyMembership(agency_user_id=agency_id)
        db.add(shared)
    shared.is_premium, shared.is_vip = premium, vip
    shared.is_community_partner = bool(community_partner)
    shared.creator_addon_slug = (creator_addon_slug or "")[:40]
    link = db.get(AgencyUserLink, agency_id)
    user = db.get(User, link.music_user_id) if link else None
    if user:
        user.is_premium, user.is_vip = premium, vip
        user.is_community_partner = bool(community_partner)
        user.creator_addon_slug = (creator_addon_slug or "")[:40]
        user.membership = 'vip' if (vip or community_partner) else 'premium' if premium else 'standard'
    return shared


@app.get('/api/platform/video/memberships/{agency_id}')
def video_read_membership(agency_id: int, request: Request, db: DbSession):
    require_video_platform_api(request)
    if agency_id < 1:
        raise HTTPException(422)
    shared = db.get(AgencyMembership, agency_id)
    if not shared:
        raise HTTPException(404, 'Keine gemeinsame Mitgliedschaft vorhanden.')
    return {
        'is_premium': shared.is_premium,
        'is_vip': shared.is_vip,
        'is_community_partner': bool(shared.is_community_partner),
        'creator_addon_slug': shared.creator_addon_slug or '',
    }


@app.put('/api/platform/video/memberships/{agency_id}')
def video_write_membership(agency_id: int, payload: SharedMembershipUpdate, request: Request, db: DbSession):
    require_video_platform_api(request)
    if agency_id < 1:
        raise HTTPException(422)
    store_shared_membership(
        db,
        agency_id,
        payload.is_premium,
        payload.is_vip,
        payload.is_community_partner,
        payload.creator_addon_slug,
    )
    db.commit()
    return {'ok': True}


def video_admin_request(method: str, path: str, data: dict[str, str] | None = None) -> dict:
    """Talk to the private SAL-Videos admin API; never expose its key to browsers."""
    base = os.environ.get('SAL_VIDEO_INTERNAL_URL', 'http://sal-videos:8000').strip().rstrip('/')
    key = os.environ.get('SAL_AGENCY_API_KEY', '').strip()
    if not base or not key:
        raise RuntimeError('SAL-Videos-Verbindung ist nicht konfiguriert.')
    response = httpx.request(method, base + path, data=data,
                             headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'}, timeout=6.0)
    if response.status_code >= 400:
        try:
            detail = response.json().get('detail', '')
        except ValueError:
            detail = ''
        raise RuntimeError(detail or f'SAL Videos antwortet mit HTTP {response.status_code}.')
    return response.json()


@app.get('/api/platform/video/admin/artists')
def video_platform_artists(request: Request, db: DbSession):
    require_video_platform_api(request)
    artists = db.scalars(select(Artist).order_by(Artist.name, Artist.id)).all()
    return {'artists': [{'id': artist.id, 'name': artist.name, 'video_channel_id': artist.video_channel_id}
                        for artist in artists]}


@app.get('/api/platform/video/admin/labels')
def video_platform_labels(request: Request, db: DbSession):
    require_video_platform_api(request)
    labels = db.scalars(select(Label).order_by(Label.name, Label.id)).all()
    return {'labels': [{'id': label.id, 'name': label.name, 'video_channel_id': label.video_channel_id} for label in labels]}


@app.put('/api/platform/video/admin/labels/{label_id}/channel')
def set_video_platform_label_channel(label_id: int, payload: VideoChannelAssignment, request: Request, db: DbSession):
    require_video_platform_api(request)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, 'SAL-Music-Label nicht gefunden.')
    if payload.channel_id and label.video_channel_id not in (None, 0, payload.channel_id):
        raise HTTPException(409, 'Dieses Label ist bereits mit einem anderen Video-Channel verknüpft.')
    if payload.channel_id and db.scalar(select(Label).where(Label.video_channel_id == payload.channel_id, Label.id != label.id)):
        raise HTTPException(409, 'Dieser Channel ist bereits mit einem anderen Label verknüpft.')
    label.video_channel_id = payload.channel_id or None
    db.commit()
    return {'ok': True, 'label_id': label.id, 'video_channel_id': label.video_channel_id}


@app.put('/api/platform/video/admin/artists/{artist_id}/channel')
def set_video_platform_artist_channel(artist_id: int, payload: VideoChannelAssignment,
                                      request: Request, db: DbSession):
    require_video_platform_api(request)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, 'SAL-Music-Artist-Profil nicht gefunden.')
    if payload.channel_id and artist.video_channel_id not in (None, 0, payload.channel_id):
        raise HTTPException(409, 'Dieses SAL-Music-Artist-Profil ist bereits mit einem anderen Video-Channel verknüpft.')
    if payload.channel_id:
        other = db.scalar(select(Artist).where(Artist.video_channel_id == payload.channel_id, Artist.id != artist.id))
        if other:
            raise HTTPException(409, 'Dieser Video-Channel ist bereits mit einem anderen SAL-Music-Artist-Profil verknüpft.')
    artist.video_channel_id = payload.channel_id or None
    db.commit()
    return {'ok': True, 'artist_id': artist.id, 'video_channel_id': artist.video_channel_id}


@app.put("/api/agency/v1/{source}/artists/{external_id}")
def import_agency_artist(source: str, external_id: int, payload: AgencyArtistPayload, request: Request, db: DbSession):
    key = os.environ.get("SAL_AGENCY_API_KEY", "")
    supplied = request.headers.get("authorization", "")
    if not key or not hmac.compare_digest(supplied, "Bearer " + key):
        raise HTTPException(401, "Unauthorized")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source) or external_id < 1:
        raise HTTPException(422, "Invalid source identity")
    link = db.get(AgencyArtistLink, (source, external_id))
    artist = db.get(Artist, link.artist_id) if link else None
    if link and artist is None:
        raise HTTPException(409, "Linked artist no longer exists")
    if not artist:
        artist = Artist(name=payload.name.strip())
        db.add(artist)
        db.flush()
        db.add(AgencyArtistLink(source=source, external_id=external_id, artist_id=artist.id))
    if not payload.name.strip():
        raise HTTPException(422, "Artist name required")
    for field, value in payload.model_dump().items():
        if field == "video_channel_id":
            artist.video_channel_id = value
        else:
            setattr(artist, field, value.strip() or (None if field.endswith("_url") else ""))
    db.commit()
    return {"artist_id": artist.id}


@app.delete("/api/agency/v1/{source}/artists/{external_id}")
def delete_agency_artist(source: str, external_id: int, request: Request, db: DbSession):
    """Delete the Music artist profile belonging to one Agency artist."""
    require_agency_api(request, source)
    if external_id < 1:
        raise HTTPException(422, "Invalid source identity")
    link = db.get(AgencyArtistLink, (source, external_id))
    if not link:
        return {"ok": True, "deleted": False}
    artist = db.get(Artist, link.artist_id)
    if artist:
        delete_artist_profile_data(db, artist)
    else:
        db.delete(link)
        db.commit()
    return {"ok": True, "deleted": True}


def require_agency_api(request: Request, source: str) -> None:
    key = os.environ.get("SAL_AGENCY_API_KEY", "")
    if (not key or not hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + key)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source)):
        raise HTTPException(401, "Unauthorized")


def delete_artist_profile_data(db: Session, artist: Artist) -> None:
    """Remove one artist and dependent database records without touching Agency source audio."""
    tracks = db.scalars(select(Track).where(Track.artist_id == artist.id)).all()
    track_ids = [track.id for track in tracks]
    album_ids = list(db.scalars(select(Album.id).where(Album.artist_id == artist.id)))
    filenames = {
        name for track in tracks if not track.source_filename
        for name in (track.filename, track.cover_filename, track.video_filename)
        if name and Path(name).name == name
    }
    filenames.update(
        name for name in (artist.profile_image_filename, artist.banner_image_filename)
        if name and Path(name).name == name
    )
    if track_ids:
        db.execute(delete(TrackComment).where(TrackComment.track_id.in_(track_ids)))
        db.execute(delete(Favorite).where(Favorite.track_id.in_(track_ids)))
        db.execute(delete(TrackDislike).where(TrackDislike.track_id.in_(track_ids)))
        db.execute(delete(PlaylistTrack).where(PlaylistTrack.track_id.in_(track_ids)))
        db.execute(delete(Download).where(Download.track_id.in_(track_ids)))
        db.execute(delete(AgencyTrackLink).where(AgencyTrackLink.track_id.in_(track_ids)))
        db.execute(delete(Track).where(Track.id.in_(track_ids)))
    if album_ids:
        db.execute(delete(AlbumComment).where(AlbumComment.album_id.in_(album_ids)))
        db.execute(delete(AgencyReleaseLink).where(AgencyReleaseLink.album_id.in_(album_ids)))
        db.execute(delete(Album).where(Album.id.in_(album_ids)))
    db.execute(delete(ArtistSubscription).where(ArtistSubscription.artist_id == artist.id))
    db.execute(delete(ArtistProfileSubscription).where(or_(ArtistProfileSubscription.artist_id == artist.id, ArtistProfileSubscription.subscriber_artist_id == artist.id)))
    db.execute(delete(ArtistAccount).where(ArtistAccount.artist_id == artist.id))
    db.execute(delete(AgencyArtistLink).where(AgencyArtistLink.artist_id == artist.id))
    db.delete(artist)
    db.commit()
    remaining = set()
    if filenames:
        for row in db.execute(select(Track.filename, Track.cover_filename, Track.video_filename).where(
            or_(Track.filename.in_(filenames), Track.cover_filename.in_(filenames), Track.video_filename.in_(filenames))
        )):
            remaining.update(name for name in row if name)
        for row in db.execute(select(Artist.profile_image_filename, Artist.banner_image_filename).where(
            or_(Artist.profile_image_filename.in_(filenames), Artist.banner_image_filename.in_(filenames))
        )):
            remaining.update(name for name in row if name)
    for filename in filenames - remaining:
        for directory in (AUDIO_DIR, ARTIST_IMAGE_DIR):
            try:
                (directory / filename).unlink(missing_ok=True)
            except OSError:
                pass


@app.get("/api/agency/v1/{source}/artists")
def agency_artist_options(source: str, request: Request, db: DbSession):
    """Existing Music artists for the Agency's manual profile mapping dialog."""
    require_agency_api(request, source)
    linked = {row.artist_id: row.external_id for row in db.scalars(
        select(AgencyArtistLink).where(AgencyArtistLink.source == source)
    )}
    artists = db.scalars(select(Artist).order_by(Artist.name, Artist.id)).all()
    return {"artists": [{"id": artist.id, "name": artist.name, "external_id": linked.get(artist.id)} for artist in artists]}


@app.put("/api/agency/v1/{source}/artists/{external_id}/link/{music_artist_id}")
def link_agency_artist(source: str, external_id: int, music_artist_id: int, request: Request, db: DbSession):
    require_agency_api(request, source)
    if external_id < 1 or music_artist_id < 1:
        raise HTTPException(422)
    artist = db.get(Artist, music_artist_id)
    if not artist:
        raise HTTPException(404, "SAL-Music-Künstlerprofil nicht gefunden.")
    other = db.scalar(select(AgencyArtistLink).where(
        AgencyArtistLink.artist_id == music_artist_id,
        (AgencyArtistLink.source != source) | (AgencyArtistLink.external_id != external_id),
    ))
    if other:
        raise HTTPException(409, "Dieses SAL-Music-Künstlerprofil ist bereits einer anderen Quelle zugeordnet.")
    link = db.get(AgencyArtistLink, (source, external_id))
    if link:
        link.artist_id = artist.id
    else:
        db.add(AgencyArtistLink(source=source, external_id=external_id, artist_id=artist.id))
    db.commit()
    return {"artist_id": artist.id, "name": artist.name}


@app.delete("/api/agency/v1/{source}/artists/{external_id}/link")
def unlink_agency_artist(source: str, external_id: int, request: Request, db: DbSession):
    require_agency_api(request, source)
    if external_id < 1:
        raise HTTPException(422, "Invalid source identity")
    link = db.get(AgencyArtistLink, (source, external_id))
    if link:
        db.delete(link)
        db.commit()
    return {"ok": True}


def agency_catalog_artist(source: str, external_id: int, request: Request, db: Session,
                          expected_artist_id: int | None = None, *, lock: bool = False) -> Artist:
    require_agency_api(request, source)
    query = select(AgencyArtistLink).where(AgencyArtistLink.source == source,
                                           AgencyArtistLink.external_id == external_id)
    link = db.scalar(query.with_for_update() if lock else query)
    artist = db.get(Artist, link.artist_id) if link else None
    if not artist:
        raise HTTPException(409, "Kein SAL-Music-Künstlerprofil verknüpft.")
    if expected_artist_id is not None and artist.id != expected_artist_id:
        raise HTTPException(409, "Die Verknüpfung wurde geändert. Bitte die Liste neu laden.")
    return artist


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog")
def agency_catalog(source: str, external_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    albums = db.scalars(select(Album).where(Album.artist_id == artist.id).order_by(Album.release_date.desc().nullslast(), Album.created_at.desc(), Album.id.desc())).all()
    tracks = db.scalars(select(Track).where(Track.artist_id == artist.id).order_by(Track.sort_order, Track.id)).all()
    linked_albums = set(db.scalars(select(AgencyReleaseLink.album_id).where(
        AgencyReleaseLink.album_id.in_([album.id for album in albums]))))
    linked_tracks = set(db.scalars(select(AgencyTrackLink.track_id).where(
        AgencyTrackLink.track_id.in_([track.id for track in tracks]))))
    tracks_by_album: dict[int | None, list[Track]] = {}
    for t in tracks:
        tracks_by_album.setdefault(t.album_id, []).append(t)

    def _has_cover(t: Track) -> bool:
        return bool(t.source_cover_url or (t.cover_filename and (AUDIO_DIR / t.cover_filename).is_file()))

    album_entries = []
    for a in albums:
        a_tracks = tracks_by_album.get(a.id, [])
        cover_track = next((t for t in a_tracks if _has_cover(t)), None)
        has_alb_cover = bool(a.cover_filename and (AUDIO_DIR / a.cover_filename).is_file())
        rel_date = (a.release_date or "").strip() or next((t.release_date for t in a_tracks if t.release_date), "")
        from app.modules.recordjet_export import preflight_recordjet_release as _rj_pf
        pf = _rj_pf(a, artist, a_tracks, AUDIO_DIR, track_audio_path)
        album_entries.append({
            "id": a.id,
            "title": a.title,
            "type": a.release_type,
            "version": getattr(a, "version", "") or "",
            "original_release_date": getattr(a, "original_release_date", "") or "",
            "upc_ean": getattr(a, "upc_ean", "") or "",
            "label_name": getattr(a, "label_name", "") or "",
            "c_line": getattr(a, "c_line", "") or "",
            "p_line": getattr(a, "p_line", "") or "",
            "primary_genre": getattr(a, "primary_genre", "") or "",
            "secondary_genre": getattr(a, "secondary_genre", "") or "",
            "language": getattr(a, "language", "Deutsch") or "Deutsch",
            "recordjet_preflight": {
                "ok": pf["ok"],
                "errors": pf["errors"],
                "warnings": pf["warnings"],
                "cover_info": pf["cover_info"],
            },
            "description": a.description or "",
            "has_cover": has_alb_cover or bool(cover_track),
            "has_album_cover": has_alb_cover,
            "agency_source": a.id in linked_albums,
            "cover_track_id": cover_track.id if cover_track else None,
            "release_date": rel_date,
            "track_count": len(a_tracks),
            **{key: getattr(a_tracks[0], key) if a_tracks and all(getattr(t,key)==getattr(a_tracks[0],key) for t in a_tracks) else None for key in ("is_technical","technical_vip_only","access_level","early_days","early_group")},
            "public_count": sum(1 for t in a_tracks if t.status == "approved"),
            "private_count": sum(1 for t in a_tracks if t.status == "private"),
            "pending_count": sum(1 for t in a_tracks if t.status == "pending"),
            "rejected_count": sum(1 for t in a_tracks if t.status == "rejected"),
        })
    return JSONResponse({
        "artist_id": artist.id, "name": artist.name,
        "real_name": getattr(artist, "real_name", "") or "",
        "albums": album_entries,
        "tracks": [{
            "id": t.id, "title": t.title, "album_id": t.album_id, "status": t.status,
            "rejection_reason": t.rejection_reason or "",
            "genre": t.genre or "", "release_date": t.release_date or "",
            "download_allowed": bool(t.download_allowed), "has_cover": _has_cover(t),
            "play_count": int(t.play_count or 0), "sort_order": int(t.sort_order or 0),
            "agency_source": t.id in linked_tracks,
            "is_technical": bool(t.is_technical), "technical_vip_only": bool(t.technical_vip_only),
            "access_level": t.access_level,
        } for t in tracks],
    }, headers={"Cache-Control": "no-store"})


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog/tracks/{track_id}")
def agency_catalog_track(source: str, external_id: int, track_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    track = db.get(Track, track_id)
    if not track or track.artist_id != artist.id:
        raise HTTPException(404, "Titel nicht gefunden.")
    return JSONResponse({"artist_id": artist.id, "id": track.id, "title": track.title,
                         "genre": track.genre or "", "lyrics": track.lyrics or "",
                         "release_date": track.release_date or "", "album_id": track.album_id,
                         "access_level": track.access_level, "early_days": track.early_days, "early_group": track.early_group, "download_allowed": track.download_allowed, "is_technical": track.is_technical, "technical_vip_only": track.technical_vip_only, "status": track.status,
                         "track_number": getattr(track, "track_number", 0) or 0,
                         "disc_number": getattr(track, "disc_number", 1) or 1,
                         "version": getattr(track, "version", "") or "",
                         "isrc": getattr(track, "isrc", "") or "",
                         "explicit_content": bool(getattr(track, "explicit_content", False)),
                         "is_instrumental": bool(getattr(track, "is_instrumental", False)),
                         "language": getattr(track, "language", "Deutsch") or "Deutsch",
                         "preview_start_sec": getattr(track, "preview_start_sec", 0) or 0,
                         "composers": getattr(track, "composers", "") or "",
                         "lyricists": getattr(track, "lyricists", "") or "",
                         "featuring_artists": getattr(track, "featuring_artists", "") or "",
                         "ai_used": bool(getattr(track, "ai_used", False)),
                         "rejection_reason": track.rejection_reason or ""},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/agency/v1/{source}/artists/{external_id}/catalog/albums")
def agency_catalog_create_album(source: str, external_id: int, payload: AgencyCatalogAlbumCreate,
                                request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db, payload.artist_id, lock=True)
    title = payload.title.strip()
    rtype = payload.release_type.strip().lower()
    if not title or len(title) > 200:
        raise HTTPException(400, "Bitte einen gültigen Release-Titel eingeben (1–200 Zeichen).")
    if rtype not in {"single", "ep", "album"}:
        raise HTTPException(400, "Ungültiger Release-Typ (single, ep oder album).")
    rel_dt = (payload.release_date or "").strip()
    if rel_dt:
        try:
            date.fromisoformat(rel_dt)
        except ValueError as exc:
            raise HTTPException(400, "Ungültiges Veröffentlichungsdatum.") from exc
    album = Album(
        title=title,
        release_type=rtype,
        release_date=rel_dt,
        version=(payload.version or "").strip()[:120],
        original_release_date=(payload.original_release_date or "").strip()[:20],
        upc_ean=(payload.upc_ean or "").strip()[:32],
        label_name=(payload.label_name or "").strip()[:150],
        c_line=(payload.c_line or "").strip()[:200],
        p_line=(payload.p_line or "").strip()[:200],
        primary_genre=(payload.primary_genre or "").strip()[:100],
        secondary_genre=(payload.secondary_genre or "").strip()[:100],
        language=(payload.language or "Deutsch").strip()[:40] or "Deutsch",
        description=(payload.description or "").strip()[:5000],
        artist_id=artist.id,
    )
    db.add(album)
    db.commit()
    return JSONResponse({
        "ok": True,
        "id": album.id,
        "title": album.title,
        "type": album.release_type,
        "release_date": album.release_date,
        "description": album.description,
    }, status_code=201)


@app.post("/api/agency/v1/{source}/artists/{external_id}/catalog/tracks/upload")
async def agency_catalog_upload_track(
    source: str,
    external_id: int,
    request: Request,
    db: DbSession,
    audio: UploadFile = File(...),
    title: str = Form(""),
    album_id: str = Form(""),
    genre: str = Form(""),
    release_date: str = Form(""),
    lyrics: str = Form(""),
    download_allowed: str = Form(""),
    is_technical: str = Form(""),
    technical_vip_only: str = Form(""),
    sort_order: str = Form("0"),
    cover: UploadFile | None = File(None),
    replace_track_id: int = Form(0),
    replace_as_admin: bool = Form(False),
):
    artist = agency_catalog_artist(source, external_id, request, db)
    original_name = (audio.filename or "audio").replace("\\", "/").rsplit("/", 1)[-1]
    extension = Path(original_name).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"Nicht unterstütztes Audioformat ({extension or 'unbekannt'}). Erlaubt: {', '.join(sorted(ALLOWED_EXTENSIONS))}.")
    if replace_track_id:
        track = db.get(Track, replace_track_id)
        if not track or track.artist_id != artist.id:
            raise HTTPException(404, "Titel nicht gefunden.")
        if track.source_filename or db.scalar(select(AgencyTrackLink.track_id).where(AgencyTrackLink.track_id == track.id)):
            raise HTTPException(409, "Synchronisierte Titel bitte an der Quelle ersetzen.")
        aid = artist.id
        db.commit()
        AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        destination = AUDIO_DIR / f"{uuid.uuid4().hex}{extension}"
        try:
            size = 0
            with destination.open("wb") as out:
                while chunk := await audio.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_AUDIO_BYTES:
                        raise HTTPException(413, "Audiodatei zu groß.")
                    out.write(chunk)
            if not size:
                raise HTTPException(400, "Audiodatei leer.")
            parsed = await run_in_threadpool(MutagenFile, destination)
            if parsed is None or not getattr(parsed, "info", None):
                raise HTTPException(400, "Ungültige Audiodatei.")
            track = db.scalar(select(Track).where(Track.id == replace_track_id, Track.artist_id == aid).with_for_update().execution_options(populate_existing=True))
            if not track or track.source_filename:
                raise HTTPException(409, "Titel wurde zwischenzeitlich geändert.")
            track.filename = destination.name
            if not replace_as_admin:
                track.status = "pending"
                track.rejection_reason = ""
            db.commit()
        except Exception:
            db.rollback()
            destination.unlink(missing_ok=True)
            raise
        return JSONResponse({"ok": True, "id": replace_track_id}, status_code=201)

    album = None
    if album_id.strip().isdigit():
        album = db.get(Album, int(album_id.strip()))
        if not album or album.artist_id != artist.id:
            raise HTTPException(400, "Die gewählte Veröffentlichung gehört nicht zu diesem Künstler.")
    clean_date = release_date.strip()
    if clean_date:
        try:
            date.fromisoformat(clean_date)
        except ValueError as exc:
            raise HTTPException(400, "Ungültiges Veröffentlichungsdatum.") from exc

    db.commit()  # Release read-only validation transaction before upload processing.
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    destination = AUDIO_DIR / f"{uuid.uuid4().hex}{extension}"
    saved_paths: list[Path] = [destination]
    cover_filename: str | None = None
    try:
        file_size = 0
        with destination.open("wb") as out:
            while chunk := await audio.read(1024 * 1024):
                file_size += len(chunk)
                if file_size > MAX_AUDIO_BYTES:
                    raise HTTPException(413, "Die Audiodatei ist zu groß.")
                out.write(chunk)
        if file_size == 0:
            raise HTTPException(400, "Die hochgeladene Audiodatei ist leer.")

        if cover is not None and cover.filename:
            raw_cover = await cover.read()
            if raw_cover:
                if len(raw_cover) > 12 * 1024 * 1024:
                    raise HTTPException(413, "Das Cover-Bild ist größer als 12 MB.")
                try:
                    cover_bytes = await run_in_threadpool(encode_agency_cover, raw_cover)
                except Exception as exc:
                    raise HTTPException(400, "Ungültiges Cover-Bild (JPG, PNG oder WebP verwenden).") from exc
                cpath = AUDIO_DIR / f"{uuid.uuid4().hex}.webp"
                saved_paths.append(cpath)
                cpath.write_bytes(cover_bytes)
                cover_filename = cpath.name
        elif album is not None:
            # Cover vom bestehenden Album übernehmen, falls bereits ein Track mit Cover existiert
            existing_cover = db.scalar(
                select(Track.cover_filename).where(
                    Track.album_id == album.id,
                    Track.cover_filename.is_not(None),
                ).limit(1)
            )
            if existing_cover and (AUDIO_DIR / existing_cover).is_file():
                cover_filename = existing_cover
        if cover_filename is None:
            emb = await run_in_threadpool(embedded_cover, destination)
            if emb:
                cpath = AUDIO_DIR / f"{uuid.uuid4().hex}.webp"
                saved_paths.append(cpath)
                cpath.write_bytes(emb)
                cover_filename = cpath.name

        meta = await run_in_threadpool(audio_metadata, destination)
        clean_title = (title.strip() or meta.get("title") or Path(original_name).stem or "Unbenannter Titel")[:200]
        clean_genre = (genre.strip() or meta.get("genre") or "")[:100]
        dl_flag = download_allowed.strip().lower() in {"1", "true", "on", "yes"}
        try:
            order_num = max(0, min(9999, int(sort_order.strip() or "0")))
        except ValueError:
            order_num = 0
        if order_num == 0 and album is not None:
            prev_max = db.scalar(select(func.max(Track.sort_order)).where(Track.album_id == album.id)) or 0
            order_num = int(prev_max) + 1

        track = Track(
            title=clean_title,
            filename=destination.name,
            artist_id=artist.id,
            album_id=album.id if album else None,
            cover_filename=cover_filename,
            genre=clean_genre,
            release_date=clean_date,
            lyrics=lyrics.strip()[:30000],
            download_allowed=dl_flag,
            is_technical=is_technical.lower() in {"true", "1", "on"},
            technical_vip_only=technical_vip_only.lower() in {"true", "1", "on"},
            sort_order=order_num,
            status="pending",
            rejection_reason="",
        )
        db.add(track)
        db.commit()
        return JSONResponse({
            "ok": True,
            "id": track.id,
            "title": track.title,
            "album_id": track.album_id,
            "status": track.status,
            "has_cover": bool(track.cover_filename),
        }, status_code=201)
    except Exception:
        db.rollback()
        for sp in saved_paths:
            try:
                sp.unlink(missing_ok=True)
            except OSError:
                pass
        raise


@app.post("/api/agency/v1/{source}/artists/{external_id}/catalog/review")
def agency_catalog_review(source: str, external_id: int, payload: AgencyCatalogReviewPayload,
                          request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db, payload.artist_id, lock=True)
    action = payload.action.strip().lower()
    if action not in {"approve", "request_changes", "resubmit"}:
        raise HTTPException(400, "Ungültige Prüfungsaktion.")
    targets: list[Track] = []
    if payload.track_id:
        t = db.get(Track, payload.track_id)
        if not t or t.artist_id != artist.id:
            raise HTTPException(404, "Track nicht gefunden.")
        targets = [t]
    elif payload.album_id:
        alb = db.get(Album, payload.album_id)
        if not alb or alb.artist_id != artist.id:
            raise HTTPException(404, "Veröffentlichung nicht gefunden.")
        targets = list(db.scalars(select(Track).where(Track.album_id == alb.id)).all())
        if not targets:
            raise HTTPException(400, "Diese Veröffentlichung enthält noch keine Tracks.")
    else:
        raise HTTPException(400, "Bitte Track oder Veröffentlichung angeben.")

    reason = payload.reason.strip()
    if action == "request_changes" and not reason:
        raise HTTPException(400, "Bitte gib einen konkreten Nachbesserungshinweis ein.")
    for t in targets:
        if action == "approve":
            t.status = "approved"
            t.rejection_reason = ""
        elif action == "request_changes":
            t.status = "rejected"
            t.rejection_reason = reason
        elif action == "resubmit":
            t.status = "pending"
            t.rejection_reason = ""
    db.commit()
    return JSONResponse({"ok": True, "updated": len(targets), "action": action})


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog/tracks/{track_id}/download")
def agency_catalog_download_track(source: str, external_id: int, track_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    track = db.get(Track, track_id)
    if not track or track.artist_id != artist.id:
        raise HTTPException(404, "Titel nicht gefunden.")
    enforce_release(track)
    path = track_audio_path(track)
    if not path.is_file():
        raise HTTPException(404, "Audiodatei fehlt auf dem Server.")
    safe_title = re.sub(r'[\\/:*?"<>|]+', "_", (track.title or f"track-{track.id}").strip())[:120] or f"track-{track.id}"
    return FileResponse(path, media_type="application/octet-stream", filename=f"{safe_title}{path.suffix}")


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog/tracks/{track_id}/stream")
def agency_catalog_stream_track(source: str, external_id: int, track_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    track = db.get(Track, track_id)
    if not track or track.artist_id != artist.id or track.status != "approved":
        raise HTTPException(404, "Titel nicht öffentlich verfügbar.")
    enforce_release(track)
    path = track_audio_path(track)
    if not path.is_file():
        raise HTTPException(404, "Audiodatei fehlt auf dem Server.")
    mime = mimetypes.guess_type(path.name)[0] or "audio/mpeg"
    return FileResponse(path, media_type=mime, headers={"Content-Disposition": "inline", "Cache-Control": "no-store"})


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog/tracks/{track_id}/cover")
def agency_catalog_track_cover(source: str, external_id: int, track_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    track = db.get(Track, track_id)
    if not track or track.artist_id != artist.id:
        raise HTTPException(404, "Titel nicht gefunden.")
    if track.source_cover_url:
        return RedirectResponse(track.source_cover_url, status_code=307)
    if not track.cover_filename or not (AUDIO_DIR / track.cover_filename).is_file():
        raise HTTPException(404, "Cover nicht gefunden.")
    return FileResponse(AUDIO_DIR / track.cover_filename, media_type="image/webp", headers={"Cache-Control": "private, max-age=60", "Vary": "Cookie, Authorization"})


@app.post("/api/agency/v1/{source}/artists/{external_id}/catalog/track-batch")
def agency_track_batch(source: str, external_id: int, payload: dict, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db, payload.get("artist_id"), lock=True)
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 5000 or any(type(i) is not int or i < 1 for i in ids):
        raise HTTPException(400, "Ungültige Titelauswahl.")
    ids = set(ids)
    tracks = db.scalars(select(Track).where(Track.artist_id == artist.id, Track.id.in_(ids)).with_for_update()).all()
    if len(tracks) != len(ids):
        raise HTTPException(404, "Mindestens ein Titel wurde nicht gefunden.")
    action = payload.get("action")
    day = payload.get("release_date", "")
    if action in {"planned", "date"}:
        try:
            parsed = date.fromisoformat(day)
        except (ValueError, TypeError):
            raise HTTPException(400, "Gültiges Release-Datum erforderlich.")
        if action == "planned" and not release_pending(parsed):
            raise HTTPException(400, "Das Release-Datum muss in der Zukunft liegen.")
    if action == "delete":
        if any(t.source_filename for t in tracks) or db.scalar(select(AgencyTrackLink.track_id).where(AgencyTrackLink.track_id.in_(ids)).limit(1)):
            raise HTTPException(409, "Synchronisierte Titel bitte an der Quelle löschen.")
        db.execute(delete(Track).where(Track.artist_id == artist.id, Track.id.in_(ids)))
    elif action == "rename":
        changes = payload.get("changes")
        if not isinstance(changes, list) or len(changes) != len(ids):
            raise HTTPException(400, "Ungültige Umbenennung.")
        by_id = {}
        for item in changes:
            if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] in by_id:
                raise HTTPException(400, "Ungültige Titel-ID.")
            title = item.get("title")
            if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
                raise HTTPException(400, "Titel müssen 1 bis 200 Zeichen enthalten.")
            by_id[item["id"]] = item
        if set(by_id) != ids:
            raise HTTPException(400, "Titelauswahl stimmt nicht überein.")
        for track in tracks:
            if track.title != by_id[track.id].get("old_title"):
                raise HTTPException(409, "Ein Titel wurde inzwischen geändert. Bitte neu laden.")
        for track in tracks:
            track.title = by_id[track.id]["title"].strip()
    elif action in {"approved", "private", "pending", "planned", "date"}:
        for track in tracks:
            if action in {"planned", "date"}:
                track.release_date = day
            if action != "date":
                track.status = "approved" if action == "planned" else action
                track.rejection_reason = ""
    else:
        raise HTTPException(400, "Ungültige Aktion.")
    db.commit()
    return {"ok": True, "count": len(ids)}


@app.put("/api/agency/v1/{source}/artists/{external_id}/catalog/tracks/{track_id}")
def agency_catalog_edit_track(source: str, external_id: int, track_id: int,
                              payload: AgencyCatalogTrackEdit, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db, payload.artist_id, lock=True)
    track = db.get(Track, track_id)
    if not track or track.artist_id != artist.id:
        raise HTTPException(404, "Titel nicht gefunden.")
    title = payload.title.strip()
    if not title:
        raise HTTPException(400, "Bitte einen Titel eingeben.")
    if payload.release_date:
        try:
            date.fromisoformat(payload.release_date)
        except ValueError as exc:
            raise HTTPException(400, "Ungültiges Veröffentlichungsdatum.") from exc
    if payload.album_id:
        album = db.get(Album, payload.album_id)
        if not album or album.artist_id != artist.id:
            raise HTTPException(400, "Das Album gehört nicht zu diesem Künstler.")
    track.title, track.genre, track.lyrics = title, payload.genre.strip(), payload.lyrics.strip()
    track.release_date, track.album_id = payload.release_date, payload.album_id
    track.download_allowed = payload.download_allowed
    for key in ("access_level", "early_days", "early_group"):
        if getattr(payload,key) is not None: setattr(track,key,getattr(payload,key))
    for key in ("track_number", "disc_number", "preview_start_sec", "explicit_content", "is_instrumental", "ai_used"):
        if getattr(payload, key) is not None:
            setattr(track, key, getattr(payload, key))
    for key, lim in (("version", 120), ("isrc", 32), ("language", 40), ("composers", 300), ("lyricists", 300), ("featuring_artists", 300)):
        val = getattr(payload, key)
        if val is not None:
            setattr(track, key, str(val).strip()[:lim])
    if payload.is_technical is not None:
        track.is_technical = payload.is_technical
    if payload.technical_vip_only is not None:
        track.technical_vip_only = payload.technical_vip_only
    if payload.status in {"approved", "private", "pending"}:
        track.status = payload.status
        track.rejection_reason = ""
    elif track.status == "rejected":
        track.status, track.rejection_reason = "pending", ""
    db.commit()
    return {"ok": True, "status": track.status}


@app.put("/api/agency/v1/{source}/artists/{external_id}/catalog/albums/{album_id}")
def agency_catalog_edit_album(source: str, external_id: int, album_id: int,
                              payload: AgencyCatalogAlbumEdit, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db, payload.artist_id, lock=True)
    album = db.get(Album, album_id)
    if not album or album.artist_id != artist.id:
        raise HTTPException(404, "Veröffentlichung nicht gefunden.")
    title = payload.title.strip()
    if not title:
        raise HTTPException(400, "Bitte einen Titel eingeben.")
    rel_dt = (payload.release_date or "").strip()
    if rel_dt:
        try:
            date.fromisoformat(rel_dt)
        except ValueError as exc:
            raise HTTPException(400, "Ungültiges Veröffentlichungsdatum.") from exc
    album.title = title
    if payload.release_type is not None:
        album.release_type = payload.release_type
    album.release_date = rel_dt
    album.description = (payload.description or "").strip()[:5000]
    for key, lim in (("version", 120), ("original_release_date", 20), ("upc_ean", 32), ("label_name", 150), ("c_line", 200), ("p_line", 200), ("primary_genre", 100), ("secondary_genre", 100), ("language", 40)):
        val = getattr(payload, key)
        if val is not None:
            setattr(album, key, str(val).strip()[:lim])
    album_tracks = db.scalars(select(Track).where(Track.album_id == album.id, Track.artist_id == artist.id).order_by(Track.sort_order, Track.id)).all()
    for idx, track in enumerate(album_tracks, start=1):
        for key in ("is_technical", "technical_vip_only", "access_level", "early_days", "early_group"):
            if getattr(payload, key) is not None:
                setattr(track, key, getattr(payload, key))
        if payload.apply_track_metadata:
            overwrite = bool(payload.bulk_overwrite_existing)
            if not getattr(track, "track_number", 0):
                track.track_number = idx
            if not getattr(track, "disc_number", 0):
                track.disc_number = 1
            if payload.primary_genre and (overwrite or not (track.genre or "").strip()):
                track.genre = payload.primary_genre.strip()[:100]
            if payload.language and (overwrite or not (getattr(track, "language", "") or "").strip()):
                track.language = payload.language.strip()[:40]
            if payload.bulk_composers is not None and payload.bulk_composers.strip() and (overwrite or not (getattr(track, "composers", "") or "").strip()):
                track.composers = payload.bulk_composers.strip()[:300]
            if payload.bulk_lyricists is not None and payload.bulk_lyricists.strip() and (overwrite or not (getattr(track, "lyricists", "") or "").strip()):
                track.lyricists = payload.bulk_lyricists.strip()[:300]
            if payload.bulk_featuring_artists is not None and (overwrite or not (getattr(track, "featuring_artists", "") or "").strip()):
                track.featuring_artists = payload.bulk_featuring_artists.strip()[:300]
            if payload.bulk_preview_start_sec is not None and (overwrite or not int(getattr(track, "preview_start_sec", 0) or 0)):
                track.preview_start_sec = max(0, int(payload.bulk_preview_start_sec))
            if payload.bulk_explicit_content is not None and (overwrite or payload.bulk_explicit_content):
                track.explicit_content = bool(payload.bulk_explicit_content)
            if payload.bulk_is_instrumental is not None and (overwrite or payload.bulk_is_instrumental):
                track.is_instrumental = bool(payload.bulk_is_instrumental)
            if payload.bulk_ai_used is not None and (overwrite or payload.bulk_ai_used):
                track.ai_used = bool(payload.bulk_ai_used)
    db.commit()
    return {"ok": True, "title": album.title, "release_date": album.release_date, "description": album.description}


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog/albums/{album_id}/export-recordjet")
def agency_catalog_export_recordjet(source: str, external_id: int, album_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    album = db.get(Album, album_id)
    if not album or album.artist_id != artist.id:
        raise HTTPException(404, "Veröffentlichung nicht gefunden.")
    tracks = db.scalars(
        select(Track)
        .where(Track.album_id == album.id, Track.is_technical.is_(False))
        .options(joinedload(Track.artist))
        .order_by(Track.disc_number, Track.track_number, Track.sort_order, Track.id)
    ).all()
    from app.modules.recordjet_export import build_recordjet_zip_bytes
    zip_bytes, zip_name, _ = build_recordjet_zip_bytes(
        album=album,
        artist=artist,
        tracks=list(tracks),
        audio_dir=AUDIO_DIR,
        track_audio_path_fn=track_audio_path,
        strip_lrc_fn=strip_lrc_timestamps,
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_name}"',
            "Cache-Control": "private, no-store",
        },
    )


@app.post("/api/agency/v1/{source}/artists/{external_id}/catalog/albums/{album_id}/cover")
async def agency_catalog_upload_album_cover(
    source: str,
    external_id: int,
    album_id: int,
    request: Request,
    db: DbSession,
    cover: UploadFile = File(...),
):
    artist = agency_catalog_artist(source, external_id, request, db, lock=True)
    album = db.get(Album, album_id)
    if not album or album.artist_id != artist.id:
        raise HTTPException(404, "Veröffentlichung nicht gefunden.")
    raw = await cover.read(10 * 1024 * 1024 + 1)
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise HTTPException(400, "Cover-Bild ist leer oder größer als 10 MB.")
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"album_cov_{album.id}_{secrets.token_hex(8)}.webp"
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        im.thumbnail((1200, 1200))
        buf = io.BytesIO()
        im.save(buf, format="WEBP", quality=85)
        (AUDIO_DIR / fname).write_bytes(buf.getvalue())
    except Exception:
        ext = Path(cover.filename or "cover.jpg").suffix.lower()
        if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            ext = ".jpg"
        fname = f"album_cov_{album.id}_{secrets.token_hex(8)}{ext}"
        (AUDIO_DIR / fname).write_bytes(raw)
    old_fn = album.cover_filename
    album.cover_filename = fname
    db.commit()
    if old_fn and old_fn != fname and (AUDIO_DIR / old_fn).is_file():
        try:
            (AUDIO_DIR / old_fn).unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": True, "album_id": album.id, "cover_filename": fname}


@app.get("/api/agency/v1/{source}/artists/{external_id}/catalog/albums/{album_id}/cover")
def agency_catalog_album_cover(source: str, external_id: int, album_id: int, request: Request, db: DbSession):
    artist = agency_catalog_artist(source, external_id, request, db)
    album = db.get(Album, album_id)
    if not album or album.artist_id != artist.id:
        raise HTTPException(404, "Veröffentlichung nicht gefunden.")
    if album.cover_filename and (AUDIO_DIR / album.cover_filename).is_file():
        mt = "image/webp" if album.cover_filename.endswith(".webp") else "image/jpeg"
        return FileResponse(AUDIO_DIR / album.cover_filename, media_type=mt, headers={"Cache-Control": "private, max-age=60", "Vary": "Cookie, Authorization"})
    a_tracks = list(db.scalars(select(Track).where(Track.album_id == album.id).order_by(Track.sort_order, Track.id)).all())
    cov_t = next((t for t in a_tracks if t.source_cover_url or (t.cover_filename and (AUDIO_DIR / t.cover_filename).is_file())), None)
    if cov_t:
        if cov_t.source_cover_url:
            return RedirectResponse(cov_t.source_cover_url, status_code=307)
        if cov_t.cover_filename and (AUDIO_DIR / cov_t.cover_filename).is_file():
            return FileResponse(AUDIO_DIR / cov_t.cover_filename, media_type="image/webp", headers={"Cache-Control": "private, max-age=60", "Vary": "Cookie, Authorization"})
    raise HTTPException(404, "Cover nicht gefunden.")


@app.put("/api/agency/v1/{source}/artists/{external_id}/releases")
def import_agency_releases(source: str, external_id: int, payload: AgencyReleaseManifest, request: Request, db: DbSession):
    """Synchronize Agency metadata while reusing its mounted audio files.

    No audio bytes are uploaded here: `source_filename` is resolved from the
    read-only Agency upload volume when a listener streams the title.
    """
    require_agency_api(request, source)
    artist_link = db.get(AgencyArtistLink, (source, external_id))
    if not artist_link:
        raise HTTPException(409, "Künstlerprofil zuerst mit SAL Music verknüpfen.")
    artist = db.get(Artist, artist_link.artist_id)
    if not artist:
        raise HTTPException(409, "Verknüpftes SAL-Music-Künstlerprofil fehlt.")
    if len({release.external_id for release in payload.releases}) != len(payload.releases):
        raise HTTPException(422, "Eine Veröffentlichung wurde mehrfach übergeben.")
    active_release_ids = {release.external_id for release in payload.releases}
    for release in payload.releases:
        if len({track.external_id for track in release.tracks}) != len(release.tracks):
            raise HTTPException(422, "Ein Track wurde mehrfach übergeben.")
        if release.release_date:
            try:
                date.fromisoformat(release.release_date)
            except ValueError as error:
                raise HTTPException(422, "Ungültiges Veröffentlichungsdatum.") from error
        release_link = db.get(AgencyReleaseLink, (source, release.external_id))
        album = db.get(Album, release_link.album_id) if release_link else None
        if album is None:
            album = Album(title=release.title.strip(), artist_id=artist.id, release_type=release.release_type)
            db.add(album)
            db.flush()
            db.add(AgencyReleaseLink(source=source, external_id=release.external_id, album_id=album.id))
        else:
            album.title, album.artist_id, album.release_type = release.title.strip(), artist.id, release.release_type
        active_track_ids = set()
        for item in release.tracks:
            suffix = Path(item.source_filename).suffix.lower()
            if not re.fullmatch(r"[0-9a-f]{32}\.(mp3|wav|ogg|opus|m4a|webm|flac)", item.source_filename) or suffix not in ALLOWED_EXTENSIONS:
                raise HTTPException(422, "Ungültige verknüpfte Audiodatei.")
            if AGENCY_RELEASE_AUDIO_DIR is None or not (AGENCY_RELEASE_AUDIO_DIR / item.source_filename).is_file():
                raise HTTPException(503, "Die verknüpfte Agency-Audiodatei ist nicht verfügbar.")
            if item.source_cover_url and not safe_http_url(item.source_cover_url, "Cover-URL"):
                raise HTTPException(422, "Ungültige Cover-URL.")
            track_link = db.get(AgencyTrackLink, (source, item.external_id))
            track = db.get(Track, track_link.track_id) if track_link else None
            marker = ("agency-" + re.sub(r"[^a-z0-9]", "", source.lower())[:38] + "-" + str(item.external_id) + suffix)[:80]
            if track is None:
                track = Track(title=item.title.strip(), filename=marker, artist_id=artist.id)
                db.add(track)
                db.flush()
                db.add(AgencyTrackLink(source=source, external_id=item.external_id, track_id=track.id))
            track.title, track.filename, track.artist_id = item.title.strip(), marker, artist.id
            track.album_id, track.sort_order, track.status = album.id, item.position, "approved"
            track.release_date, track.source_filename = release.release_date, item.source_filename
            track.source_cover_url, track.show_in_video = item.source_cover_url or None, item.show_in_video
            active_track_ids.add(item.external_id)
        stale_tracks = db.scalars(select(AgencyTrackLink).where(
            AgencyTrackLink.source == source,
            AgencyTrackLink.external_id.not_in(active_track_ids) if active_track_ids else True,
        )).all()
        for stale in stale_tracks:
            track = db.get(Track, stale.track_id)
            if track and track.album_id == album.id:
                track.status = "pending"
    for stale_release in db.scalars(select(AgencyReleaseLink).where(
        AgencyReleaseLink.source == source,
        AgencyReleaseLink.external_id.not_in(active_release_ids) if active_release_ids else True,
    )).all():
        for track in db.scalars(select(Track).where(Track.album_id == stale_release.album_id)).all():
            track.status = "pending"
    db.commit()
    return {"ok": True, "artist_id": artist.id, "releases": len(payload.releases)}


def request_db_context(request: Request):
    db = getattr(request.state, "music_db", None)
    return nullcontext(db) if db is not None else SessionLocal()


def page(request: Request, name: str, **context):
    viewer = current_user(request)
    with request_db_context(request) as db:
        settings = db.get(SiteSettings, 1)
        managed_labels = labels_for_user(db, viewer.id) if viewer else []
        managed_artists = artists_for_user(db, viewer.id) if viewer else []
        sidebar_playlists = db.scalars(select(Playlist).where(Playlist.user_id == viewer.id).order_by(Playlist.created_at.desc())).all() if viewer else []
        active_artist = active_artist_for_request(request, managed_artists)
        active_label = next((label for label in managed_labels if label.id == request.session.get("label_id")), None)
    # Fetch engagement counts in two grouped queries for tracks on this page.
    track_ids = set()
    for value in context.values():
        if isinstance(value, Track):
            track_ids.add(value.id)
        elif isinstance(value, (list, tuple)):
            track_ids.update(item.id for item in value if isinstance(item, Track))
    with request_db_context(request) as db:
        likes = dict(db.execute(select(Favorite.track_id, func.count()).where(Favorite.track_id.in_(track_ids)).group_by(Favorite.track_id)).all()) if track_ids else {}
        comment_counts = dict(db.execute(select(TrackComment.track_id, func.count()).where(TrackComment.track_id.in_(track_ids)).group_by(TrackComment.track_id)).all()) if track_ids else {}
    context.update(
        {"track_likes": likes, "track_comment_counts": comment_counts,
            "request": request,
            "site_name": SITE_NAME,
            "site_logo_available": (AUDIO_DIR / 'site-logo.png').is_file(),
            "site_footer": SITE_FOOTER,
            "suite_version": (Path("/app/VERSION").read_text(encoding="utf-8").strip().lstrip("vV") if Path("/app/VERSION").is_file() else "2.0.0"),
            "csrf_token": csrf_token(request),
            "current_user": viewer,
            "sidebar_playlists": sidebar_playlists,
            "android_app_url": os.getenv("SAL_MUSIC_ANDROID_URL", "").strip(),
            "chat_public_url": (os.getenv("CHAT_PUBLIC_URL", "").strip() or "https://chat.sal-sys.de").rstrip("/"),
            "managed_labels": managed_labels,
            "managed_artists": managed_artists,
            "managed_artist_ids": {artist.id for artist in managed_artists},
            "active_artist": active_artist,
            "active_label": active_label,
            "footer_settings": settings,
            **(MUSIC_SEO_HANDLE["build_page_seo"](request, name, context) if "MUSIC_SEO_HANDLE" in globals() and MUSIC_SEO_HANDLE else {"seo_head_html": "", "seo_related_html": ""}),
            "player_csrf_token": csrf_token(request),
        }
    )
    if "video_base" not in context:
        context["video_base"] = settings.video_public_url if settings and settings.video_public_url else "https://videos.sal-sys.de"
    context["social_base"] = settings.social_public_url if settings and settings.social_public_url else "https://social.sal-sys.de"
    return templates.TemplateResponse(request=request, name=name, context=context)


def current_user(request: Request) -> User | None:
    user_id = request.session.get("user_id")
    if not isinstance(user_id, int):
        return None
    with request_db_context(request) as db:
        user = db.scalar(
            select(User)
            .options(joinedload(User.artist), joinedload(User.label))
            .where(User.id == user_id)
        )
        if user is not None and (getattr(user, "status", None) or "active") != "active":
            request.session.clear()
            return None
        return user


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


async def checked_form(request: Request):
    form = await request.form()
    expected = request.session.get("csrf_token")
    submitted = form.get("csrf_token")
    if not isinstance(expected, str) or not isinstance(submitted, str):
        raise HTTPException(status_code=403, detail="Ungültige Formularsitzung.")
    if not secrets.compare_digest(expected, submitted):
        raise HTTPException(status_code=403, detail="Ungültiges Formular-Token.")
    return form


def require_user(request: Request, db: Session) -> User:
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if isinstance(user_id, int) else None
    if user is None or (getattr(user, "status", None) or "active") != "active":
        raise HTTPException(status_code=401, detail="Bitte zuerst anmelden.")
    return user


def require_admin(request: Request, db: Session) -> User:
    user = require_user(request, db)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Nur für Administratoren.")
    return user


def require_artist_manager(request: Request, db: Session, artist: Artist) -> User:
    user = require_user(request, db)
    if user.role != "admin" and not manages_artist(db, user.id, artist):
        raise HTTPException(status_code=403, detail="Du kannst nur dein eigenes Künstlerprofil verwalten.")
    return user


def artists_for_user(db: Session, user_id: int) -> list[Artist]:
    return list(db.scalars(select(Artist).where(or_(
        Artist.linked_user_id == user_id,
        Artist.id.in_(select(ArtistAccount.artist_id).where(ArtistAccount.user_id == user_id))
    )).order_by(Artist.name, Artist.id)).all())


@app.get('/api/agency/v1/social-profile/{agency_user_id}')
def social_profile_artists(agency_user_id: int, request: Request, db: DbSession):
    require_video_platform_api(request)
    if agency_user_id < 1:
        raise HTTPException(422, 'Ungültiges Suite-Konto.')
    link = db.get(AgencyUserLink, agency_user_id)
    artists = artists_for_user(db, link.music_user_id) if link else []
    result = []
    for artist in artists:
        tracks = db.scalars(select(Track).where(Track.artist_id == artist.id, Track.status == 'approved')
                            .order_by(Track.sort_order, Track.id)).all()
        result.append({'id': artist.id, 'name': artist.name, 'video_channel_id': artist.video_channel_id, 'tracks': [
            {'id': track.id, 'title': track.title, 'album_id': track.album_id,
             'album_title': track.album.title if track.album else '',
             'release_type': track.album.release_type if track.album else 'single',
             'cover': bool(track.cover_filename or track.source_cover_url)}
            for track in tracks]})
    return JSONResponse({'artists': result}, headers={'Cache-Control': 'no-store'})


@app.get('/api/agency/v1/sso/user-artists/{agency_user_id}')
def sso_user_artists(agency_user_id: int, request: Request, db: DbSession):
    require_video_platform_api(request)
    if agency_user_id < 1:
        raise HTTPException(422)
    link = db.get(AgencyUserLink, agency_user_id)
    artists = artists_for_user(db, link.music_user_id) if link else []
    return JSONResponse({
        'account_linked': bool(link),
        'artists': [
            {
                'id': a.id,
                'name': a.name or '',
                'handle': a.handle or '',
                'bio': a.bio or '',
                'about_text': getattr(a, 'about_text', '') or '',
                'website_url': a.website_url or '',
                'video_channel_id': a.video_channel_id,
            }
            for a in artists
        ]
    }, headers={'Cache-Control': 'no-store'})


@app.get('/api/agency/v1/sso/user-albums/{agency_user_id}')
def sso_user_albums(agency_user_id: int, request: Request, db: DbSession):
    """Liefert alle Künstler und Alben eines über SAL SSO verknüpften Benutzers (z. B. für SAL AI Music Studio)."""
    require_video_platform_api(request)
    if agency_user_id < 1:
        raise HTTPException(422)
    link = db.get(AgencyUserLink, agency_user_id)
    artists = artists_for_user(db, link.music_user_id) if link else []
    out_artists = []
    for a in artists:
        albs = db.scalars(
            select(Album).where(Album.artist_id == a.id).order_by(Album.release_date.desc(), Album.id.desc())
        ).all()
        tracks = db.scalars(
            select(Track).where(Track.artist_id == a.id).order_by(Track.album_id.desc(), Track.track_number.asc(), Track.id.desc())
        ).all()
        counts = dict(
            db.execute(
                select(Track.album_id, func.count(Track.id)).where(Track.artist_id == a.id).group_by(Track.album_id)
            ).all()
        )
        out_artists.append({
            'id': a.id,
            'name': a.name or '',
            'handle': a.handle or '',
            'profile_image_filename': a.profile_image_filename or '',
            'video_channel_id': a.video_channel_id,
            'albums': [
                {
                    'id': alb.id,
                    'title': alb.title or '',
                    'release_type': alb.release_type or 'album',
                    'release_date': alb.release_date or '',
                    'genre': getattr(alb, 'primary_genre', '') or '',
                    'track_count': int(counts.get(alb.id, 0)),
                }
                for alb in albs
            ],
            'tracks': [
                {
                    'id': t.id,
                    'album_id': t.album_id,
                    'title': t.title or '',
                    'track_number': int(getattr(t, 'track_number', 0) or 0),
                    'genre': getattr(t, 'genre', '') or '',
                    'release_date': getattr(t, 'release_date', '') or '',
                    'duration_seconds': int(getattr(t, 'duration_seconds', 0) or 0),
                    'status': getattr(t, 'status', '') or 'published',
                    'stream_url': f'/tracks/{t.id}/stream',
                    'cover_url': f'/tracks/{t.id}/cover' if getattr(t, 'cover_filename', None) else None,
                    'page_url': f'/tracks/{t.id}',
                }
                for t in tracks
            ],
        })
    return JSONResponse({'account_linked': bool(link), 'artists': out_artists}, headers={'Cache-Control': 'no-store'})


@app.post('/api/agency/v1/sso/artists/{artist_id}/albums')
async def sso_create_artist_album(artist_id: int, request: Request, db: DbSession):
    """Erstellt ein neues Album für einen per SSO autorisierten Künstler."""
    require_video_platform_api(request)
    data = await request.json()
    agency_uid = int(data.get('agency_user_id') or 0)
    is_admin = bool(data.get('is_admin'))
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, 'Künstler nicht gefunden.')
    if not is_admin:
        link = db.get(AgencyUserLink, agency_uid)
        allowed_ids = {a.id for a in artists_for_user(db, link.music_user_id)} if link else set()
        if artist_id not in allowed_ids:
            raise HTTPException(403, 'Keine Berechtigung für diesen Künstler.')
    title = str(data.get('title') or '').strip()[:160]
    if not title:
        raise HTTPException(422, 'Albumtitel erforderlich.')
    rtype = str(data.get('release_type') or 'album').strip().lower()
    if rtype not in {'single', 'ep', 'album'}:
        rtype = 'album'
    rel_date = str(data.get('release_date') or '').strip()
    if rel_date:
        try:
            date.fromisoformat(rel_date)
        except ValueError:
            rel_date = ''
    album = Album(
        artist_id=artist.id,
        title=title,
        release_type=rtype,
        release_date=rel_date or date.today().isoformat(),
        primary_genre=str(data.get('genre') or '').strip()[:80],
    )
    db.add(album)
    db.commit()
    db.refresh(album)
    return JSONResponse({
        'id': album.id,
        'title': album.title,
        'release_type': album.release_type,
        'release_date': album.release_date or '',
        'genre': getattr(album, 'primary_genre', '') or '',
        'track_count': 0,
    }, status_code=201)


@app.post('/api/agency/v1/sso/artists/{artist_id}/tracks/upload')
async def sso_upload_artist_track(
    artist_id: int,
    request: Request,
    db: DbSession,
    audio: UploadFile = File(...),
    agency_user_id: int = Form(0),
    is_admin: bool = Form(False),
    title: str = Form(''),
    album_id: str = Form(''),
    genre: str = Form(''),
    lyrics: str = Form(''),
    release_date: str = Form(''),
    cover: UploadFile | None = File(None),
):
    """Speichert einen fertigen Song aus SAL AI Music Studio direkt in ein Künstler-Album auf SAL Music."""
    require_video_platform_api(request)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, 'Künstler nicht gefunden.')
    if not is_admin:
        link = db.get(AgencyUserLink, agency_user_id)
        allowed_ids = {a.id for a in artists_for_user(db, link.music_user_id)} if link else set()
        if artist_id not in allowed_ids:
            raise HTTPException(403, 'Keine Berechtigung für diesen Künstler.')

    album = None
    if album_id.strip().isdigit():
        album = db.get(Album, int(album_id.strip()))
        if not album or album.artist_id != artist.id:
            raise HTTPException(400, 'Das gewählte Album gehört nicht zu diesem Künstler.')

    original_name = (audio.filename or 'song.wav').replace('\\', '/').rsplit('/', 1)[-1]
    extension = Path(original_name).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f'Nicht unterstütztes Audioformat ({extension}).')

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    destination = AUDIO_DIR / f'{uuid.uuid4().hex}{extension}'
    saved_paths: list[Path] = [destination]
    cover_filename: str | None = None
    try:
        file_size = 0
        with destination.open('wb') as out:
            while chunk := await audio.read(1024 * 1024):
                file_size += len(chunk)
                if file_size > MAX_AUDIO_BYTES:
                    raise HTTPException(413, 'Audiodatei zu groß.')
                out.write(chunk)
        if not file_size:
            raise HTTPException(400, 'Audiodatei ist leer.')
        parsed = await run_in_threadpool(MutagenFile, destination)
        duration = int(round(parsed.info.length)) if parsed and getattr(parsed, 'info', None) and getattr(parsed.info, 'length', None) else 0

        if cover and cover.filename:
            c_bytes = await cover.read(10 * 1024 * 1024)
            if c_bytes:
                from PIL import Image as _PilImg
                import io as _io
                COVER_DIR.mkdir(parents=True, exist_ok=True)
                with _PilImg.open(_io.BytesIO(c_bytes)) as cim:
                    cim = cim.convert('RGB')
                    cover_filename = f'{uuid.uuid4().hex}.jpg'
                    cpath = COVER_DIR / cover_filename
                    cim.save(cpath, format='JPEG', quality=90)
                    saved_paths.append(cpath)

        clean_title = title.strip()[:160] or Path(original_name).stem[:160]
        clean_date = release_date.strip() or (album.release_date if album and album.release_date else date.today().isoformat())
        max_sort = db.scalar(
            select(func.coalesce(func.max(Track.sort_order), 0)).where(
                Track.artist_id == artist.id,
                Track.album_id == (album.id if album else None),
            )
        ) or 0
        track = Track(
            artist_id=artist.id,
            album_id=album.id if album else None,
            title=clean_title,
            filename=destination.name,
            cover_filename=cover_filename,
            genre=(genre.strip()[:80] or (album.genre if album else '') or ''),
            release_date=clean_date,
            lyrics=lyrics.strip()[:20000] if lyrics else '',
            duration=duration,
            sort_order=int(max_sort) + 1,
            status='approved' if is_admin else 'pending',
        )
        db.add(track)
        db.commit()
        db.refresh(track)
        return JSONResponse({
            'ok': True,
            'track_id': track.id,
            'title': track.title,
            'album_id': track.album_id,
            'artist_id': artist.id,
            'status': track.status,
        }, status_code=201)
    except Exception:
        db.rollback()
        for p in saved_paths:
            p.unlink(missing_ok=True)
        raise


@app.put('/api/agency/v1/sso/artists/{artist_id}')
async def sso_update_artist(artist_id: int, request: Request, db: DbSession):
    require_video_platform_api(request)
    data = await request.json()
    agency_uid = int(data.get('agency_user_id') or 0)
    is_admin = bool(data.get('is_admin'))
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404)
    if not is_admin:
        link = db.get(AgencyUserLink, agency_uid)
        allowed_ids = {a.id for a in artists_for_user(db, link.music_user_id)} if link else set()
        if artist_id not in allowed_ids:
            raise HTTPException(403)
    name = str(data.get('name') or '').strip()[:150]
    if name:
        artist.name = name
    if 'bio' in data:
        artist.bio = str(data.get('bio') or '').strip()[:4000]
    if 'about_text' in data and hasattr(artist, 'about_text'):
        about_val = str(data.get('about_text') or '').strip()[:8000]
        social_links = str(data.get('social_links') or '').strip()[:2000]
        if social_links and social_links not in about_val:
            about_val = (about_val + ('\n\n' if about_val else '') + 'Social Media & Links:\n' + social_links)[:8000]
        artist.about_text = about_val
    if 'website_url' in data:
        artist.website_url = str(data.get('website_url') or '').strip()[:500] or None
    elif data.get('social_links') and not artist.website_url:
        first_link = next((ln.strip() for ln in str(data.get('social_links') or '').splitlines() if ln.strip().startswith(('http://', 'https://'))), '')
        if first_link:
            artist.website_url = first_link[:500]
    for field_key, attr in (('avatar_url', 'profile_image_filename'), ('cover_url', 'banner_image_filename')):
        img_url = str(data.get(field_key) or '').strip()
        if img_url.startswith(('http://', 'https://')) and hasattr(artist, attr):
            try:
                r = httpx.get(img_url, timeout=6.0, verify=False)
                if r.status_code == 200 and r.content and len(r.content) <= 4 * 1024 * 1024:
                    from PIL import Image as _PilImg
                    import io as _io
                    with _PilImg.open(_io.BytesIO(r.content)) as im:
                        im = im.convert('RGB')
                        fname = f"{secrets.token_hex(16)}.webp"
                        ARTIST_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
                        im.save(ARTIST_IMAGE_DIR / fname, format='WEBP', quality=84)
                        setattr(artist, attr, fname)
            except Exception:
                pass
    db.commit()
    return JSONResponse({'ok': True})


@app.post('/api/agency/v1/sso/profile-sync')
async def sso_profile_sync_receiver(request: Request, db: DbSession):
    require_video_platform_api(request)
    data = await request.json()
    agency_uid = int(data.get('agency_user_id') or 0)
    if agency_uid < 1:
        raise HTTPException(422)
    link = db.get(AgencyUserLink, agency_uid)
    if not link:
        raise HTTPException(404)
    user = db.get(User, link.music_user_id)
    if not user:
        raise HTTPException(404)
    email = str(data.get('email') or '').strip().lower()
    if email and hasattr(user, 'email'):
        existing = db.scalar(select(User).where(User.email == email, User.id != user.id))
        if not existing:
            user.email = email
    # Also sync linked primary Artist profile if present (bio, about_text, social_links, avatar, banner)
    linked_artists = artists_for_user(db, user.id)
    if linked_artists:
        art = linked_artists[0]
        short_bio = str(data.get('short_bio') or '').strip()
        about_me = str(data.get('about_me') or '').strip()
        my_story = str(data.get('my_story') or '').strip()
        social_links = str(data.get('social_links') or '').strip()
        if short_bio:
            art.bio = short_bio[:4000]
        about_parts = [p for p in (about_me, my_story) if p]
        if social_links:
            about_parts.append('Social Media & Links:\n' + social_links)
        if about_parts and hasattr(art, 'about_text'):
            art.about_text = '\n\n'.join(about_parts)[:8000]
        if social_links and not art.website_url:
            first_link = next((ln.strip() for ln in social_links.splitlines() if ln.strip().startswith(('http://', 'https://'))), '')
            if first_link:
                art.website_url = first_link[:500]
        for field_key, attr in (('avatar_url', 'profile_image_filename'), ('cover_url', 'banner_image_filename')):
            img_url = str(data.get(field_key) or '').strip()
            if img_url.startswith(('http://', 'https://')) and hasattr(art, attr):
                try:
                    r = httpx.get(img_url, timeout=6.0, verify=False)
                    if r.status_code == 200 and r.content and len(r.content) <= 4 * 1024 * 1024:
                        from PIL import Image as _PilImg
                        import io as _io
                        with _PilImg.open(_io.BytesIO(r.content)) as im:
                            im = im.convert('RGB')
                            fname = f"{secrets.token_hex(16)}.webp"
                            ARTIST_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
                            im.save(ARTIST_IMAGE_DIR / fname, format='WEBP', quality=84)
                            setattr(art, attr, fname)
                except Exception:
                    pass
    db.commit()
    return JSONResponse({'ok': True, 'detail': 'Konto & Artist synchronisiert'}, headers={'Cache-Control': 'no-store'})


def manages_artist(db: Session, user_id: int, artist: Artist) -> bool:
    if artist.linked_user_id == user_id:
        return True
    account = db.get(ArtistAccount, artist.id)
    return bool(account and account.user_id == user_id)


def active_artist_for_request(request: Request, artists: list[Artist]) -> Artist | None:
    if request.session.get("profile_mode") == "account":
        return None
    selected = request.session.get("artist_id")
    active = next((artist for artist in artists if artist.id == selected), None)
    if active is None and selected is not None:
        request.session.pop("artist_id", None)
    return active or (artists[0] if artists else None)


def migrate_artist_subscriptions(db: Session, user: User, active: Artist | None) -> None:
    if active is None or not db.scalar(select(ArtistSubscription.user_id).where(ArtistSubscription.user_id == user.id).limit(1)):
        return
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    db.execute(text("""INSERT INTO artist_profile_subscriptions (subscriber_artist_id, artist_id, created_at)
                       SELECT :active_id, artist_id, created_at FROM artist_subscriptions
                       WHERE user_id = :user_id AND artist_id <> :active_id
                       ON CONFLICT (subscriber_artist_id, artist_id) DO NOTHING"""),
               {"active_id": active.id, "user_id": user.id})
    db.execute(delete(ArtistSubscription).where(ArtistSubscription.user_id == user.id))
    db.commit()


def assign_artist_account(db: Session, artist: Artist, user_id: int | None) -> None:
    account = db.get(ArtistAccount, artist.id)
    if artist.linked_user_id == user_id and not account:
        return
    if account and account.user_id == user_id and artist.linked_user_id is None:
        return
    artist.linked_user_id = None
    if account:
        db.delete(account)
    db.flush()
    if user_id is not None:
        primary = db.scalar(select(Artist.id).where(Artist.linked_user_id == user_id, Artist.id != artist.id))
        if primary:
            db.add(ArtistAccount(artist_id=artist.id, user_id=user_id))
        else:
            artist.linked_user_id = user_id


def labels_for_user(db: Session, user_id: int) -> list[Label]:
    return list(db.scalars(select(Label).where(or_(
        Label.linked_user_id == user_id,
        Label.id.in_(select(LabelManager.label_id).where(LabelManager.user_id == user_id))
    )).order_by(Label.name, Label.id)).all())


def manages_label(db: Session, user_id: int, label_id: int | None) -> bool:
    if label_id is None:
        return False
    return bool(db.scalar(select(Label.id).where(Label.id == label_id, or_(
        Label.linked_user_id == user_id,
        Label.id.in_(select(LabelManager.label_id).where(LabelManager.user_id == user_id))
    ))))


def require_release_manager(request: Request, db: Session, artist: Artist) -> User:
    user = require_user(request, db)
    if user.role != "admin" and not manages_artist(db, user.id, artist) and not manages_label(db, user.id, artist.label_id):
        raise HTTPException(status_code=403, detail="Du kannst diese Veröffentlichung nicht verwalten.")
    if user.role != "admin" and not manages_artist(db, user.id, artist) and artist.label_id:
        request.session["label_id"] = artist.label_id
    return user


def safe_http_url(value: str, field_name: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    if len(value) > 500:
        raise HTTPException(status_code=400, detail=f"{field_name}: maximal 500 Zeichen.")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        _ = parsed.port
        has_credentials = parsed.username is not None or parsed.password is not None
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} muss eine gültige HTTP- oder HTTPS-Adresse sein.",
        ) from exc
    if (
        any(ord(character) < 32 for character in value)
        or parsed.scheme.lower() not in {"http", "https"}
        or not hostname
        or has_credentials
    ):
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} muss eine gültige HTTP- oder HTTPS-Adresse sein.",
        )
    return value


async def profile_image_payload(form, field: str) -> bytes | None:
    upload = form.get(field)
    if not isinstance(upload, FormUploadFile) or not upload.filename:
        return None
    if Path(upload.filename).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise HTTPException(status_code=400, detail="Profil- und Titelbilder müssen JPG, PNG oder WebP sein.")
    data = await upload.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Ein Profilbild darf höchstens 8 MB groß sein.")
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise HTTPException(status_code=400, detail="Das Bild hat eine zu hohe Auflösung.")
            source.verify()
        with Image.open(BytesIO(data)) as source:
            source.load()
            source.thumbnail((2400, 1600), Image.Resampling.LANCZOS)
            image = source.convert("RGBA" if "A" in source.getbands() else "RGB")
            output = BytesIO()
            image.save(output, format="WEBP", quality=86, method=6)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(status_code=400, detail="Die hochgeladene Bilddatei ist ungültig.") from exc


def encode_agency_cover(raw_cover: bytes) -> bytes:
    with Image.open(BytesIO(raw_cover)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="WEBP", quality=86, method=4)
        cover_bytes = buf.getvalue()
    return cover_bytes


def audio_metadata(path: Path) -> dict[str, str]:
    try:
        audio = MutagenFile(path, easy=True)
    except (MutagenError, OSError) as exc:
        raise HTTPException(status_code=400, detail="Audio-Metadaten konnten nicht gelesen werden.") from exc
    if audio is None or audio.tags is None:
        return {}

    def first_tag(*keys: str) -> str:
        for key in keys:
            values = audio.tags.get(key)
            if values:
                if hasattr(values, "text"):
                    values = values.text
                value = values[0] if isinstance(values, (list, tuple)) else values
                text = str(value).strip()
                if text:
                    return text
        return ""

    return {
        "title": first_tag("title", "TIT2"),
        "artist": first_tag("albumartist", "TPE2", "artist", "TPE1"),
        "musicbrainz_id": first_tag(
            "musicbrainz_albumartistid",
            "TXXX:MusicBrainz Album Artist Id",
            "musicbrainz_artistid",
            "TXXX:MusicBrainz Artist Id",
        ),
    }


def embedded_cover(path: Path) -> bytes | None:
    """Extract supported embedded cover art, re-encoding only validated images."""
    import base64
    from mutagen.flac import Picture
    try:
        audio = MutagenFile(path)
        if audio is None:
            return None
        candidates = [picture.data for picture in getattr(audio, 'pictures', []) if getattr(picture, 'data', None)]
        tags = audio.tags or {}
        for key, value in tags.items():
            if str(key).startswith('APIC') and getattr(value, 'data', None):
                candidates.append(value.data)
            elif str(key).lower() == 'covr':
                candidates.extend(bytes(item) for item in value)
            elif str(key).lower() == 'metadata_block_picture':
                for item in value:
                    try:
                        candidates.append(Picture(base64.b64decode(item, validate=True)).data)
                    except (ValueError, MutagenError):
                        continue
        for data in candidates:
            if not data or len(data) > MAX_IMAGE_BYTES:
                continue
            try:
                with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as source:
                    if source.width * source.height > MAX_IMAGE_PIXELS:
                        continue
                    source.load()
                    source.thumbnail((2400, 1600), Image.Resampling.LANCZOS)
                    image = source.convert('RGBA' if 'A' in source.getbands() else 'RGB')
                    output = BytesIO()
                    image.save(output, format='WEBP', quality=86, method=4)
                    return output.getvalue()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError):
                continue
    except (MutagenError, OSError, ValueError, TypeError):
        return None
    return None


def artist_from_metadata(db: Session, name: str, musicbrainz_id: str | None) -> Artist:
    artist = None
    if musicbrainz_id:
        artist = db.scalar(select(Artist).where(Artist.musicbrainz_id == musicbrainz_id))
    if artist is None:
        artist = db.scalar(select(Artist).where(func.lower(Artist.name) == name.lower()))
    if artist is None:
        artist = Artist(name=name, musicbrainz_id=musicbrainz_id)
        db.add(artist)
        db.flush()
    elif artist.musicbrainz_id is None and musicbrainz_id:
        artist.musicbrainz_id = musicbrainz_id
    return artist


@app.on_event("startup")
def initialize_database() -> None:
    Base.metadata.create_all(bind=engine)
    profile_columns = {
        "profile_image_filename": "VARCHAR(80)",
        "banner_image_filename": "VARCHAR(80)",
        "website_url": "VARCHAR(500)",
        "instagram_url": "VARCHAR(500)",
        "youtube_url": "VARCHAR(500)",
        "tiktok_url": "VARCHAR(500)",
        "spotify_url": "VARCHAR(500)",
        "soundcloud_url": "VARCHAR(500)",
        "banner_button_label": "VARCHAR(40)",
        "banner_button_url": "VARCHAR(500)",
    }
    existing_columns = {column["name"] for column in inspect(engine).get_columns("artists")}
    with engine.begin() as connection:
        for column, sql_type in profile_columns.items():
            if column not in existing_columns:
                connection.execute(text(f"ALTER TABLE artists ADD COLUMN {column} {sql_type}"))
        additions = {
            "artists": {
                "handle": "VARCHAR(40)",
                "social_fanpage_url": "VARCHAR(500)",
                "section_order": "VARCHAR(80) NOT NULL DEFAULT 'videos,singles,albums'",
                "about_text": "TEXT NOT NULL DEFAULT ''",
                "label_id": "INTEGER REFERENCES labels(id)",
                "video_channel_id": "INTEGER",
                "subscriber_boost": "INTEGER NOT NULL DEFAULT 0",
                "view_boost": "INTEGER NOT NULL DEFAULT 0",
                "real_name": "VARCHAR(150) NOT NULL DEFAULT ''",
                "spotify_uri": "VARCHAR(120) NOT NULL DEFAULT ''",
                "apple_artist_id": "VARCHAR(80) NOT NULL DEFAULT ''",
                "country": "VARCHAR(8) NOT NULL DEFAULT 'DE'",
            },
            "albums": {
                "release_type": "VARCHAR(10) NOT NULL DEFAULT 'album'",
                "version": "VARCHAR(120) NOT NULL DEFAULT ''",
                "original_release_date": "VARCHAR(20) NOT NULL DEFAULT ''",
                "upc_ean": "VARCHAR(32) NOT NULL DEFAULT ''",
                "label_name": "VARCHAR(150) NOT NULL DEFAULT ''",
                "c_line": "VARCHAR(200) NOT NULL DEFAULT ''",
                "p_line": "VARCHAR(200) NOT NULL DEFAULT ''",
                "primary_genre": "VARCHAR(100) NOT NULL DEFAULT ''",
                "secondary_genre": "VARCHAR(100) NOT NULL DEFAULT ''",
                "language": "VARCHAR(40) NOT NULL DEFAULT 'Deutsch'",
            },
            "labels": {
                "video_channel_id": "INTEGER",
                "profile_image_filename": "VARCHAR(80)",
                "banner_image_filename": "VARCHAR(80)",
            },
            "users": {
                "email": "VARCHAR(254)",
                "legal_accepted_at": "TIMESTAMP WITH TIME ZONE",
                "legal_version": "VARCHAR(64)",
                "status": "VARCHAR(20) NOT NULL DEFAULT 'active'",
                "membership": "VARCHAR(20) NOT NULL DEFAULT 'standard'",
                "is_premium": "BOOLEAN NOT NULL DEFAULT FALSE",
                "is_vip": "BOOLEAN NOT NULL DEFAULT FALSE",
                "is_community_partner": "BOOLEAN NOT NULL DEFAULT FALSE",
                "creator_addon_slug": "VARCHAR(40) NOT NULL DEFAULT ''",
            },
            "agency_memberships": {
                "is_community_partner": "BOOLEAN NOT NULL DEFAULT FALSE",
                "creator_addon_slug": "VARCHAR(40) NOT NULL DEFAULT ''",
            },
            "track_comments": {"author_name": "VARCHAR(150) NOT NULL DEFAULT ''", "author_avatar": "VARCHAR(255) NOT NULL DEFAULT ''"},
            "album_comments": {"author_name": "VARCHAR(150) NOT NULL DEFAULT ''", "author_avatar": "VARCHAR(255) NOT NULL DEFAULT ''"},
            "tracks": {
                "status": "VARCHAR(20) NOT NULL DEFAULT 'approved'",
                "cover_filename": "VARCHAR(80)",
                "video_filename": "VARCHAR(80)",
                "video_external_id": "VARCHAR(32)",
                "lyrics": "TEXT NOT NULL DEFAULT ''",
                "lyrics_synced": "TEXT NOT NULL DEFAULT ''",
                "lyrics_source": "VARCHAR(24) NOT NULL DEFAULT ''",
                "genre": "VARCHAR(100) NOT NULL DEFAULT ''",
                "release_date": "VARCHAR(10) NOT NULL DEFAULT ''",
                "download_allowed": "BOOLEAN NOT NULL DEFAULT FALSE",
                "rejection_reason": "TEXT NOT NULL DEFAULT ''",
                "album_id": "INTEGER REFERENCES albums(id)",
                "sort_order": "INTEGER NOT NULL DEFAULT 0",
                "label_id": "INTEGER REFERENCES labels(id)",
                "source_filename": "VARCHAR(80)",
                "source_cover_url": "VARCHAR(2048)",
                "show_in_video": "BOOLEAN NOT NULL DEFAULT TRUE",
                "is_technical": "BOOLEAN NOT NULL DEFAULT FALSE",
                "technical_vip_only": "BOOLEAN NOT NULL DEFAULT FALSE",
                "access_level": "VARCHAR(12) NOT NULL DEFAULT 'public'",
                "early_days": "INTEGER NOT NULL DEFAULT 0",
                "early_group": "VARCHAR(12) NOT NULL DEFAULT 'premium'",
                "track_number": "INTEGER NOT NULL DEFAULT 0",
                "disc_number": "INTEGER NOT NULL DEFAULT 1",
                "version": "VARCHAR(120) NOT NULL DEFAULT ''",
                "isrc": "VARCHAR(32) NOT NULL DEFAULT ''",
                "explicit_content": "BOOLEAN NOT NULL DEFAULT FALSE",
                "is_instrumental": "BOOLEAN NOT NULL DEFAULT FALSE",
                "language": "VARCHAR(40) NOT NULL DEFAULT 'Deutsch'",
                "preview_start_sec": "INTEGER NOT NULL DEFAULT 0",
                "composers": "VARCHAR(300) NOT NULL DEFAULT ''",
                "lyricists": "VARCHAR(300) NOT NULL DEFAULT ''",
                "featuring_artists": "VARCHAR(300) NOT NULL DEFAULT ''",
                "ai_used": "BOOLEAN NOT NULL DEFAULT FALSE",
            },
            "playlists": {"description": "TEXT NOT NULL DEFAULT ''", "visibility": "VARCHAR(12) NOT NULL DEFAULT 'private'", "collaboration_token": "VARCHAR(64)"},
            "site_settings": {"social_public_url": "VARCHAR(500) NOT NULL DEFAULT ''", "legal_terms": "TEXT NOT NULL DEFAULT ''", "legal_privacy": "TEXT NOT NULL DEFAULT ''", "legal_imprint": "TEXT NOT NULL DEFAULT ''", "video_public_url": "VARCHAR(500) NOT NULL DEFAULT ''", "roadmap_progress": "INTEGER NOT NULL DEFAULT 0", "planned_permissions": "TEXT NOT NULL DEFAULT '{}'"},
        }
        for table, columns in additions.items():
            if not inspect(connection).has_table(table):
                continue
            present = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, definition in columns.items():
                if name not in present:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
                    if table == "playlists" and name == "visibility":
                        connection.execute(text("UPDATE playlists SET visibility = 'unlisted' WHERE id IN (SELECT playlist_id FROM playlist_shares)"))
                    if table == "users" and name in ("is_premium", "is_vip"):
                        connection.execute(text(f"UPDATE users SET {name} = TRUE WHERE membership = :membership"), {"membership": name[3:]})
                    if table == "artists" and name == "about_text":
                        connection.execute(text(
                            "UPDATE artists SET about_text = bio WHERE length(bio) > 500"
                        ))
        connection.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS artist_handle_unique ON artists (lower(handle)) WHERE handle IS NOT NULL'))
    username = os.environ.get("SAL_ADMIN_USERNAME")
    password = os.environ.get("SAL_ADMIN_PASSWORD")
    if not username or not password:
        raise RuntimeError("SAL_ADMIN_USERNAME und SAL_ADMIN_PASSWORD müssen gesetzt sein.")
    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.username == username))
        if existing is None:
            db.add(
                User(
                    username=username,
                    password_hash=PASSWORD_HASHER.hash(password),
                    role="admin",
                )
            )
            db.commit()
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    ARTIST_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    INFO_DIR.mkdir(parents=True, exist_ok=True)
    with SessionLocal() as db:
        previous = db.get(SiteSettings, 1)
        for path, key in ((CHANGELOG_FILE, 'changelog'), (ROADMAP_FILE, 'roadmap')):
            if not path.exists():
                seed = BASE_DIR.parent / path.name
                content = seed.read_text(encoding='utf-8') if seed.is_file() else '# ' + key.title() + '\n'
                old = (getattr(previous, key, '') or '').strip() if previous else ''
                if old:
                    content += '\n\n## Bisheriger Inhalt aus der Verwaltung\n\n' + old + '\n'
                path.write_text(content, encoding='utf-8')
    try:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE albums ADD COLUMN IF NOT EXISTS release_date VARCHAR(20) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE albums ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE albums ADD COLUMN IF NOT EXISTS cover_filename VARCHAR(120) NOT NULL DEFAULT ''"))
    except Exception:
        pass


@app.get("/media/{filename}")
def artist_image(filename: str):
    if not re.fullmatch(r"[0-9a-f]{32}\.webp", filename):
        raise HTTPException(status_code=404, detail="Bild nicht gefunden.")
    path = ARTIST_IMAGE_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Bild nicht gefunden.")
    return FileResponse(
        path,
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/", name="home")
def home(request: Request, db: DbSession, q: str = ""):
    query = q.strip()[:100]
    track_query = select(Track).where(Track.status == "approved", Track.is_technical.is_(False)).options(joinedload(Track.artist)).order_by(Track.created_at.desc())
    if query:
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        track_query = (
            track_query.join(Track.artist)
            .where(
                or_(
                    Track.title.ilike(pattern, escape="\\"),
                    Artist.name.ilike(pattern, escape="\\"),
                )
            )
        )
    tracks = db.scalars(track_query).all()
    popular_tracks = db.scalars(select(Track).where(Track.status == 'approved', Track.is_technical.is_(False), Track.play_count > 0).options(joinedload(Track.artist)).order_by(Track.play_count.desc(), Track.id.desc()).limit(18)).all()
    viewer = current_user(request)
    favorite_tracks = db.scalars(select(Track).join(Favorite, Favorite.track_id == Track.id).where(Favorite.user_id == viewer.id, Track.status == 'approved').options(joinedload(Track.artist)).order_by(Track.created_at.desc()).limit(18)).all() if viewer else []
    ranking = db.execute(
        select(Artist, func.coalesce(func.sum(Track.play_count), 0).label("plays"))
        .outerjoin(Track, (Track.artist_id == Artist.id) & (Track.status == "approved"))
        .group_by(Artist.id)
        .order_by(func.coalesce(func.sum(Track.play_count), 0).desc(), Artist.name.asc())
        .limit(10)
    ).all()
    return page(request, "home.html", tracks=tracks, ranking=ranking, query=query, popular_tracks=popular_tracks, favorite_tracks=favorite_tracks)


def legal_version(settings):
    if not settings or not settings.legal_terms.strip() or not settings.legal_privacy.strip():
        return ""
    return hashlib.sha256(json.dumps([settings.legal_terms, settings.legal_privacy], ensure_ascii=False).encode()).hexdigest()


@app.on_event("startup")
def ensure_registration_email_index():
    with engine.begin() as conn:
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_music_users_email ON users (email)"))


_SAL_SSO_POLICY_CACHE: dict = {"ts": 0.0, "enforced": False, "allow_fallback": True}


def _get_sso_policy() -> tuple[bool, bool]:
    import time as _time, json as _json, urllib.request as _ureq
    now = _time.time()
    if now - float(_SAL_SSO_POLICY_CACHE["ts"]) < 5.0:
        return bool(_SAL_SSO_POLICY_CACHE["enforced"]), bool(_SAL_SSO_POLICY_CACHE["allow_fallback"])
    base = (os.environ.get("SAL_BACKEND_INTERNAL_URL") or "http://sal-backend:8000").strip().rstrip("/")
    enforced, allow_fallback = False, True
    try:
        with _ureq.urlopen(f"{base}/internal/backend/policy", timeout=1.5) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
        pol = (data or {}).get("sso_policy") or {}
        enforced = bool(pol.get("enforce_all")) or bool((pol.get("platforms") or {}).get("music"))
        allow_fallback = bool(pol.get("allow_local_admin_fallback", True))
    except Exception:
        pass
    _SAL_SSO_POLICY_CACHE.update({"ts": now, "enforced": enforced, "allow_fallback": allow_fallback})
    return enforced, allow_fallback


@app.get("/register")
def register_page(request: Request):
    sso_enforced, _ = _get_sso_policy()
    if sso_enforced:
        return RedirectResponse("/sso/start", status_code=303, headers={"Cache-Control": "no-store"})
    with request_db_context(request) as db:
        return page(request, "register.html", error=None, legal_version=legal_version(db.get(SiteSettings, 1)))


@app.post("/register")
async def register(request: Request, db: DbSession):
    sso_enforced, _ = _get_sso_policy()
    if sso_enforced:
        return RedirectResponse("/sso/start", status_code=303, headers={"Cache-Control": "no-store"})
    form = await checked_form(request)
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    email = str(form.get("email", "")).strip().lower()
    version = legal_version(db.get(SiteSettings, 1))
    def fail(message):
        return page(request, "register.html", error=message, legal_version=version, entered_username=username, entered_email=email)
    if not version or form.get("legal_version") != version or form.get("legal_accept") != "yes":
        return fail("Bitte die aktuellen AGB akzeptieren und den Datenschutz zur Kenntnis nehmen. Rechtliche Texte müssen eingerichtet sein.")
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email):
        return fail("Bitte eine gültige E-Mail-Adresse eingeben.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,50}", username):
        return fail("Benutzername: 3–50 Zeichen (Buchstaben, Zahlen, ._-).")
    if len(password) < 12 or password != form.get("password_confirm"):
        return fail("Passwörter müssen übereinstimmen und mindestens 12 Zeichen lang sein.")
    if db.scalar(select(User.id).where(or_(func.lower(User.username) == username.lower(), User.email == email))) is not None:
        return fail("Benutzername oder E-Mail-Adresse bereits vergeben.")
    user = User(username=username, email=email, password_hash=PASSWORD_HASHER.hash(password), legal_accepted_at=datetime.now(timezone.utc), legal_version=version)
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return fail("Benutzername oder E-Mail-Adresse bereits vergeben.")
    request.session.clear()
    request.session["user_id"] = user.id
    return RedirectResponse("/", status_code=303)


def profile_origins():
    with SessionLocal() as db:
        settings = db.get(SiteSettings, 1)
        values = [settings.video_public_url if settings else '', settings.social_public_url if settings else '']
    return {f'{p.scheme}://{p.netloc}' for value in (values[0] or 'https://videos.sal-sys.de', values[1] or 'https://social.sal-sys.de') if (p := urlsplit(value)).scheme == 'https' and p.netloc}


@app.middleware('http')
async def profile_cors(request, call_next):
    origin = request.headers.get('origin', '')
    path = request.url.path
    eligible = path in {'/api/profile/artist-choices', '/cp/artist/select', '/cp/label/select', '/cp/profile/select'}
    if not origin or not eligible or origin not in profile_origins():
        return await call_next(request)
    if request.method == 'OPTIONS':
        from starlette.responses import Response
        response = Response(status_code=204)
    else:
        response = await call_next(request)
    response.headers['Access-Control-Allow-Origin'] = origin
    response.headers['Access-Control-Allow-Credentials'] = 'true'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Requested-With'
    response.headers.add_vary_header('Origin')
    response.headers['Cache-Control'] = 'no-store'
    return response


def music_login_target(request):
    candidate = request.query_params.get('next') or request.session.get('login_next') or request.headers.get('referer', '')
    try:
        p = urlsplit(candidate)
        if p.scheme == 'https' and not p.username and not p.password and '\\' not in candidate and not any(ord(c) < 32 for c in candidate) and f'{p.scheme}://{p.netloc}' in profile_origins():
            return candidate
    except ValueError:
        pass
    return '/library'


@app.get("/login")
def login_page(request: Request):
    target = music_login_target(request)
    if current_user(request):
        request.session.pop('login_next', None)
        return RedirectResponse(target, status_code=303, headers={'Cache-Control': 'no-store'})
    request.session['login_next'] = target
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and (not allow_fallback or request.query_params.get("local_admin") != "1"):
        return RedirectResponse('/sso/start', status_code=303, headers={'Cache-Control': 'no-store'})
    return page(request, "login.html", error=None)


@app.get('/sso/start')
def suite_login_start(request: Request):
    if not (os.environ.get('SAL_MUSIC_SSO_SECRET') or os.environ.get('SAL_AGENCY_API_KEY', '')).strip():
        return page(request, 'login.html', error='Die SAL-Suite-Anmeldung ist noch nicht eingerichtet. Bitte die Music-Verbindung im Agency-Hauptordner einrichten und SAL Music neu starten.')
    raw_sso = (os.environ.get('SAL_SSO_URL') or '').strip().rstrip('/')
    if raw_sso.endswith('/sso'):
        raw_sso = raw_sso[:-4]
    if raw_sso.startswith(('http://', 'https://')):
        suite = raw_sso
    else:
        raw_pub = os.environ.get('SAL_SUITE_URL', 'https://sal-sys.de').rstrip('/')
        p_pub = urlsplit(raw_pub)
        h_pub = (p_pub.hostname or '').lower()
        for _pr in ('www.', 'agency.', 'sso.'):
            if h_pub.startswith(_pr):
                h_pub = h_pub[len(_pr):]
                break
        suite = f"{p_pub.scheme or 'https'}://sso.{h_pub}" + (f":{p_pub.port}" if p_pub.port else "") if (h_pub and '.' in h_pub) else raw_pub
    parts = urlsplit(suite)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise HTTPException(503, 'SAL_SUITE_URL ist nicht gültig.')
    state = secrets.token_urlsafe(32)
    request.session['suite_sso_state'] = state
    viewer = current_user(request)
    request.session.pop('suite_sso_link_uid', None)
    if request.query_params.get('link') == '1' and viewer:
        request.session['suite_sso_link_uid'] = viewer.id
    alias = request.url.hostname if request.headers.get('x-sal-direct-alias') == 'music' else None
    silent = '&silent=1' if request.query_params.get('silent') == '1' else ''
    return RedirectResponse(suite + '/agency/music-login?state=' + state + ('&alias=' + quote(alias, safe='') if alias else '') + silent, status_code=303, headers={'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'})


@app.get('/sso/callback')
def suite_login_callback(request: Request, db: DbSession, token: str = ''):
    state = request.session.pop('suite_sso_state', None)
    link_uid = request.session.pop('suite_sso_link_uid', None)
    if not state:
        raise HTTPException(400, 'Bitte die Anmeldung erneut starten.')
    try:
        key = (os.environ.get('SAL_MUSIC_SSO_SECRET') or os.environ.get('SAL_AGENCY_API_KEY', '')).strip()
        if not key:
            raise ValueError()
        claims = jwt.decode(token, key, algorithms=['HS256'], issuer='sal-agency', audience='sal-music-sso', options={'require':['exp','iat','sub','state']})
        if not secrets.compare_digest(state, claims['state']):
            raise ValueError()
        agency_id = int(claims['sub'])
        if agency_id < 1:
            raise ValueError()
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        raise HTTPException(403, 'Die Suite-Anmeldung ist ungültig oder abgelaufen.')
    if not link_uid and not db.get(AgencyUserLink, agency_id):
        is_sso_admin = (claims.get('music_admin') is True or claims.get('role') == 'admin')
        if is_sso_admin:
            claim_name = str(claims.get('name', '')).strip()
            existing_admin = db.scalar(select(User).where(func.lower(User.username) == claim_name.lower())) if claim_name else None
            if existing_admin and not db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == existing_admin.id)):
                db.add(AgencyUserLink(agency_user_id=agency_id, music_user_id=existing_admin.id))
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
        if not db.get(AgencyUserLink, agency_id) and not is_sso_admin and legal_version(db.get(SiteSettings, 1)):
            request.session['pending_music_sso'] = {'agency_id': agency_id, 'name': str(claims.get('name', 'suite'))[:100], 'role': claims.get('role'), 'music_admin': is_sso_admin, 'expires': int(datetime.now(timezone.utc).timestamp()) + 600}
            return RedirectResponse('/sso/consent', status_code=303, headers={'Cache-Control': 'no-store'})
    return complete_music_sso(request, db, agency_id, claims, link_uid)


@app.get('/sso/consent')
def sso_consent_page(request: Request, db: DbSession):
    pending = request.session.get('pending_music_sso')
    if not pending or pending['expires'] < datetime.now(timezone.utc).timestamp():
        return RedirectResponse('/login', status_code=303)
    return page(request, 'sso_consent.html', legal_version=legal_version(db.get(SiteSettings, 1)), error=None)


@app.post('/sso/consent')
async def sso_consent_submit(request: Request, db: DbSession):
    form = await checked_form(request)
    pending = request.session.get('pending_music_sso')
    if not pending or pending['expires'] < datetime.now(timezone.utc).timestamp():
        return RedirectResponse('/login', status_code=303)
    version = legal_version(db.get(SiteSettings, 1))
    email = str(form.get('email', '')).strip().lower()
    if not version or form.get('legal_version') != version or form.get('legal_accept') != 'yes' or len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email):
        return page(request, 'sso_consent.html', legal_version=version, error='Bitte E-Mail und aktuelle rechtliche Bestätigung prüfen.')
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        return page(request, 'sso_consent.html', legal_version=version, error='E-Mail bereits vergeben. Melde dich mit deinem bestehenden Music-Konto an und verknüpfe SAL Login im Profil.')
    request.session.pop('pending_music_sso', None)
    return complete_music_sso(request, db, pending['agency_id'], pending, None, email, version)


def complete_music_sso(request, db, agency_id, claims, link_uid=None, email=None, version=None):
    link = db.get(AgencyUserLink, agency_id)
    if link_uid:
        viewer = current_user(request)
        if not viewer or viewer.id != link_uid:
            raise HTTPException(403, 'Bitte erneut anmelden.')
        existing = db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == link_uid))
        if (link and link.music_user_id != link_uid) or (existing and existing.agency_user_id != agency_id):
            raise HTTPException(409, 'Eines der Konten ist bereits anderweitig verknüpft.')
        if not link:
            db.add(AgencyUserLink(agency_user_id=agency_id, music_user_id=link_uid))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise HTTPException(409, 'Kontoverknüpfung bereits vorhanden.')
        link = db.get(AgencyUserLink, agency_id)
    if link:
        user = db.get(User, link.music_user_id)
        if not user:
            raise HTTPException(409, 'Das verknüpfte Music-Konto ist nicht verfügbar.')
    else:
        base = (re.sub(r'[^A-Za-z0-9_.-]', '-', str(claims.get('name', 'suite')))[:25].strip('.-') or 'suite') + '-suite-' + str(agency_id)
        candidate, number = base, 1
        while db.scalar(select(User.id).where(func.lower(User.username) == candidate.lower())) is not None:
            number += 1
            candidate = base + '-' + str(number)
        user = User(username=candidate, password_hash=PASSWORD_HASHER.hash(secrets.token_urlsafe(48)), role='user', email=email, legal_version=version, legal_accepted_at=datetime.now(timezone.utc) if version else None)
        db.add(user)
        try:
            db.flush()
            db.add(AgencyUserLink(agency_user_id=agency_id, music_user_id=user.id))
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Konto bereits vorhanden. Bitte erneut anmelden oder bestehendes Konto verknüpfen.')
    shared = db.get(AgencyMembership, agency_id)
    if shared:
        user.is_premium, user.is_vip = shared.is_premium, shared.is_vip
        user.is_community_partner = bool(shared.is_community_partner)
        user.creator_addon_slug = shared.creator_addon_slug or ''
        user.membership = 'vip' if (shared.is_vip or shared.is_community_partner) else 'premium' if shared.is_premium else 'standard'
    else:
        store_shared_membership(db, agency_id, user.is_premium, user.is_vip)
    db.commit()
    # The signed Suite identity, not the generated local account name, determines
    # whether this account receives the requested administration privileges.
    if (claims.get('role') == 'admin' or claims.get('music_admin') is True) and user.role != 'admin':
        user.role = 'admin'
        db.commit()
    target = music_login_target(request)
    request.session.clear()
    request.session['user_id'] = user.id
    return RedirectResponse(target, status_code=303, headers={'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'})


@app.post("/login")
async def login(request: Request, db: DbSession):
    if current_user(request):
        return RedirectResponse(music_login_target(request), status_code=303)
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not allow_fallback:
        return page(request, "login.html", error="Anmeldung nur über SAL Login (SSO) erlaubt.")
    form = await checked_form(request)
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    user = db.scalar(select(User).where(User.username == username))
    if user is None or not PASSWORD_HASHER.verify(password, user.password_hash):
        return page(request, "login.html", error="Benutzername oder Passwort ist falsch.")
    if sso_enforced and allow_fallback and not bool(getattr(user, "is_admin", False)):
        return page(request, "login.html", error="Anmeldung nur über SAL Login (SSO) erlaubt.")
    if (getattr(user, "status", None) or "active") != "active":
        return page(request, "login.html", error="Dieses Konto ist deaktiviert oder gesperrt.")
    target = music_login_target(request)
    request.session.clear()
    request.session["user_id"] = user.id
    return RedirectResponse(target, status_code=303)


@app.post("/logout")
async def logout(request: Request):
    await checked_form(request)
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/account/password")
def password_page(request: Request, db: DbSession):
    require_user(request, db)
    return page(request, "password.html", error=None)


@app.post("/account/password")
async def change_password(request: Request, db: DbSession):
    form = await checked_form(request)
    user = require_user(request, db)
    current_password = str(form.get("current_password", ""))
    new_password = str(form.get("new_password", ""))
    if not PASSWORD_HASHER.verify(current_password, user.password_hash):
        return page(request, "password.html", error="Das aktuelle Passwort ist falsch.")
    if len(new_password) < 12:
        return page(request, "password.html", error="Das neue Passwort muss mindestens 12 Zeichen lang sein.")
    user.password_hash = PASSWORD_HASHER.hash(new_password)
    db.commit()
    return page(request, "password.html", error="Passwort wurde geändert.")


@app.get("/artists")
def artists_page(request: Request, db: DbSession):
    ranking = db.execute(
        select(Artist, func.coalesce(func.sum(Track.play_count), 0).label("plays"))
        .outerjoin(Track, (Track.artist_id == Artist.id) & (Track.status == "approved"))
        .group_by(Artist.id)
        .order_by(func.coalesce(func.sum(Track.play_count), 0).desc(), Artist.name.asc())
    ).all()
    return page(request, "artists.html", ranking=ranking)


@app.get('/api/agency/v1/public-artists')
def agency_public_artists(request: Request, db: DbSession):
    """Minimal public artist catalogue for SAL Videos Topic-channel discovery."""
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    artists = db.scalars(select(Artist).order_by(Artist.name)).all()
    return [{'id': artist.id, 'name': artist.name, 'video_channel_id': artist.video_channel_id,
             'profile_image_filename': artist.profile_image_filename or '',
             'banner_image_filename': artist.banner_image_filename or ''} for artist in artists]


@app.get('/api/agency/v1/public-artists/{artist_id}')
def agency_public_artist(artist_id: int, request: Request, db: DbSession):
    """Approved releases for the matching SAL Videos Topic channel."""
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404)
    tracks = db.scalars(select(Track).where(or_(Track.artist_id == artist.id, Track.album_id.in_(select(AlbumParticipant.album_id).where(AlbumParticipant.artist_id == artist.id))), Track.status == 'approved', Track.is_technical.is_(False), Track.show_in_video.is_(True))
                        .order_by(Track.created_at.desc())).all()
    return {'id': artist.id, 'name': artist.name, 'about_text': artist.about_text or '',
            'links': [artist.website_url] if artist.website_url else [],
            'label': {'id': artist.label.id, 'name': artist.label.name, 'video_channel_id': artist.label.video_channel_id} if artist.label else None,
            'profile_image_filename': artist.profile_image_filename or '',
            'banner_image_filename': artist.banner_image_filename or '',
            'tracks': [{'id': track.id, 'title': track.title, 'cover_filename': track.cover_filename or track.source_cover_url or '',
                        'album_id': track.album_id, 'album_title': track.album.title if track.album else '',
                        'sort_order': track.sort_order,
                        'release_type': track.album.release_type if track.album else 'single',
                        'has_music_video': bool(track.video_filename or track.video_external_id)} for track in tracks]}


def public_label_data(db: Session, label: Label) -> dict:
    artists = db.scalars(select(Artist).where(Artist.label_id == label.id).order_by(Artist.name, Artist.id)).all()
    tracks = db.scalars(select(Track).join(Artist, Track.artist_id == Artist.id)
                        .where(or_(Artist.label_id == label.id, Track.label_id == label.id, Track.album_id.in_(select(AlbumLabel.album_id).where(AlbumLabel.label_id == label.id))),
                               Track.status == 'approved', Track.is_technical.is_(False), Track.show_in_video.is_(True))
                        .options(joinedload(Track.artist), joinedload(Track.album))
                        .order_by(Track.artist_id, Track.sort_order, Track.id)).all()
    return {'id': label.id, 'name': label.name, 'description': label.description or '',
            'profile_image_filename': label.profile_image_filename or '',
            'video_channel_id': label.video_channel_id,
            'releases': [{'id': track.id, 'title': track.title, 'artist_id': track.artist_id,
                          'artist_name': track.artist.name, 'album_id': track.album_id,
                          'album_title': track.album.title if track.album else '',
                          'release_type': track.album.release_type if track.album else 'single',
                          'cover_filename': track.cover_filename or track.source_cover_url or '',
                          'sort_order': track.sort_order,
                          'has_music_video': bool(track.video_filename or track.video_external_id)} for track in tracks],
            'artists': [{'id': artist.id, 'name': artist.name, 'video_channel_id': artist.video_channel_id,
                         'profile_image_filename': artist.profile_image_filename or '',
                         'banner_image_filename': artist.banner_image_filename or ''} for artist in artists]}


@app.get('/api/agency/v1/public-labels')
def agency_public_labels(request: Request, db: DbSession, video_channel_id: int = 0):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    if video_channel_id < 1:
        raise HTTPException(422, 'Ungültiger Video-Channel.')
    labels = db.scalars(select(Label).where(Label.video_channel_id == video_channel_id).order_by(Label.name, Label.id)).all()
    return [public_label_data(db, label) for label in labels]


@app.get('/api/agency/v1/label-directory')
def agency_label_directory(request: Request, db: DbSession, q: str = ''):
    require_video_platform_api(request)
    query = q.strip()[:100]
    pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    labels = db.scalars(select(Label).where(Label.name.ilike(pattern, escape='\\')).order_by(Label.name, Label.id)).all()
    return [{'id': label.id, 'name': label.name, 'profile_image_filename': label.profile_image_filename or '',
             'video_channel_id': label.video_channel_id} for label in labels]


@app.get('/api/agency/v1/public-labels/{label_id}')
def agency_public_label(label_id: int, request: Request, db: DbSession):
    key = os.environ.get('SAL_AGENCY_API_KEY', '')
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, 'Label nicht gefunden.')
    return public_label_data(db, label)


@app.get('/labels')
def labels_directory(request: Request, db: DbSession, q: str = ''):
    query = q.strip()[:100]
    pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    labels = db.scalars(select(Label).where(Label.name.ilike(pattern, escape='\\')).order_by(Label.name, Label.id)).all()
    video_base = _public_video_base()
    return page(request, 'labels.html', labels=labels, query=query, video_base=video_base)


@app.get('/labels/{label_id}')
def public_label(label_id: int, request: Request, db: DbSession, view: str = 'overview'):
    if view not in {'overview', 'artists'}:
        raise HTTPException(404)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, 'Label nicht gefunden.')
    artists = db.scalars(select(Artist).where(Artist.label_id == label.id).order_by(Artist.name, Artist.id)).all()
    return page(request, 'label_profile.html', label=label, artists=artists, view=view)


def linked_video_summary(artist: Artist) -> dict:
    if not artist.video_channel_id:
        return {}
    base_url = _public_video_base()
    internal = _internal_video_base()
    if not base_url:
        return {}
    try:
        response = httpx.get(f"{internal}/internal/public/channel-summary/{artist.video_channel_id}", timeout=2.0)
        data = response.json() if response.status_code == 200 else {}
        if isinstance(data, dict) and data.get('id'):
            channel_id = int(data['id'])
            if data.get('avatar'):
                data['avatar_url'] = f'{base_url}/channels/{channel_id}/avatar'
            if data.get('banner'):
                data['banner_url'] = f'{base_url}/channels/{channel_id}/banner'
            videos = httpx.get(f'{internal}/internal/public/channel-videos/{channel_id}', timeout=2.5)
            entries = videos.json() if videos.status_code == 200 else []
            if isinstance(entries, list):
                data['videos'] = [entry for entry in entries if isinstance(entry, dict)]
                for entry in data['videos']:
                    entry['watch_url'] = f'{base_url}/watch/{entry.get("id", "")}'
                    entry['thumbnail_url'] = f'{base_url}/api/videos/{entry.get("id", "")}/thumbnail'
        return data if isinstance(data, dict) else {}
    except (httpx.HTTPError, ValueError):
        return {}


def _public_video_base(settings=None) -> str:
    if settings is None:
        with SessionLocal() as db:
            settings = db.get(SiteSettings, 1)
    configured = settings.video_public_url if settings else ''
    return configured or "https://videos.sal-sys.de"


def _internal_video_base() -> str:
    return os.environ.get("SAL_VIDEO_INTERNAL_URL", "http://sal-videos:8000").strip().rstrip("/")


def video_channel_search_raw(query: str, *, strict: bool = False) -> list[dict]:
    """Raw public channel lookup against SAL Videos (prefers fast internal Docker URL)."""
    base_url = _internal_video_base()
    if not base_url or not query:
        return []
    try:
        response = httpx.get(base_url + '/internal/public/channel-search', params={'q': query}, timeout=2.5)
        if strict:
            response.raise_for_status()
        entries = response.json() if response.status_code == 200 else []
        return [entry for entry in entries if isinstance(entry, dict) and int(entry.get('id', 0) or 0) > 0]
    except (httpx.HTTPError, ValueError, TypeError):
        if strict:
            raise HTTPException(status_code=503, detail="SAL Video ist derzeit nicht erreichbar.")
        return []


def video_channel_search(query: str, linked_channel_ids: set[int], *, strict: bool = False) -> list[dict]:
    """Public channel lookup; linked channels are represented by their Music artist only."""
    return [
        entry for entry in video_channel_search_raw(query, strict=strict)
        if int(entry.get('id', 0) or 0) not in linked_channel_ids
    ]


def artist_sections(artist: Artist) -> list[str]:
    available = ("videos", "singles", "albums")
    sections = []
    for section in artist.section_order.split(","):
        if section in available and section not in sections:
            sections.append(section)
    return sections + [section for section in available if section not in sections]


def catalog_search(db: Session, query: str, limit: int, *, for_video: bool = False):
    if not query:
        return [], []
    clean_q = query.lstrip('@')
    pattern = '%' + clean_q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    artists = db.scalars(
        select(Artist)
        .where(or_(Artist.name.ilike(pattern, escape='\\'), Artist.handle.ilike(pattern, escape='\\')))
        .order_by(Artist.name, Artist.id)
        .limit(limit)
    ).all()
    tracks = db.scalars(select(Track).join(Track.artist)
                        .where(Track.status == 'approved', Track.is_technical.is_(False),
                               or_(Track.title.ilike(pattern, escape='\\'), Artist.name.ilike(pattern, escape='\\')))
                        .where(Track.show_in_video.is_(True) if for_video else True)
                        .options(joinedload(Track.artist), joinedload(Track.album))
                        .order_by(Track.title, Track.id).limit(limit)).all()
    return artists, tracks


def _merge_linked_channel_artists(db: Session, artists: list[Artist], raw_channels: list[dict], limit: int) -> tuple[list[Artist], list[dict]]:
    """Verknüpfte SAL-Video-Channels immer als Artist-Seite anzeigen und aus eigenständigen Channels herausfiltern."""
    linked_map = {
        int(a.video_channel_id): a
        for a in db.scalars(select(Artist).where(Artist.video_channel_id.is_not(None))).all()
        if a.video_channel_id
    }
    seen_artist_ids = {a.id for a in artists}
    merged_artists = list(artists)
    standalone_channels = []
    for ch in raw_channels:
        cid = int(ch.get('id', 0) or 0)
        linked_artist = linked_map.get(cid)
        if linked_artist is not None:
            if linked_artist.id not in seen_artist_ids and len(merged_artists) < limit:
                merged_artists.append(linked_artist)
                seen_artist_ids.add(linked_artist.id)
        else:
            standalone_channels.append(ch)
    return merged_artists, standalone_channels


def karaoke_music_source(track_id, request, db):
    require_video_platform_api(request)
    track = db.get(Track, track_id)
    if not track or track.status != "approved" or not track.show_in_video or track.is_technical:
        raise HTTPException(404, "Titel nicht freigegeben.")
    enforce_release(track)
    return track


@app.get("/api/platform/video/karaoke/{track_id}")
def video_karaoke_source(track_id: int, request: Request, db: DbSession):
    track = karaoke_music_source(track_id, request, db)
    return {"id": track.id, "title": track.title, "artist": track.artist.name}


@app.put("/api/platform/video/karaoke/{track_id}")
def video_karaoke_lyrics(track_id: int, request: Request, db: DbSession, payload: dict):
    track = karaoke_music_source(track_id, request, db)
    lyrics = payload.get("lyrics")
    if not isinstance(lyrics, str) or not 0 < len(lyrics.strip()) <= 30000:
        raise HTTPException(422, "Ungültiger Songtext.")
    result = db.execute(update(Track).where(Track.id == track.id, Track.lyrics == "")
                        .values(lyrics=lyrics.strip()))
    db.commit()
    return {"updated": result.rowcount == 1}


@app.get('/api/search/studio-tracks')
def studio_track_suggestions(db: DbSession, q: str = ''):
    _, tracks = catalog_search(db, q.strip()[:100], 10, for_video=True)
    return [{'id': track.id, 'title': track.title, 'artist': track.artist.name} for track in tracks]


@app.get('/api/search/suggestions')
def search_suggestions(db: DbSession, q: str = ''):
    query = q.strip()[:100]
    artists, tracks = catalog_search(db, query, 5)
    if query:
        raw_channels = video_channel_search_raw(query, strict=False)
        artists, _ = _merge_linked_channel_artists(db, artists, raw_channels, 5)
    return {
        'artists': [{
            'id': artist.id,
            'name': artist.name,
            'handle': artist.handle or '',
            'linked': bool(artist.video_channel_id),
            'image': artist.profile_image_filename,
        } for artist in artists],
        'tracks': [{'id': track.id, 'title': track.title, 'artist': track.artist.name,
                    'image': bool(track.cover_filename or track.source_cover_url)} for track in tracks],
    }


@app.get('/api/search/channel-suggestions')
def channel_suggestions(db: DbSession, q: str = ''):
    query = q.strip()[:100]
    linked = set(db.scalars(select(Artist.video_channel_id).where(Artist.video_channel_id.is_not(None))).all()) if query else set()
    channels = video_channel_search(query, linked, strict=True)[:5] if query else []
    video_base = _public_video_base()
    return {
        'video_base': video_base,
        'channels': [{'id': channel['id'], 'name': channel['name'], 'title': channel['title'],
                      'image': bool(channel.get('avatar'))} for channel in channels],
    }


@app.get('/search')
def search(request: Request, db: DbSession, q: str = ''):
    query = q.strip()[:100]
    artists, tracks = catalog_search(db, query, 30)
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    albums = db.execute(select(Album, Artist).join(Artist, Artist.id == Album.artist_id)
        .where(Album.tracks.any(and_(Track.status == "approved", Track.is_technical.is_(False))), or_(Album.title.ilike(pattern, escape="\\"), Artist.name.ilike(pattern, escape="\\")))
        .order_by(Album.title, Album.id).limit(30)).all() if query else []
    raw_channels = video_channel_search_raw(query, strict=False) if query else []
    artists, standalone_channels = _merge_linked_channel_artists(db, artists, raw_channels, 30)
    return page(
        request,
        'search.html',
        query=query,
        artists=artists,
        tracks=tracks,
        albums=albums,
        video_channels=standalone_channels,
        video_base=_public_video_base(),
    )


@app.get("/artists/{artist_id}")
def artist_profile(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    tracks = db.scalars(
        select(Track)
        .where(Track.artist_id == artist.id, Track.status == "approved", Track.is_technical.is_(False))
        .order_by(Track.release_date.desc().nullslast(), Track.created_at.desc(), Track.id.desc())
    ).all()
    social_links = [
        ("Instagram", artist.instagram_url),
        ("YouTube", artist.youtube_url),
        ("TikTok", artist.tiktok_url),
        ("Spotify", artist.spotify_url),
        ("SoundCloud", artist.soundcloud_url),
    ]
    video_channel = linked_video_summary(artist)
    video_base = _public_video_base()
    music_likes = db.scalar(select(func.count()).select_from(Favorite).join(Track, Favorite.track_id == Track.id).where(Track.artist_id == artist.id)) or 0
    music_comments = (db.scalar(select(func.count()).select_from(TrackComment).join(Track, TrackComment.track_id == Track.id).where(Track.artist_id == artist.id)) or 0) + (db.scalar(select(func.count()).select_from(AlbumComment).join(Album, AlbumComment.album_id == Album.id).where(Album.artist_id == artist.id)) or 0)
    viewer = current_user(request)
    active_artist = active_artist_for_request(request, artists_for_user(db, viewer.id)) if viewer else None
    if viewer:
        migrate_artist_subscriptions(db, viewer, active_artist)
    music_subscribers = (db.scalar(select(func.count()).select_from(ArtistSubscription).where(ArtistSubscription.artist_id == artist.id)) or 0) + (db.scalar(select(func.count()).select_from(ArtistProfileSubscription).where(ArtistProfileSubscription.artist_id == artist.id)) or 0)
    platform_stats = {
        "likes": music_likes + int(video_channel.get("likes", 0) or 0),
        "subscribers": music_subscribers + int(artist.subscriber_boost or 0) + int(video_channel.get("subscribers", 0) or 0),
        "music_plays": (db.scalar(select(func.coalesce(func.sum(Track.play_count), 0)).where(Track.artist_id == artist.id, Track.status == 'approved')) or 0) + int(artist.view_boost or 0),
        "comments": music_comments + int(video_channel.get("comments", 0) or 0),
        "ratings": music_likes + int(video_channel.get("ratings", 0) or 0),
    }
    technical_tracks = db.scalars(select(Track).where(Track.artist_id == artist.id, Track.status == "approved", Track.is_technical.is_(True)).options(joinedload(Track.album)).order_by(Track.sort_order, Track.id)).all()
    technical_albums = sorted({t.album.id: t.album for t in technical_tracks if t.album}.values(), key=lambda a: (a.release_date or "", a.id), reverse=True)
    return page(
        request,
        "artist_profile.html",
        artist=artist,
        tracks=tracks,
        technical_tracks=technical_tracks,
        technical_albums=technical_albums,
        sections=artist_sections(artist),
        video_thumbnails={
            track.id: f'{video_base}/api/videos/{track.video_external_id}/thumbnail'
            for track in tracks
            if track.video_external_id and re.fullmatch(r"[0-9a-f]{32}", track.video_external_id)
        },
        albums=db.scalars(
            select(Album).where(or_(Album.artist_id == artist.id, Album.id.in_(select(AlbumParticipant.album_id).where(AlbumParticipant.artist_id == artist.id))))
            .where(Album.tracks.any(and_(Track.status == "approved", Track.is_technical.is_(False))))
            .order_by(Album.release_date.desc().nullslast(), Album.created_at.desc(), Album.id.desc())
        ).all(),
        social_links=[(label, url) for label, url in social_links if url],
        video_channel=video_channel,
        video_base=video_base,
        platform_stats=platform_stats,
        subscribed=bool(viewer and (db.get(ArtistProfileSubscription, (active_artist.id, artist.id)) if active_artist else db.get(ArtistSubscription, (viewer.id, artist.id)))),
        own_active_artist=bool(active_artist and active_artist.id == artist.id),
        topic_url=(video_base + '/Topic/' + str(artist.id) + '?name=' + quote(artist.name)) if video_base and not video_channel else '',
    )




@app.get("/artists/{artist_id}/catalog")
def artist_catalog_page(artist_id: int, request: Request, db: DbSession, kind: str = "all"):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    if kind not in {"all", "albums", "ep", "singles"}:
        kind = "all"
    albums = db.scalars(
        select(Album)
        .where(or_(Album.artist_id == artist.id, Album.id.in_(select(AlbumParticipant.album_id).where(AlbumParticipant.artist_id == artist.id))))
        .where(Album.tracks.any(and_(Track.status == "approved", Track.is_technical.is_(False))))
        .order_by(Album.release_date.desc().nullslast(), Album.created_at.desc(), Album.id.desc())
    ).all()
    tracks = db.scalars(
        select(Track)
        .where(Track.artist_id == artist.id, Track.status == "approved", Track.is_technical.is_(False))
        .order_by(Track.release_date.desc().nullslast(), Track.created_at.desc(), Track.id.desc())
    ).all()
    cover_by_album = {}
    for alb in albums:
        cov_tr = next((tr for tr in tracks if tr.album_id == alb.id and tr.cover_filename), None)
        if cov_tr:
            cover_by_album[alb.id] = f"/tracks/{cov_tr.id}/cover"
    return page(
        request,
        "artist_catalog.html",
        artist=artist,
        albums=albums,
        tracks=tracks,
        cover_by_album=cover_by_album,
        kind=kind,
    )


@app.get('/@{handle}')
def artist_profile_handle(handle: str, request: Request, db: DbSession):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{2,39}', handle):
        raise HTTPException(404, 'Künstlerprofil nicht gefunden.')
    artist = db.scalar(select(Artist).where(func.lower(Artist.handle) == handle.lower()))
    if not artist:
        raise HTTPException(404, 'Künstlerprofil nicht gefunden.')
    return artist_profile(artist.id, request, db)


@app.post('/artists/{artist_id}/subscribe')
async def toggle_artist_subscription(artist_id: int, request: Request, db: DbSession):
    await checked_form(request)
    user = require_user(request, db)
    if not db.get(Artist, artist_id):
        raise HTTPException(404)
    active_artist = active_artist_for_request(request, artists_for_user(db, user.id))
    if active_artist and active_artist.id == artist_id:
        raise HTTPException(422, "Das aktive Künstlerprofil kann sich nicht selbst abonnieren.")
    migrate_artist_subscriptions(db, user, active_artist)
    subscription = (db.get(ArtistProfileSubscription, (active_artist.id, artist_id))
                    if active_artist else db.get(ArtistSubscription, (user.id, artist_id)))
    if subscription:
        db.delete(subscription)
    else:
        db.add(ArtistProfileSubscription(subscriber_artist_id=active_artist.id, artist_id=artist_id)
               if active_artist else ArtistSubscription(user_id=user.id, artist_id=artist_id))
    db.commit()
    return RedirectResponse(f'/artists/{artist_id}', status_code=303)


@app.get("/artists/{artist_id}/about")
def artist_about(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    return page(request, "artist_about.html", artist=artist)


@app.get("/artists/{artist_id}/about-data")
def artist_about_data(artist_id: int, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    return {"name": artist.name, "about": artist.about_text}


@app.get("/artists/{artist_id}/manage")
def manage_artist_page(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    albums = db.scalars(select(Album).where(Album.artist_id == artist.id).order_by(Album.title)).all()
    singles = db.scalars(select(Track).where(Track.artist_id == artist.id, Track.album_id.is_(None)).order_by(Track.title, Track.id)).all()
    video_tracks = db.scalars(
        select(Track)
        .where(Track.artist_id == artist.id)
        .options(joinedload(Track.album))
        .order_by(Track.title, Track.id)
    ).all()
    album_tracks_map: dict[int, list[Track]] = {}
    for _t in sorted(video_tracks, key=lambda x: (x.track_number or 9999, x.id)):
        if _t.album_id:
            album_tracks_map.setdefault(_t.album_id, []).append(_t)
    album_genres = sorted({
        (getattr(a, "primary_genre", None) or "").strip()
        for a in albums
        if (getattr(a, "primary_genre", None) or "").strip()
    })
    channel_videos, channel_videos_error = [], ''
    if artist.video_channel_id:
        try:
            result = video_admin_request('GET', f'/internal/music/artists/{artist.id}/videos')
            if result.get('channel_id') != artist.video_channel_id or not isinstance(result.get('videos'), list):
                raise RuntimeError('Die Kanalzuordnung stimmt zwischen SAL Music und SAL Videos nicht überein.')
            channel_videos = result['videos']
        except (RuntimeError, httpx.HTTPError, ValueError) as exc:
            channel_videos_error = str(exc)
    linked_channel = linked_video_summary(artist) if artist.video_channel_id else {}
    v_base = _public_video_base()
    tracks_picker = [
        {
            "id": t.id,
            "title": t.title,
            "album": t.album.title if t.album else "Single",
            "cover_url": f"/tracks/{t.id}/cover" if (t.cover_filename or t.source_cover_url) else "",
            "video_external_id": t.video_external_id or "",
            "has_local_video": bool(t.video_filename),
        }
        for t in video_tracks
    ]
    videos_picker = [
        {
            "id": str(v.get("id") or ""),
            "title": str(v.get("title") or ""),
            "thumbnail_url": f"{v_base}/api/videos/{v.get('id')}/thumbnail" if v.get("id") else "",
            "created_at": str(v.get("created_at") or "")[:10],
        }
        for v in channel_videos
        if isinstance(v, dict) and v.get("id")
    ]
    return page(
        request,
        "artist_manage.html",
        artist=artist,
        sections=artist_sections(artist),
        albums=albums,
        singles=singles,
        album_tracks_map=album_tracks_map,
        album_genres=album_genres,
        video_tracks=video_tracks,
        channel_videos=channel_videos,
        channel_videos_error=channel_videos_error,
        linked_channel=linked_channel,
        video_base=v_base,
        tracks_picker_json=json.dumps(tracks_picker, ensure_ascii=False),
        videos_picker_json=json.dumps(videos_picker, ensure_ascii=False),
    )


@app.get("/artists/{artist_id}/video-studio")
def artist_video_studio(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, "Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    if not artist.video_channel_id:
        raise HTTPException(409, "Kein Video-Kanal mit diesem Artist-Profil verknüpft.")
    try:
        result = video_admin_request('GET', f'/internal/music/artists/{artist.id}/videos')
    except (RuntimeError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "SAL Videos ist nicht erreichbar.") from exc
    if result.get('channel_id') != artist.video_channel_id or not isinstance(result.get('videos'), list):
        raise HTTPException(409, "Die Kanalzuordnung stimmt zwischen SAL Music und SAL Videos nicht überein.")
    tracks = db.scalars(select(Track).where(Track.artist_id == artist.id, Track.status == "approved")
                        .options(joinedload(Track.album)).order_by(Track.title, Track.id)).all()
    return JSONResponse({
        "csrf_token": csrf_token(request),
        "tracks": [{"id": track.id, "title": track.title, "status": track.status,
                    "album": track.album.title if track.album else "",
                    "album_id": track.album_id, "release_type": track.album.release_type if track.album else "single",
                    "sort_order": track.sort_order, "has_cover": bool(track.cover_filename or track.source_cover_url),
                    "has_video": bool(track.video_filename or track.video_external_id),
                    "video_external_id": track.video_external_id} for track in tracks],
        "videos": result["videos"],
    }, headers={"Cache-Control": "private, no-store"})


@app.post("/artists/{artist_id}/delete")
async def delete_artist_profile(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    await checked_form(request)
    delete_artist_profile_data(db, artist)
    return RedirectResponse("/artists?notice=K%C3%BCnstlerprofil+gel%C3%B6scht.", status_code=303)


@app.get("/artists/{artist_id}/albums/{album_id}/edit")
def edit_album_page(artist_id: int, album_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    album = db.get(Album, album_id)
    if artist is None or album is None or album.artist_id != artist_id:
        raise HTTPException(status_code=404, detail="Album nicht gefunden.")
    require_artist_manager(request, db, artist)
    tracks = db.scalars(select(Track).where(Track.album_id == album_id, Track.artist_id == artist_id).order_by(Track.sort_order, Track.created_at, Track.id)).all()
    release_count = (
        (db.scalar(select(func.count(Album.id)).where(Album.artist_id == artist.id)) or 0)
        + (db.scalar(select(func.count(Track.id)).where(Track.artist_id == artist.id, Track.album_id.is_(None))) or 0)
    )
    linked_channel = linked_video_summary(artist) if artist.video_channel_id else {}
    return page(request, "album_edit.html", artist=artist, album=album, tracks=tracks, release_count=release_count, linked_channel=linked_channel)


@app.post("/artists/{artist_id}/albums/{album_id}/edit")
async def update_album(artist_id: int, album_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    album = db.get(Album, album_id)
    if artist is None or album is None or album.artist_id != artist_id:
        raise HTTPException(status_code=404, detail="Album nicht gefunden.")
    user = require_artist_manager(request, db, artist)
    form = await checked_form(request)
    title = str(form.get("title", "")).strip()
    if not title or len(title) > 200:
        raise HTTPException(status_code=400, detail="Albumtitel muss 1–200 Zeichen lang sein.")
    if album.title != title and user.role != "admin":
        for track in db.scalars(select(Track).where(Track.album_id == album.id, Track.status == "approved")):
            track.status = "pending"
            track.rejection_reason = ""
    album.title = title
    rtype = str(form.get("release_type", album.release_type or "album")).strip().lower()
    if rtype in {"single", "ep", "album"}:
        album.release_type = rtype
    album.version = str(form.get("version", "")).strip()[:120]
    album.release_date = str(form.get("release_date", "")).strip()[:20]
    album.original_release_date = str(form.get("original_release_date", "")).strip()[:20]
    album.upc_ean = str(form.get("upc_ean", "")).strip()[:32]
    album.label_name = str(form.get("label_name", "")).strip()[:150]
    album.c_line = str(form.get("c_line", "")).strip()[:200]
    album.p_line = str(form.get("p_line", "")).strip()[:200]
    album.primary_genre = str(form.get("primary_genre", "")).strip()[:100]
    album.secondary_genre = str(form.get("secondary_genre", "")).strip()[:100]
    album.language = str(form.get("language", "Deutsch")).strip()[:40] or "Deutsch"
    album.description = str(form.get("description", "")).strip()[:5000]
    cover_file = form.get("cover")
    if isinstance(cover_file, FormUploadFile) and cover_file.filename:
        raw_cover = await cover_file.read(25 * 1024 * 1024 + 1)
        if raw_cover and len(raw_cover) <= 25 * 1024 * 1024:
            ext = Path(cover_file.filename).suffix.lower()
            if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
                raise HTTPException(status_code=400, detail="Cover muss JPG, PNG oder WebP sein.")
            cov_name = f"album-{album.id}-{uuid.uuid4().hex[:12]}{ext}"
            (AUDIO_DIR / cov_name).write_bytes(raw_cover)
            album.cover_filename = cov_name
    db.commit()
    return RedirectResponse(f"/artists/{artist_id}/albums/{album_id}/edit", status_code=303)


def managed_release(artist_id: int, item_id: int, kind: str, request: Request, db: Session):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_release_manager(request, db, artist)
    item = db.get(Album if kind == "album" else Track, item_id)
    if item is None or item.artist_id != artist_id:
        raise HTTPException(status_code=404, detail="Veröffentlichung nicht gefunden.")
    return artist, item


@app.get("/artists/{artist_id}/{kind}/{item_id}/delete")
def delete_release_page(artist_id: int, kind: str, item_id: int, request: Request, db: DbSession):
    if kind not in {"albums", "tracks"}:
        raise HTTPException(status_code=404, detail="Veröffentlichung nicht gefunden.")
    artist, item = managed_release(artist_id, item_id, "album" if kind == "albums" else "track", request, db)
    return page(request, "release_delete.html", artist=artist, item=item, kind=kind)


@app.post("/artists/{artist_id}/{kind}/{item_id}/delete")
async def delete_release(artist_id: int, kind: str, item_id: int, request: Request, db: DbSession):
    if kind not in {"albums", "tracks"}:
        raise HTTPException(status_code=404, detail="Veröffentlichung nicht gefunden.")
    artist, item = managed_release(artist_id, item_id, "album" if kind == "albums" else "track", request, db)
    await checked_form(request)
    parent_album_id = item.album_id if kind == "tracks" else None
    tracks = db.scalars(select(Track).where(Track.album_id == item_id)).all() if kind == "albums" else [item]
    if any(track.artist_id != artist_id for track in tracks):
        raise HTTPException(status_code=409, detail="Das Album enthält Titel eines anderen Künstlers.")
    track_ids = [track.id for track in tracks]
    filenames = {name for track in tracks for name in (track.filename, track.cover_filename, track.video_filename) if name}
    if any(Path(name).name != name or "/" in name or "\\" in name for name in filenames):
        raise HTTPException(status_code=500, detail="Ungültiger gespeicherter Dateiname; Löschen abgebrochen.")
    if track_ids:
        for model in (Favorite, TrackDislike, PlaylistTrack, Download):
            db.execute(delete(model).where(model.track_id.in_(track_ids)))
        db.execute(delete(Track).where(Track.id.in_(track_ids)))
    if kind == "albums":
        db.execute(delete(Album).where(Album.id == item_id))
    remaining = set()
    if filenames:
        for row in db.execute(select(Track.filename, Track.cover_filename, Track.video_filename).where(
            or_(Track.filename.in_(filenames), Track.cover_filename.in_(filenames), Track.video_filename.in_(filenames))
        )):
            remaining.update(name for name in row if name)
    db.commit()
    try:
        for filename in filenames - remaining:
            (AUDIO_DIR / filename).unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Veröffentlichung gelöscht, aber mindestens eine Mediendatei konnte nicht entfernt werden. Bitte Speicher prüfen.") from exc
    user = require_user(request, db)
    if user.role != "admin" and not manages_artist(db, user.id, artist):
        return RedirectResponse("/cp/label#label-releases", status_code=303)
    if parent_album_id is not None:
        return RedirectResponse(f"/artists/{artist_id}/albums/{parent_album_id}/edit", status_code=303)
    return RedirectResponse(f"/artists/{artist_id}/manage#uploads", status_code=303)


@app.post("/artists/{artist_id}/videos")
async def upload_music_video(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    user = require_release_manager(request, db, artist)
    async with request.form():
        return await save_music_video(artist, user, request, db)


def _extract_track_id(raw: str) -> int:
    val = (raw or "").strip()
    if val.startswith("#"):
        val = val[1:].strip()
    m = re.search(r"/tracks/([0-9]+)", val)
    if m:
        return int(m.group(1))
    return int(val)


def _extract_video_id(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    m = re.search(r"([a-f0-9]{32})", val, re.I)
    if m:
        return m.group(1).lower()
    return val


async def save_music_video(artist: Artist, user: User, request: Request, db: Session):
    form = await checked_form(request)
    try:
        track_id = _extract_track_id(str(form.get("track_id", "")))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Bitte einen Titel auswählen.") from exc
    track = db.get(Track, track_id)
    if track is None or track.artist_id != artist.id:
        raise HTTPException(status_code=400, detail="Der Titel gehört nicht zu diesem Künstler.")
    video = form.get("video")
    if not isinstance(video, FormUploadFile) or not video.filename:
        raise HTTPException(status_code=400, detail="Bitte ein Musikvideo auswählen.")
    extension = Path(video.filename).suffix.lower()
    if extension not in {".mp4", ".webm"}:
        raise HTTPException(status_code=400, detail="Musikvideos müssen MP4 oder WebM sein.")
    path = AUDIO_DIR / f"{uuid.uuid4().hex}{extension}"
    old_filename = track.video_filename
    try:
        size = 0
        with path.open("wb") as output:
            while chunk := await video.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_AUDIO_BYTES:
                    raise HTTPException(status_code=413, detail="Video darf höchstens 24 GiB groß sein.")
                output.write(chunk)
        if not size:
            raise HTTPException(status_code=400, detail="Das Video ist leer.")
        track.video_filename = path.name
        track.video_external_id = None
        track.status = "approved" if user.role == "admin" else "pending"
        track.rejection_reason = ""
        db.commit()
    except Exception:
        db.rollback()
        path.unlink(missing_ok=True)
        raise
    finally:
        await video.close()
    if old_filename and not db.scalar(select(Track.id).where(
        or_(Track.filename == old_filename, Track.cover_filename == old_filename, Track.video_filename == old_filename)
    ).limit(1)):
        if Path(old_filename).name != old_filename or "/" in old_filename or "\\" in old_filename:
            raise HTTPException(status_code=500, detail="Video gespeichert, aber der alte Dateiname ist ungültig.")
        try:
            (AUDIO_DIR / old_filename).unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=500, detail="Video gespeichert, aber die alte Videodatei konnte nicht entfernt werden.") from exc
    target = "/cp/label#label-releases" if user.role != "admin" and not manages_artist(db, user.id, artist) else f"/artists/{artist.id}/manage#videos"
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return {"redirect": target}
    return RedirectResponse(target, status_code=303)

@app.post("/artists/{artist_id}/videos/link")
async def link_channel_video(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(404, "Künstlerprofil nicht gefunden.")
    user = require_release_manager(request, db, artist)
    form = await checked_form(request)
    try:
        track_id = _extract_track_id(str(form.get("track_id", "")))
    except ValueError as exc:
        raise HTTPException(400, "Bitte einen Titel auswählen.") from exc
    track = db.get(Track, track_id)
    if not track or track.artist_id != artist.id:
        raise HTTPException(400, "Der Titel gehört nicht zu diesem Künstler.")
    video_id = _extract_video_id(str(form.get("video_id", "")))
    if video_id:
        if not re.fullmatch(r"[a-f0-9]{32}", video_id) or not artist.video_channel_id:
            raise HTTPException(400, "Ungültiges Video oder kein verknüpfter Kanal.")
        try:
            result = await run_in_threadpool(video_admin_request, 'GET', f'/internal/music/artists/{artist.id}/videos')
        except (RuntimeError, httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, f'SAL Videos ist nicht erreichbar: {exc}') from exc
        if result.get('channel_id') != artist.video_channel_id or not any(
            item.get('id') == video_id for item in result.get('videos', []) if isinstance(item, dict)
        ):
            raise HTTPException(400, "Das Video ist nicht öffentlich oder gehört nicht zum verknüpften Kanal.")
    if track.video_external_id != (video_id or None):
        track.video_external_id = video_id or None
        track.status = "approved" if user.role == "admin" else "pending"
        track.rejection_reason = ""
        db.commit()
    return RedirectResponse(f"/artists/{artist.id}/manage#videos", status_code=303)


@app.get("/artists/{artist_id}/release")
def release_page(artist_id: int, request: Request, db: DbSession, kind: str = ""):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    if kind not in {"", "single", "ep", "album"}:
        raise HTTPException(status_code=400, detail="Ungültige Veröffentlichungsart.")
    release_count = (
        (db.scalar(select(func.count(Album.id)).where(Album.artist_id == artist.id)) or 0)
        + (db.scalar(select(func.count(Track.id)).where(Track.artist_id == artist.id, Track.album_id.is_(None))) or 0)
    )
    linked_channel = linked_video_summary(artist) if artist.video_channel_id else {}
    return page(request, "release.html", artist=artist, kind=kind, release_count=release_count, linked_channel=linked_channel)


@app.post("/artists/{artist_id}/manage")
async def update_artist_profile(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    form = await checked_form(request)

    name = str(form.get("name", "")).strip()
    handle = str(form.get('handle', artist.handle or '')).strip().removeprefix('@')
    if handle and not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{2,39}', handle):
        raise HTTPException(422, 'Der Profilname muss 3–40 Zeichen lang sein und darf Buchstaben, Zahlen, Punkt, Bindestrich und Unterstrich enthalten.')
    if handle and db.scalar(select(Artist.id).where(func.lower(Artist.handle) == handle.lower(), Artist.id != artist.id)):
        raise HTTPException(409, 'Dieser Profilname ist bereits vergeben.')
    bio = str(form.get("bio", "")).strip()
    about_text = str(form.get("about_text", artist.about_text)).strip()
    button_label = str(form.get("banner_button_label", "")).strip()
    fanpage_url = safe_http_url(str(form.get('social_fanpage_url', artist.social_fanpage_url or '')), 'SAL-Social-Fanpage')
    if not name or len(name) > 150:
        raise HTTPException(status_code=400, detail="Der Künstlername muss 1–150 Zeichen lang sein.")
    if len(bio) > 5000:
        raise HTTPException(status_code=400, detail="Die Beschreibung darf höchstens 5000 Zeichen lang sein.")
    if len(about_text) > 30000:
        raise HTTPException(status_code=400, detail="Der ausführliche Text darf höchstens 30000 Zeichen lang sein.")
    if len(button_label) > 40:
        raise HTTPException(status_code=400, detail="Der Button-Text darf höchstens 40 Zeichen lang sein.")
    order = [str(value) for value in form.getlist("section_order")]
    if len(order) == 4 and set(order) == {"new", "videos", "singles", "albums"}:
        order.remove("new")
    if order and (len(order) != 3 or set(order) != {"videos", "singles", "albums"}):
        raise HTTPException(status_code=400, detail="Die drei Bereiche müssen genau einmal gewählt werden.")

    button_url = safe_http_url(str(form.get("banner_button_url", "")), "Ziel des Titelbild-Buttons")
    if bool(button_label) != bool(button_url):
        raise HTTPException(status_code=400, detail="Für den Titelbild-Button bitte sowohl Text als auch Zieladresse angeben.")

    social_fields = {
        "website_url": "Website",
        "instagram_url": "Instagram",
        "youtube_url": "YouTube",
        "tiktok_url": "TikTok",
        "spotify_url": "Spotify",
        "soundcloud_url": "SoundCloud",
    }
    urls = {
        field: safe_http_url(str(form.get(field, "")), label)
        for field, label in social_fields.items()
    }
    profile_image = await profile_image_payload(form, "profile_image")
    banner_image = await profile_image_payload(form, "banner_image")

    old_images = {
        value
        for value in (artist.profile_image_filename, artist.banner_image_filename)
        if value
    }
    new_paths: list[Path] = []
    try:
        if profile_image is not None:
            filename = f"{uuid.uuid4().hex}.webp"
            path = ARTIST_IMAGE_DIR / filename
            path.write_bytes(profile_image)
            new_paths.append(path)
            artist.profile_image_filename = filename
        elif form.get("remove_profile_image") == "on":
            artist.profile_image_filename = None

        if banner_image is not None:
            filename = f"{uuid.uuid4().hex}.webp"
            path = ARTIST_IMAGE_DIR / filename
            path.write_bytes(banner_image)
            new_paths.append(path)
            artist.banner_image_filename = filename
        elif form.get("remove_banner_image") == "on":
            artist.banner_image_filename = None

        artist.name = name
        artist.real_name = str(form.get("real_name", "")).strip()[:150]
        artist.spotify_uri = str(form.get("spotify_uri", "")).strip()[:120]
        artist.apple_artist_id = str(form.get("apple_artist_id", "")).strip()[:80]
        country_val = re.sub(r"[^A-Za-z]", "", str(form.get("country", "DE")).strip().upper())[:8]
        artist.country = country_val or "DE"
        artist.handle = handle or None
        artist.social_fanpage_url = fanpage_url
        artist.bio = bio
        artist.about_text = about_text
        artist.website_url = urls["website_url"]
        artist.instagram_url = urls["instagram_url"]
        artist.youtube_url = urls["youtube_url"]
        artist.tiktok_url = urls["tiktok_url"]
        artist.spotify_url = urls["spotify_url"]
        artist.soundcloud_url = urls["soundcloud_url"]
        artist.banner_button_label = button_label or None
        artist.banner_button_url = button_url
        if order:
            artist.section_order = ",".join(order)
        db.commit()
    except Exception as exc:
        db.rollback()
        for path in new_paths:
            path.unlink(missing_ok=True)
        if isinstance(exc, IntegrityError):
            raise HTTPException(409, 'Dieser Profilname ist bereits vergeben.') from exc
        raise

    current_images = {artist.profile_image_filename, artist.banner_image_filename}
    for filename in old_images - current_images:
        (ARTIST_IMAGE_DIR / filename).unlink(missing_ok=True)
    return RedirectResponse(f"/artists/{artist.id}", status_code=303)


@app.get("/admin")
def admin_page(request: Request, db: DbSession, q: str = ""):
    require_admin(request, db)
    artists = db.scalars(
        select(Artist).options(joinedload(Artist.linked_user)).order_by(Artist.name)
    ).all()
    settings = db.get(SiteSettings, 1)
    try:
        planned_permissions = json.loads(settings.planned_permissions or '{}') if settings else {}
        if not isinstance(planned_permissions, dict):
            planned_permissions = {}
    except (TypeError, ValueError):
        planned_permissions = {}
    users = db.scalars(select(User).order_by(User.username)).all()
    labels = db.scalars(select(Label).options(joinedload(Label.linked_user)).order_by(Label.name)).all()
    artist_account_ids = {artist.id: artist.linked_user_id for artist in artists}
    artist_account_ids.update({row.artist_id: row.user_id for row in db.scalars(select(ArtistAccount)).all()})
    label_managers = {}
    for label_id, manager_id, username in db.execute(select(LabelManager.label_id, User.id, User.username).join(User, User.id == LabelManager.user_id).order_by(User.username)):
        label_managers.setdefault(label_id, []).append({"id": manager_id, "username": username})
    pending = db.scalars(
        select(Track).where(Track.status == "pending")
        .options(joinedload(Track.artist), joinedload(Track.album))
        .order_by(Track.created_at)
    ).all()
    video_channels, video_channels_error = [], ''
    video_statistics, video_statistics_error = {}, ''
    try:
        video_channels = video_admin_request('GET', '/internal/music/admin/channels').get('channels', [])
    except (RuntimeError, httpx.HTTPError) as exc:
        video_channels_error = str(exc)
    try:
        video_statistics = video_admin_request('GET', '/internal/music/admin/statistics')
    except (RuntimeError, httpx.HTTPError, ValueError) as exc:
        video_statistics_error = str(exc)
    results = []
    search_error = None
    if q.strip():
        try:
            response = httpx.get(
                "https://musicbrainz.org/ws/2/artist/",
                params={"query": q.strip(), "fmt": "json", "limit": 10},
                headers={"User-Agent": "SAL-Music/1.0 (self-hosted music library)"},
                timeout=8.0,
            )
            response.raise_for_status()
            results = response.json().get("artists", [])
        except (httpx.HTTPError, ValueError) as exc:
            search_error = f"MusicBrainz-Suche fehlgeschlagen: {exc}"
    from app.module_manager import get_music_modules_view_data
    from app.modules.storage_compression import render_music_storage_admin_section
    from app.modules.ai_lyrics import render_ai_lyrics_admin_section
    mod_view = get_music_modules_view_data(db)
    tmp_dir_env = Path(os.environ.get("TMPDIR", "/data/tmp")).resolve() if os.environ.get("TMPDIR") else None
    storage_flash = str(request.session.pop("storage_flash", "") or "")
    storage_html = render_music_storage_admin_section(
        db,
        AUDIO_DIR,
        ARTIST_IMAGE_DIR,
        AGENCY_RELEASE_AUDIO_DIR,
        csrf_token(request),
        tmp_dir=tmp_dir_env,
        flash_message=storage_flash,
    )
    ai_lyrics_flash = str(request.session.pop("ai_lyrics_flash", "") or "")
    ai_lyrics_html = render_ai_lyrics_admin_section(
        db,
        csrf_token(request),
        flash_message=ai_lyrics_flash,
    )
    seo_html = MUSIC_SEO_HANDLE["render_embedded_admin"](request, csrf_token=csrf_token(request)) if "MUSIC_SEO_HANDLE" in globals() and MUSIC_SEO_HANDLE else ""
    return page(
        request,
        "admin.html",
        seo_html=seo_html,
        artists=artists,
        users=users,
        labels=labels,
        artist_account_ids=artist_account_ids,
        label_managers=label_managers,
        pending=pending,
        settings=settings,
        video_internal_url=_internal_video_base(),
        video_legacy_url=os.environ.get("SAL_VIDEO_URL", ""),
        roadmap_items=db.scalars(select(RoadmapItem).order_by(RoadmapItem.id.desc())).all(),
        planned_permissions=planned_permissions,
        changelog_text=read_info_file(CHANGELOG_FILE),
        roadmap_text=read_info_file(ROADMAP_FILE),
        results=results,
        query=q,
        search_error=search_error,
        video_channels=video_channels,
        video_channels_error=video_channels_error,
        video_statistics=video_statistics,
        video_statistics_error=video_statistics_error,
        music_modules=mod_view["modules"],
        music_plugins=mod_view["plugins"],
        storage_html=storage_html,
        ai_lyrics_html=ai_lyrics_html,
    )

@app.post('/admin/group-permissions')
async def save_group_permissions(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    keys = ('video_offline', 'movies', 'ad_free', 'music_offline', 'early_access', 'comment_badge')
    permissions = {group + '_' + key: form.get(group + '_' + key) == '1' for group in ('premium', 'vip') for key in keys}
    settings = db.get(SiteSettings, 1)
    if not settings:
        settings = SiteSettings(id=1)
        db.add(settings)
    settings.planned_permissions = json.dumps(permissions)
    db.commit()
    return RedirectResponse('/admin#gruppen', status_code=303)


@app.post('/admin/video-statistics/{kind}/{item_id}')
async def update_video_statistics(kind: str, item_id: str, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    if kind == 'channels' and item_id.isdecimal():
        fields = ('subscribers',)
    elif kind == 'videos' and re.fullmatch(r'[a-f0-9]{32}', item_id):
        fields = ('views', 'likes')
    else:
        raise HTTPException(404)
    values = {}
    for field in fields:
        value = str(form.get(field, ''))
        if not value.isdecimal() or int(value) > 1_000_000_000:
            raise HTTPException(422, 'Zusätzliche Werte müssen zwischen 0 und 1000000000 liegen.')
        values[field] = value
    try:
        await run_in_threadpool(video_admin_request, 'POST', f'/internal/music/admin/statistics/{kind}/{item_id}', values)
    except (RuntimeError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f'SAL-Video-Statistiken konnten nicht gespeichert werden: {exc}') from exc
    return RedirectResponse('/admin#video-statistics', status_code=303)


@app.post("/admin/platform-links")
async def update_platform_links(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    value = str(form.get("video_public_url", "")).strip().rstrip("/")
    try:
        parts = urlsplit(value)
        if (len(value) > 500 or parts.scheme != "https" or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment
                or any(c.isspace() for c in value) or "\\" in value):
            raise ValueError()
        _ = parts.port
    except ValueError:
        raise HTTPException(400, "Bitte eine gültige öffentliche HTTPS-Basis-URL eingeben.")
    settings = db.get(SiteSettings, 1)
    if settings is None:
        settings = SiteSettings(id=1)
        db.add(settings)
    social = str(form.get("social_public_url", "https://social.sal-sys.de")).strip().rstrip("/")
    try:
        p = urlsplit(social)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.path or p.query or p.fragment or len(social)>500 or any(c.isspace() or c in '<>"\\' for c in social):
            raise ValueError()
        _ = p.port
    except ValueError:
        raise HTTPException(400, "Ungültige SAL-Social-Hauptdomain.")
    settings.social_public_url = social
    settings.video_public_url = value
    db.commit()
    return RedirectResponse("/admin#platform-links", status_code=303)


@app.post("/admin/site-settings")
async def update_site_settings(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    changelog = str(form.get("changelog", read_info_file(CHANGELOG_FILE))).strip()
    roadmap = str(form.get("roadmap", "")).strip()
    if len(changelog) > 30000 or len(roadmap) > 30000:
        raise HTTPException(status_code=400, detail="Changelog und Roadmap dürfen jeweils höchstens 30000 Zeichen lang sein.")
    github = safe_http_url(str(form.get("github_url", "")), "GitHub-Link") or ""
    donation = safe_http_url(str(form.get("donation_url", "")), "Spendenlink") or ""
    try:
        progress = int(str(form.get("roadmap_progress", "0")))
    except ValueError:
        raise HTTPException(status_code=400, detail="Roadmap-Fortschritt muss zwischen 0 und 100 liegen.")
    if not 0 <= progress <= 100:
        raise HTTPException(status_code=400, detail="Roadmap-Fortschritt muss zwischen 0 und 100 liegen.")
    settings = db.get(SiteSettings, 1)
    if settings is None:
        settings = SiteSettings(id=1)
        db.add(settings)
    settings.changelog = changelog
    settings.roadmap = roadmap
    settings.roadmap_progress = progress
    settings.github_url = github
    settings.donation_url = donation
    CHANGELOG_FILE.write_text(changelog + '\n', encoding='utf-8')
    ROADMAP_FILE.write_text(roadmap + '\n', encoding='utf-8')
    db.commit()
    return RedirectResponse("/admin#website", status_code=303)


@app.post('/admin/changelog')
async def admin_changelog(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    content = str(form.get('changelog', ''))
    if len(content) > 30000:
        raise HTTPException(422)
    CHANGELOG_FILE.write_text(content.strip() + '\n', encoding='utf-8')
    return {'ok': True}


@app.post('/admin/roadmap/{item_id}')
async def admin_roadmap(item_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    version, title, description = (str(form.get(key, '')).strip() for key in ('version', 'title', 'description'))
    try:
        progress = int(str(form.get('progress', '0')))
    except ValueError:
        raise HTTPException(422)
    action = str(form.get('action', 'save'))
    if action not in ('save', 'delete') or not version or len(version) > 40 or not title or len(title) > 200 or len(description) > 3000 or not 0 <= progress <= 100:
        raise HTTPException(422)
    item = db.get(RoadmapItem, item_id) if item_id else None
    if item_id and not item:
        raise HTTPException(404)
    if action == 'delete' and item:
        db.delete(item)
    elif action == 'save':
        if not item:
            item = RoadmapItem()
            db.add(item)
        item.version, item.title, item.description, item.progress = version, title, description, progress
    db.commit()
    return RedirectResponse('/admin#website', status_code=303)


@app.post('/admin/site-logo')
async def admin_site_logo(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    image = form.get('image')
    if not isinstance(image, FormUploadFile):
        raise HTTPException(422)
    data = await image.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413)
    try:
        with Image.open(BytesIO(data), formats=['PNG', 'JPEG', 'WEBP']) as picture:
            if picture.width * picture.height > 16_000_000:
                raise HTTPException(413)
            picture.thumbnail((1280, 1280))
            picture.convert('RGBA').save(AUDIO_DIR / 'site-logo.png', 'PNG')
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, 'Bitte ein gültiges Bild auswählen.')
    return RedirectResponse('/admin#website', status_code=303)


@app.post('/admin/site-logo/delete')
async def admin_site_logo_delete(request: Request, db: DbSession):
    require_admin(request, db)
    await checked_form(request)
    (AUDIO_DIR / 'site-logo.png').unlink(missing_ok=True)
    return RedirectResponse('/admin#website', status_code=303)


@app.get('/site-logo')
def site_logo():
    path = AUDIO_DIR / 'site-logo.png'
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})


def read_music_changelog() -> str:
    repo_file = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
    if repo_file.is_file():
        return read_info_file(repo_file)
    return read_info_file(CHANGELOG_FILE)


def _render_music_changelog_html(md_text: str) -> str:
    if not (md_text or "").strip():
        return "<p>Noch keine Einträge vorhanden.</p>"
    def _inline(line: str) -> str:
        s = html.escape(line)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        return s
    parts: list[str] = []
    in_list = False
    for raw in md_text.splitlines():
        line = raw.strip()
        if not line:
            if in_list:
                parts.append("</ul>"); in_list = False
            continue
        if line.startswith("# "):
            if in_list: parts.append("</ul>"); in_list = False
            parts.append(f'<h2 style="margin-top:0">{_inline(line[2:])}</h2>')
        elif line.startswith("## "):
            if in_list: parts.append("</ul>"); in_list = False
            parts.append(f"<h3>{_inline(line[3:])}</h3>")
        elif line.startswith("- ") or line.startswith("* "):
            if not in_list:
                parts.append("<ul>"); in_list = True
            parts.append(f"<li>{_inline(line[2:])}</li>")
        else:
            if in_list: parts.append("</ul>"); in_list = False
            parts.append(f"<p>{_inline(line)}</p>")
    if in_list:
        parts.append("</ul>")
    return "".join(parts)


@app.get("/changelog")
def changelog_page(request: Request, db: DbSession):
    return page(request, "info_page.html", heading="Changelog", content=read_music_changelog())


@app.get("/roadmap")
def roadmap_page(request: Request, db: DbSession):
    settings = db.get(SiteSettings, 1)
    return page(request, "info_page.html", heading="Roadmap", content="", roadmap_progress=settings.roadmap_progress if settings else 0, roadmap_items=db.scalars(select(RoadmapItem).order_by(RoadmapItem.id.desc())).all())


def read_info_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


LEGAL_PAGES = {"agb": ("AGB", "legal_terms"), "datenschutz": ("Datenschutzerklärung", "legal_privacy"), "impressum": ("Impressum", "legal_imprint")}


def legal_document(db, name):
    heading, field = LEGAL_PAGES[name]
    settings = db.get(SiteSettings, 1)
    content = getattr(settings, field, "") if settings else ""
    return heading, content or (IMPRESSUM_TEXT if name == "impressum" else "Noch nicht hinterlegt.")


@app.post("/admin/legal")
async def update_legal(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    values = {field: str(form.get(field, "")).strip() for _, field in LEGAL_PAGES.values()}
    if any(len(value) > 100000 for value in values.values()):
        raise HTTPException(422, "Maximal 100000 Zeichen pro Dokument.")
    settings = db.get(SiteSettings, 1)
    if not settings:
        settings = SiteSettings(id=1)
        db.add(settings)
    for field, value in values.items():
        setattr(settings, field, value)
    db.commit()
    return RedirectResponse("/admin#legal", status_code=303)


@app.get("/agb")
@app.get("/datenschutz")
def legal_page(request: Request, db: DbSession):
    heading, content = legal_document(db, request.url.path.rsplit("/", 1)[-1])
    return page(request, "info_page.html", heading=heading, content=content)


@app.get("/info/{page_name}.json")
def info_data(page_name: str, db: DbSession):
    if page_name in LEGAL_PAGES:
        heading, content = legal_document(db, page_name)
        return JSONResponse({"title": heading, "content": content}, headers={"Cache-Control": "no-store"})
    if page_name == "changelog":
        md = read_music_changelog()
        return {"title": "Changelog · SAL Music", "content": md, "html": _render_music_changelog_html(md)}
    if page_name == "roadmap":
        settings = db.get(SiteSettings, 1)
        items = db.scalars(select(RoadmapItem).order_by(RoadmapItem.id.desc())).all()
        entries = '\n\n'.join(f'{item.version} · {item.title}\n{item.description}\nFortschritt: {item.progress} %' for item in items)
        items_html = "".join(
            f'<article style="padding:12px 14px;border:1px solid rgba(128,128,128,.25);border-radius:10px;margin-bottom:10px">'
            f'<strong>{html.escape(item.version)} · {html.escape(item.title)}</strong>'
            f'<p style="margin:6px 0">{html.escape(item.description)}</p>'
            f'<progress max="100" value="{item.progress}" style="width:100%"></progress> <small>{item.progress} %</small></article>'
            for item in items
        ) or "<p>Noch keine Roadmap-Punkte angelegt.</p>"
        return {
            "title": "Roadmap · SAL Music",
            "content": entries or "Noch keine Roadmap-Punkte angelegt.",
            "html": items_html,
            "progress": settings.roadmap_progress if settings else 0,
        }
    raise HTTPException(status_code=404, detail="Inhalt nicht gefunden.")


@app.post("/admin/artists")
async def create_artist(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    name = str(form.get("name", "")).strip()
    bio = str(form.get("bio", "")).strip()
    mbid = str(form.get("musicbrainz_id", "")).strip() or None
    user_value = str(form.get("user_id", "")).strip()
    if not name or len(name) > 150:
        raise HTTPException(status_code=400, detail="Künstlername muss 1–150 Zeichen lang sein.")
    if mbid and not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        mbid,
    ):
        raise HTTPException(status_code=400, detail="Ungültige MusicBrainz-ID.")
    if mbid and db.scalar(select(Artist).where(Artist.musicbrainz_id == mbid)):
        raise HTTPException(status_code=409, detail="Dieses MusicBrainz-Profil ist bereits angelegt.")
    try:
        linked_user_id = int(user_value) if user_value else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Ungültige Benutzer-Auswahl.")
    if linked_user_id is not None and db.get(User, linked_user_id) is None:
        raise HTTPException(status_code=400, detail="Ausgewählter Benutzer existiert nicht.")
    artist = Artist(
        name=name,
        bio=bio,
        musicbrainz_id=mbid,
    )
    db.add(artist)
    db.flush()
    assign_artist_account(db, artist, linked_user_id)
    db.commit()
    return RedirectResponse("/admin#artist-list", status_code=303)


@app.post('/admin/artists/{artist_id}/statistics')
async def update_artist_statistics(artist_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, 'Künstlerprofil nicht gefunden.')
    values = []
    for field in ('subscribers', 'views'):
        value = str(form.get(field, ''))
        if not value.isdecimal() or int(value) > 1_000_000_000:
            raise HTTPException(422, 'Zusatzwerte müssen zwischen 0 und 1000000000 liegen.')
        values.append(int(value))
    artist.subscriber_boost, artist.view_boost = values
    db.commit()
    return RedirectResponse('/admin#artist-list', status_code=303)


@app.post("/admin/artists/{artist_id}/link")
async def link_artist(artist_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    artist = db.scalar(select(Artist).where(Artist.id == artist_id).with_for_update())
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    user_value = str(form.get("user_id", "")).strip()
    try:
        user_id = int(user_value) if user_value else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Ungültige Benutzer-Auswahl.")
    if user_id is not None and db.get(User, user_id) is None:
        raise HTTPException(status_code=400, detail="Ausgewählter Benutzer existiert nicht.")
    assign_artist_account(db, artist, user_id)
    db.commit()
    return RedirectResponse("/admin#artist-list", status_code=303)


@app.post("/admin/artists/{artist_id}/label")
async def link_artist_label(artist_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    artist = db.get(Artist, artist_id)
    if not artist:
        raise HTTPException(404, "Künstlerprofil nicht gefunden.")
    value = str(form.get("label_id", "")).strip()
    if value and (not value.isdecimal() or not db.get(Label, int(value))):
        raise HTTPException(400, "Ungültige Label-Auswahl.")
    artist.label_id = int(value) if value else None
    db.commit()
    return RedirectResponse("/admin#artist-list", status_code=303)


@app.post('/admin/artists/{artist_id}/video-channel')
async def link_artist_video_channel(artist_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(404, 'Künstlerprofil nicht gefunden.')
    try:
        channel_id = int(str(form.get('channel_id', '0') or '0'))
    except ValueError:
        raise HTTPException(400, 'Ungültige Video-Channel-Auswahl.')
    if channel_id < 0:
        raise HTTPException(400, 'Ungültige Video-Channel-Auswahl.')
    if artist.video_channel_id not in (None, 0, channel_id):
        raise HTTPException(409, 'Dieses Artist-Profil ist bereits mit einem anderen SAL-Videos-Channel verknüpft.')
    if channel_id:
        other_artist = db.scalar(select(Artist).where(Artist.video_channel_id == channel_id, Artist.id != artist.id))
        if other_artist:
            raise HTTPException(409, 'Dieser SAL-Videos-Channel ist bereits mit einem anderen Artist-Profil verknüpft.')
    try:
        if channel_id:
            video_admin_request('POST', '/internal/music/admin/channel-link',
                                {'artist_id': str(artist.id), 'channel_id': str(channel_id)})
        elif artist.video_channel_id:
            video_admin_request('POST', '/internal/music/admin/channel-unlink', {'artist_id': str(artist.id)})
    except (RuntimeError, httpx.HTTPError) as exc:
        raise HTTPException(502, 'SAL-Videos-Verknüpfung fehlgeschlagen: ' + str(exc))
    artist.video_channel_id = channel_id or None
    db.commit()
    return RedirectResponse('/admin#artist-list', status_code=303)


@app.post("/tracks")
async def upload_track(
    request: Request,
    db: DbSession,
    audios: list[UploadFile] = File(...),
):
    form = await checked_form(request)
    user = require_user(request, db)
    if not audios:
        raise HTTPException(status_code=400, detail="Bitte mindestens eine Audiodatei auswählen.")
    release_type = str(form.get("release_type", "")).strip()
    release_title = str(form.get("release_title", "")).strip()
    if release_type:
        limits = {"single": (1, 1), "ep": (2, 6), "album": (7, 30)}
        if release_type not in limits:
            raise HTTPException(status_code=400, detail="Ungültige Veröffentlichungsart.")
        minimum, maximum = limits[release_type]
        if not minimum <= len(audios) <= maximum:
            raise HTTPException(status_code=400, detail=f"Für diese Veröffentlichung sind {minimum} bis {maximum} Titel erforderlich.")
        if not release_title or len(release_title) > 200:
            raise HTTPException(status_code=400, detail="Der Veröffentlichungstitel muss 1–200 Zeichen lang sein.")
    elif len(audios) > MAX_BATCH_FILES:
        raise HTTPException(status_code=413, detail=f"Pro Upload sind höchstens {MAX_BATCH_FILES} Dateien erlaubt.")
    for audio in audios:
        if Path(audio.filename or "").suffix.lower() not in ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail="Nicht unterstütztes Audioformat in der Auswahl.")

    artist_value = str(form.get("artist_id", "")).strip()
    label_value = str(form.get('collaboration_label_id', '')).strip()
    collaboration_label = None
    collaboration_artists = set()
    if label_value:
        if not label_value.isdecimal() or release_type not in {'album', 'ep'}:
            raise HTTPException(422, 'Ungültige Label-Veröffentlichung.')
        collaboration_label = db.get(Label, int(label_value))
        if not collaboration_label:
            raise HTTPException(404, 'Label nicht gefunden.')
        if user.role != 'admin' and not manages_label(db, user.id, collaboration_label.id):
            raise HTTPException(403, 'Dieses Label ist deinem Konto nicht zugeordnet.')
        values = form.getlist('collaboration_artist_ids')
        if any(not str(value).isdecimal() or int(value) < 1 for value in values):
            raise HTTPException(422, 'Ungültige Künstlerauswahl.')
        collaboration_artists = {int(value) for value in values}
        if collaboration_artists and set(db.scalars(select(Artist.id).where(Artist.id.in_(collaboration_artists))).all()) != collaboration_artists:
            raise HTTPException(422, 'Künstlerprofil nicht gefunden.')
    selected_artist = None
    if artist_value:
        try:
            artist_id = int(artist_value)
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiges Künstlerprofil.")
        selected_artist = db.get(Artist, artist_id)
        if selected_artist is None:
            raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
        if collaboration_label and selected_artist.label_id != collaboration_label.id:
            raise HTTPException(403, 'Der Hauptkünstler muss diesem Label zugeordnet sein.')
        if user.role != "admin" and not manages_artist(db, user.id, selected_artist) and not collaboration_label:
            raise HTTPException(status_code=403, detail="Du kannst nur Musik für dein verknüpftes Profil hochladen.")
    elif user.role != "admin":
        user_artists = artists_for_user(db, user.id)
        selected_artist = active_artist_for_request(request, user_artists) or (user_artists[0] if user_artists else None)
        if selected_artist is None:
            raise HTTPException(status_code=403, detail="Dein Konto ist mit keinem Künstlerprofil verknüpft.")

    title_override = str(form.get("title", "")).strip()
    lyrics = str(form.get("lyrics", "")).strip()
    genre = str(form.get("genre", "")).strip()
    release_date = str(form.get("release_date", "")).strip()
    if len(title_override) > 200 or len(lyrics) > 30000 or len(genre) > 100:
        raise HTTPException(status_code=400, detail="Titel, Genre oder Liedtext ist zu lang.")
    if release_date:
        try:
            date.fromisoformat(release_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiges Veröffentlichungsdatum.")
    album_value = str(form.get("album_id", "")).strip()
    album = None
    if album_value:
        try:
            album = db.get(Album, int(album_value))
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiges Album.")
        if album is None or selected_artist is None or album.artist_id != selected_artist.id:
            raise HTTPException(status_code=400, detail="Das Album gehört nicht zum gewählten Künstler.")
    cover = await profile_image_payload(form, "cover")
    if release_type and selected_artist is None:
        raise HTTPException(status_code=400, detail="Ein Künstlerprofil ist erforderlich.")
    if release_type and album is not None:
        raise HTTPException(status_code=400, detail="Für eine neue Veröffentlichung darf kein bestehendes Album gewählt werden.")
    if release_type == "single":
        title_override = release_title
    video = form.get("video")
    has_video = isinstance(video, FormUploadFile) and bool(video.filename)
    if len(audios) != 1 and (title_override or lyrics or (cover and not release_type) or has_video):
        raise HTTPException(status_code=400, detail="Titel, Liedtext, Cover und Video können nur für einzelne Dateien angegeben werden.")

    saved_paths: list[Path] = []
    batch_size = 0
    try:
        if release_type in {"ep", "album"} and selected_artist:
            album = Album(title=release_title, artist_id=selected_artist.id, release_type=release_type)
            db.add(album)
            db.flush()
            if collaboration_label:
                db.add(AlbumLabel(album_id=album.id, label_id=collaboration_label.id))
                db.add_all([AlbumParticipant(album_id=album.id, artist_id=artist_id) for artist_id in collaboration_artists if artist_id != selected_artist.id])
        video_filename = None
        if has_video and isinstance(video, FormUploadFile):
            extension = Path(video.filename or "").suffix.lower()
            if extension not in {".mp4", ".webm"}:
                raise HTTPException(status_code=400, detail="Musikvideos müssen MP4 oder WebM sein.")
            video_path = AUDIO_DIR / f"{uuid.uuid4().hex}{extension}"
            saved_paths.append(video_path)
            video_size = 0
            with video_path.open("wb") as output:
                while chunk := await video.read(1024 * 1024):
                    video_size += len(chunk)
                    batch_size += len(chunk)
                    if video_size > MAX_AUDIO_BYTES or batch_size > MAX_BATCH_BYTES:
                        raise HTTPException(status_code=413, detail="Video und Gesamt-Upload dürfen höchstens 24 GiB groß sein.")
                    output.write(chunk)
            if video_size == 0:
                raise HTTPException(status_code=400, detail="Das Video ist leer.")
            video_filename = video_path.name
        for track_position, audio in enumerate(audios):
            cover_filename = None
            if cover is not None:
                cover_path = AUDIO_DIR / f"{uuid.uuid4().hex}.webp"
                saved_paths.append(cover_path)
                cover_path.write_bytes(cover)
                cover_filename = cover_path.name
            original_name = (audio.filename or "audio").replace("\\", "/").rsplit("/", 1)[-1]
            extension = Path(original_name).suffix.lower()
            destination = AUDIO_DIR / f"{uuid.uuid4().hex}{extension}"
            saved_paths.append(destination)
            file_size = 0
            with destination.open("wb") as output:
                while chunk := await audio.read(1024 * 1024):
                    file_size += len(chunk)
                    batch_size += len(chunk)
                    if file_size > MAX_AUDIO_BYTES:
                        raise HTTPException(status_code=413, detail="Eine Audiodatei darf höchstens 24 GiB groß sein.")
                    if batch_size > MAX_BATCH_BYTES:
                        raise HTTPException(status_code=413, detail="Ein Sammel-Upload darf höchstens 24 GiB groß sein.")
                    output.write(chunk)
            if file_size == 0:
                raise HTTPException(status_code=400, detail=f"Die Datei „{original_name}“ ist leer.")

            metadata = await run_in_threadpool(audio_metadata, destination)
            if cover is None:
                artwork = await run_in_threadpool(embedded_cover, destination)
                if artwork:
                    cover_path = AUDIO_DIR / f"{uuid.uuid4().hex}.webp"
                    saved_paths.append(cover_path)
                    cover_path.write_bytes(artwork)
                    cover_filename = cover_path.name
            title = title_override or metadata.get("title") or Path(original_name).stem
            if not title or len(title) > 200:
                raise HTTPException(status_code=400, detail=f"Ungültiger Titel in „{original_name}“.")

            artist = selected_artist
            if artist is None:
                artist_name = metadata.get("artist", "")
                if not artist_name or len(artist_name) > 150:
                    raise HTTPException(
                        status_code=400,
                        detail=f"„{original_name}“ enthält keinen Künstler-Tag. Wähle ein Künstlerprofil oder ergänze die Audio-Metadaten.",
                    )
                mbid = metadata.get("musicbrainz_id", "")
                if mbid and not re.fullmatch(
                    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                    mbid,
                ):
                    mbid = None
                artist = artist_from_metadata(db, artist_name, mbid)

            db.add(Track(
                title=title, filename=destination.name, artist_id=artist.id,
                album_id=album.id if album else None,
                label_id=artist.label_id,
                sort_order=track_position,
                status="approved" if user.role == "admin" else "pending",
                lyrics=lyrics, genre=genre, release_date=release_date,
                cover_filename=cover_filename, video_filename=video_filename,
                download_allowed=form.get("download_allowed") == "on",
                is_technical=form.get("is_technical") == "on",
                technical_vip_only=form.get("technical_vip_only") == "on",
            ))
        db.commit()
    except Exception:
        db.rollback()
        for path in saved_paths:
            path.unlink(missing_ok=True)
        raise
    finally:
        for audio in audios:
            await audio.close()
    target = f'/cp/label?label_id={collaboration_label.id}#label-releases' if collaboration_label else (f"/artists/{selected_artist.id}/manage#uploads" if user.role != "admin" and selected_artist else "/admin#admin-upload")
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return {"redirect": target}
    return RedirectResponse(target, status_code=303)


@app.get("/artists/{artist_id}/tracks/{track_id}/edit")
def edit_track_page(artist_id: int, track_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    track = db.get(Track, track_id)
    if track is None or track.artist_id != artist.id:
        raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    albums = db.scalars(select(Album).where(Album.artist_id == artist.id).order_by(Album.title)).all()
    return page(request, "track_edit.html", artist=artist, track=track, albums=albums)


@app.post("/artists/{artist_id}/tracks/{track_id}/edit")
async def edit_track(artist_id: int, track_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    user = require_artist_manager(request, db, artist)
    form = await checked_form(request)
    track = db.get(Track, track_id)
    if track is None or track.artist_id != artist.id:
        raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    title = str(form.get("title", "")).strip()
    genre = str(form.get("genre", "")).strip()
    lyrics = str(form.get("lyrics", "")).strip()
    release_date = str(form.get("release_date", "")).strip()
    if not title or len(title) > 200 or len(genre) > 100 or len(lyrics) > 30000:
        raise HTTPException(status_code=400, detail="Titel, Genre oder Liedtext ist ungültig.")
    if release_date:
        try:
            date.fromisoformat(release_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiges Veröffentlichungsdatum.")
    album_value = str(form.get("album_id", "")).strip()
    album = None
    if album_value:
        try:
            album = db.get(Album, int(album_value))
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiges Album.")
        if album is None or album.artist_id != artist.id:
            raise HTTPException(status_code=400, detail="Das Album gehört nicht zu diesem Künstler.")
    cover = await profile_image_payload(form, "cover")
    video = form.get("video")
    old_files = {name for name in (track.cover_filename, track.video_filename) if name}
    new_paths: list[Path] = []
    try:
        if cover is not None:
            path = AUDIO_DIR / f"{uuid.uuid4().hex}.webp"
            new_paths.append(path)
            path.write_bytes(cover)
            track.cover_filename = path.name
        elif form.get("remove_cover") == "on":
            track.cover_filename = None
        if isinstance(video, FormUploadFile) and video.filename:
            extension = Path(video.filename).suffix.lower()
            if extension not in {".mp4", ".webm"}:
                raise HTTPException(status_code=400, detail="Musikvideos müssen MP4 oder WebM sein.")
            path = AUDIO_DIR / f"{uuid.uuid4().hex}{extension}"
            new_paths.append(path)
            size = 0
            with path.open("wb") as output:
                while chunk := await video.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_AUDIO_BYTES:
                        raise HTTPException(status_code=413, detail="Video darf höchstens 24 GiB groß sein.")
                    output.write(chunk)
            if size == 0:
                raise HTTPException(status_code=400, detail="Das Video ist leer.")
            track.video_filename = path.name
            track.video_external_id = None
        elif form.get("remove_video") == "on":
            track.video_filename = None
            track.video_external_id = None
        track.title, track.genre, track.lyrics, track.release_date = title, genre, lyrics, release_date
        track.version = str(form.get("version", "")).strip()[:120]
        track.language = str(form.get("language", "Deutsch")).strip()[:40] or "Deutsch"
        try:
            track.track_number = max(0, min(999, int(str(form.get("track_number", "0") or "0"))))
        except ValueError:
            track.track_number = 0
        try:
            track.disc_number = max(1, min(99, int(str(form.get("disc_number", "1") or "1"))))
        except ValueError:
            track.disc_number = 1
        track.isrc = str(form.get("isrc", "")).strip()[:32]
        try:
            track.preview_start_sec = max(0, min(3600, int(str(form.get("preview_start_sec", "0") or "0"))))
        except ValueError:
            track.preview_start_sec = 0
        track.composers = str(form.get("composers", "")).strip()[:300]
        track.lyricists = str(form.get("lyricists", "")).strip()[:300]
        track.featuring_artists = str(form.get("featuring_artists", "")).strip()[:300]
        track.explicit_content = form.get("explicit_content") == "on"
        track.is_instrumental = form.get("is_instrumental") == "on"
        track.ai_used = form.get("ai_used") == "on"
        track.album_id = album.id if album else None
        track.download_allowed = form.get("download_allowed") == "on"
        track.is_technical = form.get("is_technical") == "on"
        track.technical_vip_only = form.get("technical_vip_only") == "on"
        track.status = "approved" if user.role == "admin" else "pending"
        track.rejection_reason = ""
        db.commit()
    except Exception:
        db.rollback()
        for path in new_paths:
            path.unlink(missing_ok=True)
        raise
    for filename in old_files - {track.cover_filename, track.video_filename}:
        (AUDIO_DIR / filename).unlink(missing_ok=True)
    target = f"/artists/{artist.id}/albums/{album.id}/edit" if album else f"/artists/{artist.id}/manage#uploads"
    return RedirectResponse(target, status_code=303)


def _should_count_stream_play(request: Request) -> bool:
    range_hdr = (request.headers.get("range") or "").strip().lower()
    if not range_hdr:
        return True
    if not range_hdr.startswith("bytes=0-"):
        return False
    end_part = range_hdr[8:].split(",", 1)[0].strip()
    if end_part.isdigit() and int(end_part) <= 1:
        return False
    return True


@app.get("/stream/{track_id}")
def stream_track(track_id: int, request: Request, db: DbSession):
    track = visible_track(track_id, request, db)
    enforce_release(track, request, db)
    path = track_audio_path(track)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audiodatei fehlt auf dem Server.")
    if track.status == "approved" and _should_count_stream_play(request):
        track.play_count += 1
        db.commit()
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=None, headers={"Cache-Control": "private, max-age=300"})


@app.get("/stream/public/{track_id}")
def stream_public_track(track_id: int, request: Request, db: DbSession):
    """Public stream used by the SAL Videos release playlist player."""
    track = db.get(Track, track_id)
    if track is None or track.status != "approved" or not track.show_in_video or track.is_technical:
        raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    enforce_release(track, request, db)
    path = track_audio_path(track)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audiodatei fehlt auf dem Server.")
    track.play_count += 1
    db.commit()
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=None,
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def visible_track(track_id: int, request: Request, db: Session) -> Track:
    track = db.get(Track, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    if track.status != "approved":
        user = require_user(request, db)
        if user.role != "admin" and not manages_artist(db, user.id, track.artist) and not manages_label(db, user.id, track.artist.label_id):
            raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    return track


def release_day(*values):
    dates = []
    for value in values:
        if value:
            try:
                dates.append(date.fromisoformat(str(value)))
            except ValueError:
                continue
    return max(dates, default=None)


def release_pending(day):
    return bool(day and day > datetime.now(ZoneInfo("Europe/Berlin")).date())


def track_release_day(track):
    return release_day(track.release_date, track.album.release_date if track.album else None)


def membership_access(user, level):
    return level == "public" or bool(user and (user.role == "admin" or user.is_vip or (level == "premium" and user.is_premium)))


def technical_access(track, user):
    level = track.access_level
    if track.is_technical:
        level = "vip" if track.technical_vip_only or level == "vip" else "premium"
    return membership_access(user, level)


def can_play_track(track, user):
    if user and user.role == "admin": return True
    if track.status != "approved" or not technical_access(track, user): return False
    day = track_release_day(track)
    if not release_pending(day): return True
    return bool(track.early_days and membership_access(user, track.early_group) and datetime.now(ZoneInfo("Europe/Berlin")).date() >= day - timedelta(days=track.early_days))


def enforce_release(track, request=None, db=None):
    uid = request.session.get("user_id") if request is not None else None
    viewer = db.get(User, uid) if db is not None and isinstance(uid, int) else None
    if not can_play_track(track, viewer):
        raise HTTPException(403, "Titel noch nicht verfügbar oder Mitgliedschaft erforderlich.", headers={"Cache-Control": "no-store"})


def release_iso(day):
    return datetime.combine(day, time.min, tzinfo=ZoneInfo("Europe/Berlin")).isoformat() if day else ""


templates.env.globals.update(release_day=release_day, release_pending=release_pending,
                             track_release_day=track_release_day, release_iso=release_iso)


def track_audio_path(track: Track) -> Path:
    """Resolve a local Music upload or an Agency file mounted read-only."""
    if track.source_filename:
        if (AGENCY_RELEASE_AUDIO_DIR is None
                or not re.fullmatch(r"[0-9a-f]{32}\.(mp3|wav|ogg|opus|m4a|webm|flac)", track.source_filename)):
            return Path("/nonexistent")
        return AGENCY_RELEASE_AUDIO_DIR / track.source_filename
    return AUDIO_DIR / track.filename


def public_slug(title: str) -> str:
    import unicodedata
    title = title.lower().translate(str.maketrans({'ä':'ae','ö':'oe','ü':'ue','ß':'ss'}))
    title = unicodedata.normalize('NFKD', title).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', '-', title).strip('-')[:120].rstrip('-') or 'release'


def public_release_url(item, artist=None):
    is_album = isinstance(item, Album)
    legacy = f"/albums/{item.id}" if is_album else f"/tracks/{item.id}"
    if artist is None or artist.id != item.artist_id or not artist.handle or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{2,39}', artist.handle):
        return legacy
    kind = item.release_type if is_album else 'track'
    if kind not in ('album', 'ep', 'single', 'track'):
        kind = 'album'
    return f"/@{artist.handle}/{kind}/{public_slug(item.title)}-{item.id}"


templates.env.globals.update(public_release_url=public_release_url)


@app.get('/@{handle}/{kind}/{slug}')
def public_release_detail(handle: str, kind: str, slug: str, request: Request, db: DbSession):
    match = re.fullmatch(r'[a-z0-9-]+-([0-9]{1,10})', slug)
    if not match or kind not in ('album', 'ep', 'single', 'track'):
        raise HTTPException(404)
    item_id = int(match.group(1))
    if item_id > 2147483647:
        raise HTTPException(404)
    if kind == 'track':
        return track_detail(item_id, request, db)
    return album_detail(item_id, request, db)


def canonical_release_redirect(request, item, artist):
    target = public_release_url(item, artist)
    if request.url.path != target:
        if request.url.query:
            target += '?' + request.url.query
        return RedirectResponse(target, status_code=307)
    return None


@app.get("/tracks/{track_id}")
def track_detail(track_id: int, request: Request, db: DbSession):
    track = visible_track(track_id, request, db)
    redirect = canonical_release_redirect(request, track, track.artist)
    if redirect is not None:
        return redirect
    user = current_user(request)
    playlists = []
    favorite = False
    if user:
        playlists = db.scalars(select(Playlist).where(Playlist.user_id == user.id).order_by(Playlist.name)).all()
        favorite = db.get(Favorite, (user.id, track.id)) is not None
    comments = db.scalars(select(TrackComment).options(joinedload(TrackComment.user)).where(TrackComment.track_id == track.id).order_by(TrackComment.created_at.desc(), TrackComment.id.desc())).all() if track.status == 'approved' else []
    comment_artist_ids = set(db.scalars(select(ArtistAccount.user_id)).all()) | set(db.scalars(select(Artist.linked_user_id).where(Artist.linked_user_id.is_not(None))).all())
    return page(request, "track.html", track=track, playlists=playlists, favorite=favorite, comments=comments, comment_artist_ids=comment_artist_ids)

@app.get('/tracks/{track_id}/comments.json')
def track_comments_json(track_id: int, request: Request, db: DbSession):
    track = db.get(Track, track_id)
    if not track or track.status != 'approved':
        raise HTTPException(404, 'Titel nicht gefunden.')
    comments = db.scalars(select(TrackComment).options(joinedload(TrackComment.user)).where(TrackComment.track_id == track.id).order_by(TrackComment.created_at.desc(), TrackComment.id.desc())).all()
    return JSONResponse({'title': track.title, 'comments': [{'user': comment.author_name or "SAL Music Mitglied", 'body': comment.body, 'avatar_url': comment.author_avatar} for comment in comments]}, headers={'Cache-Control': 'private, no-store'})


async def comment_identity(request, db, user, form):
    artist = active_artist_for_request(request, artists_for_user(db, user.id))
    author_name = artist.name if artist else ''
    author_avatar = '/SALMusic/media/' + artist.profile_image_filename if artist and artist.profile_image_filename and re.fullmatch(r'[0-9a-f]{32}\.webp', artist.profile_image_filename) else ''
    channel_id = str(form.get('video_channel_id', ''))
    link = db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == user.id))
    if not author_name and link and channel_id.isdecimal() and int(channel_id) > 0:
        try:
            channel = await run_in_threadpool(video_admin_request, 'GET', f'/internal/music/comment-channel/{link.agency_user_id}/{int(channel_id)}')
            author_name = str(channel.get('title', ''))[:150]
            avatar = str(channel.get('avatar_url', ''))
            if re.fullmatch(r'/SALVideos/channels/[0-9]+/avatar', avatar):
                author_avatar = avatar
        except (RuntimeError, httpx.HTTPError, ValueError):
            pass
    return author_name or "SAL Music Mitglied", author_avatar


@app.post('/tracks/{track_id}/comments')
async def create_track_comment(track_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    form = await checked_form(request)
    track = db.get(Track, track_id)
    if not track or track.status != 'approved':
        raise HTTPException(404)
    body = str(form.get('body', '')).strip()
    if not 1 <= len(body) <= 3000:
        raise HTTPException(422, 'Bitte einen Kommentar mit höchstens 3000 Zeichen eingeben.')
    author_name, author_avatar = await comment_identity(request, db, user, form)
    db.add(TrackComment(track_id=track.id, user_id=user.id, body=body, author_name=author_name, author_avatar=author_avatar))
    db.commit()
    if request.headers.get('accept') == 'application/json':
        return JSONResponse({'ok': True})
    return RedirectResponse(f'/tracks/{track.id}#comments', status_code=303)


@app.get("/tracks/{track_id}/metadata")
def track_metadata(track_id: int, request: Request, db: DbSession):
    track = visible_track(track_id, request, db)
    if track.status != "approved":
        require_user(request, db)
    enforce_release(track, request, db)
    cover_track = track
    if not track.cover_filename and not track.source_cover_url and track.album_id:
        cover_track = db.scalar(
            select(Track).where(Track.album_id == track.album_id, Track.status == "approved",
                                (Track.cover_filename.is_not(None) | Track.source_cover_url.is_not(None))).order_by(Track.sort_order, Track.id).limit(1)
        )
    eff_lyrics = track.lyrics or ""
    eff_lyrics_synced = track.lyrics_synced or ""
    eff_lyrics_source = track.lyrics_source or ""
    if not eff_lyrics.strip() and not eff_lyrics_synced.strip():
        # Reuse lyrics from a sibling track by the same artist with matching normalized title
        # (e.g. Single "Wilkommen wie du bist" <-> Album track "01. Wilkommen wie du bist")
        norm_title = re.sub(r"^\s*\d{1,2}\s*[.\-–]\s*", "", track.title or "").strip().lower()
        if norm_title:
            siblings = db.scalars(
                select(Track).where(
                    Track.artist_id == track.artist_id,
                    Track.id != track.id,
                    (Track.lyrics_synced != "") | (Track.lyrics != ""),
                )
            ).all()
            for sib in siblings:
                sib_norm = re.sub(r"^\s*\d{1,2}\s*[.\-–]\s*", "", sib.title or "").strip().lower()
                if sib_norm == norm_title and ((sib.lyrics_synced or "").strip() or (sib.lyrics or "").strip()):
                    eff_lyrics = sib.lyrics or ""
                    eff_lyrics_synced = sib.lyrics_synced or ""
                    eff_lyrics_source = sib.lyrics_source or ""
                    break
    return JSONResponse({
        "id": track.id,
        "title": track.title,
        "artist": track.artist.name,
        "artist_url": f"/@{track.artist.handle}" if track.artist.handle else f"/artists/{track.artist.id}",
        "track_url": public_release_url(track, track.artist),
        "release_title": track.album.title if track.album else track.title,
        "release_url": public_release_url(track.album, db.get(Artist, track.album.artist_id)) if track.album else public_release_url(track, track.artist),
        "release_type": track.album.release_type if track.album else "single",
        "lyrics": eff_lyrics,
        "lyrics_synced": eff_lyrics_synced,
        "lyrics_source": eff_lyrics_source,
        "cover": f"/tracks/{cover_track.id}/cover" if cover_track and (cover_track.cover_filename or cover_track.source_cover_url) else None,
        "video": f"/tracks/{track.id}/video" if track.video_filename or track.video_external_id else None,
    }, headers={"Cache-Control": "no-store"})


@app.get("/tracks/{track_id}/cover")
def track_cover(track_id: int, request: Request, db: DbSession):
    track = visible_track(track_id, request, db)
    if track.source_cover_url:
        return RedirectResponse(track.source_cover_url, status_code=307)
    if not track.cover_filename or not (AUDIO_DIR / track.cover_filename).is_file():
        raise HTTPException(status_code=404, detail="Cover nicht gefunden.")
    return FileResponse(AUDIO_DIR / track.cover_filename, media_type="image/webp", headers={"Cache-Control": "private, max-age=60", "Vary": "Cookie, Authorization"})


def _render_music_og_jpeg(cover_path: Path | None, title: str, subtitle: str, badge: str) -> bytes:
    from io import BytesIO
    from PIL import Image as _PilImg, ImageOps as _PilOps
    if cover_path and cover_path.is_file():
        try:
            with _PilImg.open(cover_path) as src:
                img = _PilOps.fit(src.convert("RGB"), (1200, 630), method=_PilImg.Resampling.LANCZOS)
                buf = BytesIO()
                img.save(buf, format="JPEG", quality=86, optimize=True)
                return buf.getvalue()
        except Exception:
            pass
    from app.modules.sal_seo_suite import render_og_card_image
    cfg = MUSIC_SEO_HANDLE["get_config"]() if "MUSIC_SEO_HANDLE" in globals() and MUSIC_SEO_HANDLE else {}
    png_bytes, _ = render_og_card_image(cfg, title=title, subtitle=subtitle, badge=badge, fmt="png")
    try:
        with _PilImg.open(BytesIO(png_bytes)) as src:
            buf = BytesIO()
            src.convert("RGB").save(buf, format="JPEG", quality=86, optimize=True)
            return buf.getvalue()
    except Exception:
        return png_bytes


@app.get("/tracks/{track_id}/og.jpg", include_in_schema=False)
def track_og_image(track_id: int, db: DbSession):
    track = db.get(Track, track_id)
    if not track or track.status != "approved":
        raise HTTPException(404)
    cover_path = (AUDIO_DIR / track.cover_filename) if track.cover_filename else None
    artist_name = track.artist.name if track.artist else "SAL Music"
    jpg = _render_music_og_jpeg(cover_path, track.title, artist_name, track.genre or "SAL Music")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/albums/{album_id}/og.jpg", include_in_schema=False)
def album_og_image(album_id: int, db: DbSession):
    album = db.get(Album, album_id)
    if not album:
        raise HTTPException(404)
    cover_path = (AUDIO_DIR / album.cover_filename) if getattr(album, "cover_filename", None) else None
    if not cover_path or not cover_path.is_file():
        first_tr = db.scalar(select(Track).where(Track.album_id == album.id, Track.cover_filename.is_not(None)).limit(1))
        if first_tr and first_tr.cover_filename:
            cover_path = AUDIO_DIR / first_tr.cover_filename
    artist_name = album.artist.name if album.artist else "SAL Music"
    jpg = _render_music_og_jpeg(cover_path, album.title, artist_name, "Album")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/tracks/{track_id}/video")
def track_video(track_id: int, request: Request, db: DbSession):
    track = visible_track(track_id, request, db)
    enforce_release(track, request, db)
    return track_video_response(track)


@app.get("/tracks/{track_id}/video/public")
def public_track_video(track_id: int, db: DbSession):
    track = db.get(Track, track_id)
    if track is None or track.status != "approved" or not track.show_in_video or track.is_technical:
        raise HTTPException(404, detail="Titel nicht gefunden.")
    enforce_release(track)
    return track_video_response(track)


def track_video_response(track: Track):
    if track.video_external_id:
        if not track.artist.video_channel_id:
            raise HTTPException(404, detail="Der Video-Kanal ist nicht mehr verknüpft.")
        try:
            result = video_admin_request('GET', f'/internal/music/artists/{track.artist_id}/videos')
        except (RuntimeError, httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, detail="SAL Videos ist nicht erreichbar.") from exc
        if result.get('channel_id') != track.artist.video_channel_id or not any(
            item.get('id') == track.video_external_id for item in result.get('videos', []) if isinstance(item, dict)
        ):
            raise HTTPException(404, detail="Das verknüpfte Video ist nicht mehr öffentlich verfügbar.")
        base = _public_video_base()
        parts = urlsplit(base)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            raise HTTPException(503, detail="Die öffentliche SAL-Video-Adresse ist nicht eingerichtet.")
        return RedirectResponse(f"{base}/media/{track.video_external_id}", status_code=307)
    if not track.video_filename or not (AUDIO_DIR / track.video_filename).is_file():
        raise HTTPException(status_code=404, detail="Video nicht gefunden.")
    media_type = "video/mp4" if track.video_filename.endswith(".mp4") else "video/webm"
    return FileResponse(AUDIO_DIR / track.video_filename, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})


@app.get("/tracks/{track_id}/download")
def download_track(track_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    track = db.get(Track, track_id)
    if track is None or track.status != "approved" or not track.download_allowed:
        raise HTTPException(status_code=404, detail="Download nicht verfügbar.")
    enforce_release(track, request, db)
    path = track_audio_path(track)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audiodatei fehlt auf dem Server.")
    if db.get(Download, (user.id, track.id)) is None:
        db.add(Download(user_id=user.id, track_id=track.id))
        db.commit()
    return FileResponse(path, media_type="application/octet-stream", filename=f"{track.title}{path.suffix}", headers={"Cache-Control": "private, no-store"})


@app.post("/admin/tracks/{track_id}/review")
async def review_track(track_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    track = db.get(Track, track_id)
    if track is None or track.status != "pending":
        raise HTTPException(status_code=404, detail="Keine offene Einreichung gefunden.")
    action = str(form.get("action", ""))
    if action not in {"approve", "reject"}:
        raise HTTPException(status_code=400, detail="Ungültige Entscheidung.")
    reason = str(form.get("reason", "")).strip()
    if action == "reject" and (not reason or len(reason) > 1000):
        raise HTTPException(status_code=400, detail="Bitte einen Ablehnungsgrund mit höchstens 1000 Zeichen angeben.")
    track.status = "approved" if action == "approve" else "rejected"
    track.rejection_reason = reason if action == "reject" else ""
    db.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return {'ok': True}
    return RedirectResponse("/admin#freigaben", status_code=303)


@app.get('/moderation')
def moderation_page(request: Request, db: DbSession):
    require_admin(request, db)
    pending = db.scalars(select(Track).options(joinedload(Track.artist), joinedload(Track.album))
                         .where(Track.status == 'pending').order_by(Track.created_at, Track.id)).all()
    return page(request, 'moderation.html', pending=pending)


@app.post("/admin/users")
async def admin_create_user(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,50}", username) or not 12 <= len(password) <= 200:
        raise HTTPException(400, "Benutzername: 3–50 Zeichen (Buchstaben, Zahlen, ._-); Passwort: 12–200 Zeichen.")
    if db.scalar(select(User.id).where(func.lower(User.username) == username.lower())):
        raise HTTPException(409, "Dieser Benutzername ist bereits vergeben.")
    db.add(User(username=username, password_hash=PASSWORD_HASHER.hash(password)))
    db.commit()
    return RedirectResponse("/admin#benutzer", status_code=303)


@app.post("/admin/users/{user_id}/settings")
async def admin_user_settings(user_id: int, request: Request, db: DbSession):
    admin = require_admin(request, db)
    form = await checked_form(request)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "Benutzerkonto nicht gefunden.")
    role = str(form.get("role", ""))
    legacy_membership = str(form.get("membership", ""))
    if legacy_membership and legacy_membership not in {"standard", "premium", "vip"}:
        raise HTTPException(400, "Ungültige Mitgliedschaft.")
    is_premium = form.get("is_premium") == "1" or legacy_membership == "premium"
    is_vip = form.get("is_vip") == "1" or legacy_membership == "vip"
    membership = "vip" if is_vip else "premium" if is_premium else "standard"
    password = str(form.get("password", ""))
    if role not in {"user", "admin"} or membership not in {"standard", "premium", "vip"}:
        raise HTTPException(400, "Ungültige Rolle oder Mitgliedschaft.")
    if password and not 12 <= len(password) <= 200:
        raise HTTPException(400, "Das Passwort muss 12–200 Zeichen lang sein.")
    if user.id == admin.id and role != "admin":
        raise HTTPException(409, "Das eigene Administratorkonto kann nicht herabgestuft werden.")
    user.role, user.membership = role, membership
    user.is_premium, user.is_vip = is_premium, is_vip
    agency_link = db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == user.id))
    if agency_link:
        store_shared_membership(db, agency_link.agency_user_id, is_premium, is_vip)
    if password:
        user.password_hash = PASSWORD_HASHER.hash(password)
    db.commit()
    return RedirectResponse("/admin#benutzer", status_code=303)


@app.post("/admin/users/{user_id}/artist")
async def admin_user_artist(user_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    if not db.get(User, user_id):
        raise HTTPException(404, "Benutzerkonto nicht gefunden.")
    value = str(form.get("artist_id", "")).strip()
    if value and not value.isdecimal():
        raise HTTPException(400, "Ungültige Künstler-Auswahl.")
    artist = db.scalar(select(Artist).where(Artist.id == int(value)).with_for_update()) if value else None
    if not artist:
        raise HTTPException(404, "Künstlerprofil nicht gefunden.")
    account = db.get(ArtistAccount, artist.id)
    owner_id = artist.linked_user_id or (account.user_id if account else None)
    action = str(form.get("action", "add"))
    if action == "add" and owner_id not in (None, user_id):
        raise HTTPException(409, "Dieses Künstlerprofil ist bereits einem anderen Konto zugeordnet.")
    if action == "remove" and owner_id != user_id:
        raise HTTPException(409, "Dieses Künstlerprofil ist dem Konto nicht zugeordnet.")
    if action not in {"add", "remove"}:
        raise HTTPException(400, "Ungültige Aktion.")
    assign_artist_account(db, artist, user_id if action == "add" else None)
    db.commit()
    return RedirectResponse("/admin#benutzer", status_code=303)


@app.post("/admin/users/{user_id}/label")
async def admin_user_label(user_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    if not db.get(User, user_id):
        raise HTTPException(404, "Benutzerkonto nicht gefunden.")
    value = str(form.get("label_id", ""))
    label = db.get(Label, int(value)) if value.isdecimal() else None
    if not label:
        raise HTTPException(400, "Ungültige Label-Auswahl.")
    action = str(form.get("action", ""))
    manager = db.get(LabelManager, (label.id, user_id))
    if action == "add":
        if label.linked_user_id != user_id and not manager:
            db.add(LabelManager(label_id=label.id, user_id=user_id))
    elif action == "remove":
        if label.linked_user_id == user_id:
            label.linked_user_id = None
        if manager:
            db.delete(manager)
    else:
        raise HTTPException(400, "Ungültige Aktion.")
    db.commit()
    return RedirectResponse("/admin#benutzer", status_code=303)


@app.post("/admin/users/{user_id}/delete")
async def admin_delete_user(user_id: int, request: Request, db: DbSession):
    admin = require_admin(request, db)
    await checked_form(request)
    if admin.id == user_id:
        raise HTTPException(409, "Das eigene Konto kann nicht gelöscht werden.")
    if not db.get(User, user_id):
        raise HTTPException(404, "Benutzerkonto nicht gefunden.")
    db.execute(update(Artist).where(Artist.linked_user_id == user_id).values(linked_user_id=None))
    db.execute(update(Label).where(Label.linked_user_id == user_id).values(linked_user_id=None))
    db.execute(delete(PlaylistShare).where(PlaylistShare.playlist_id.in_(select(Playlist.id).where(Playlist.user_id == user_id))))
    db.execute(delete(PlaylistTrack).where(PlaylistTrack.playlist_id.in_(select(Playlist.id).where(Playlist.user_id == user_id))))
    for model in (Playlist, TrackComment, AlbumComment, Favorite, TrackDislike, ArtistSubscription, Download, LabelManager, ArtistAccount):
        db.execute(delete(model).where(model.user_id == user_id))
    db.execute(delete(AgencyUserLink).where(AgencyUserLink.music_user_id == user_id))
    db.execute(delete(User).where(User.id == user_id))
    db.commit()
    return RedirectResponse("/admin#benutzer", status_code=303)


@app.post("/admin/users/{user_id}/membership")
async def update_membership(user_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    user = db.get(User, user_id)
    membership = str(form.get("membership", ""))
    if user is None:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden.")
    if membership not in {"standard", "premium", "vip"}:
        raise HTTPException(status_code=400, detail="Ungültiger Status.")
    user.membership = membership
    user.is_premium = membership == 'premium'
    user.is_vip = membership == 'vip'
    agency_link = db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == user.id))
    if agency_link:
        store_shared_membership(db, agency_link.agency_user_id, user.is_premium, user.is_vip)
    db.commit()
    return RedirectResponse("/admin#benutzer", status_code=303)


def _render_user_account_page(request: Request, db: DbSession):
    user = require_user(request, db)
    favorite_count = db.scalar(select(func.count()).select_from(Favorite).where(Favorite.user_id == user.id)) or 0
    playlist_count = db.scalar(select(func.count()).select_from(Playlist).where(Playlist.user_id == user.id)) or 0
    user_artists = artists_for_user(db, user.id)
    return page(
        request,
        "account.html",
        favorite_count=favorite_count,
        playlist_count=playlist_count,
        user_artists=user_artists,
        video_base=_public_video_base(),
    )


@app.get("/cp/user")
def user_control_panel(request: Request, db: DbSession):
    return _render_user_account_page(request, db)


@app.get("/cp/artist")
def artist_control_panel(request: Request, db: DbSession):
    user = require_user(request, db)
    user_artists = artists_for_user(db, user.id)
    artist = active_artist_for_request(request, user_artists) or (user_artists[0] if user_artists else None)
    if artist is None:
        raise HTTPException(status_code=403, detail="Dieses Konto hat kein verknüpftes Künstlerprofil.")
    return RedirectResponse(f"/artists/{artist.id}/manage", status_code=303)


@app.post("/cp/profile/select")
async def select_account_profile(request: Request, db: DbSession):
    user = require_user(request, db)
    await checked_form(request)
    request.session["profile_mode"] = "account"
    request.session.pop("artist_id", None)
    request.session.pop("label_id", None)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "profile_mode": "account", "username": user.username}, headers={"Cache-Control": "no-store"})
    return RedirectResponse("/cp/user", status_code=303)


@app.post("/cp/artist/select")
async def select_artist_profile(request: Request, db: DbSession):
    user = require_user(request, db)
    form = await checked_form(request)
    value = str(form.get("artist_id", ""))
    if not value.isdecimal():
        raise HTTPException(400, "Ungültige Künstler-Auswahl.")
    artist = db.get(Artist, int(value))
    if not artist or not manages_artist(db, user.id, artist):
        raise HTTPException(403, "Dieses Künstlerprofil ist deinem Konto nicht zugeordnet.")
    request.session.pop("profile_mode", None)
    request.session["artist_id"] = artist.id
    request.session.pop("label_id", None)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "artist_id": artist.id}, headers={"Cache-Control": "no-store"})
    return RedirectResponse("/cp/artist", status_code=303)


@app.get("/api/profile/artist-choices")
def artist_choices(request: Request, db: DbSession):
    user = require_user(request, db)
    artists = artists_for_user(db, user.id)
    active = active_artist_for_request(request, artists)
    return JSONResponse({
        "csrf_token": csrf_token(request),
        "selected": active.id if active else None,
        "selected_label": request.session.get("label_id"),
        "account_profile": {
            "username": user.username,
            "active": bool(active is None and not request.session.get("label_id")),
        },
        "labels": [{"id": label.id, "name": label.name, "video_channel_id": label.video_channel_id,
                    "profile_image_filename": label.profile_image_filename or ""}
                   for label in labels_for_user(db, user.id)],
        "artists": [
            {"id": artist.id, "name": artist.name, "video_channel_id": artist.video_channel_id,
             "profile_image_filename": artist.profile_image_filename or ""}
            for artist in artists
        ],
    }, headers={"Cache-Control": "no-store"})


@app.post("/cp/label/select")
async def select_label_profile(request: Request, db: DbSession):
    user = require_user(request, db)
    form = await checked_form(request)
    value = str(form.get("label_id", ""))
    if not value.isdecimal():
        raise HTTPException(400, "Ungültige Label-Auswahl.")
    label = next((item for item in labels_for_user(db, user.id) if item.id == int(value)), None)
    if not label:
        raise HTTPException(403, "Dieses Label ist deinem Konto nicht zugeordnet.")
    request.session.pop("profile_mode", None)
    request.session["label_id"] = label.id
    return JSONResponse({"ok": True, "label_id": label.id}, headers={"Cache-Control": "no-store"})


@app.get("/cp/label")
def label_control_panel(request: Request, db: DbSession, label_id: int = 0):
    user = require_user(request, db)
    labels = labels_for_user(db, user.id)
    selected = label_id or request.session.get("label_id", 0)
    label = next((item for item in labels if item.id == selected), None)
    if label_id and not label:
        raise HTTPException(403, detail="Dieses Label ist deinem Konto nicht zugeordnet.")
    if not label and labels:
        label = labels[0]
    if label is None:
        raise HTTPException(status_code=403, detail="Dieses Konto hat kein verknüpftes Labelprofil.")
    request.session["label_id"] = label.id
    label.artists = db.scalars(select(Artist).where(Artist.label_id == label.id).order_by(Artist.name)).all()
    tracks = db.scalars(
        select(Track).join(Artist)
        .where(Artist.label_id == label.id)
        .options(joinedload(Track.artist), joinedload(Track.album))
        .order_by(Track.sort_order, Track.created_at.desc())
    ).all()
    albums = db.scalars(select(Album).join(Artist, Album.artist_id == Artist.id).where(Artist.label_id == label.id).order_by(Album.title, Album.id)).all()
    collaboration_artists = db.scalars(select(Artist).order_by(Artist.name, Artist.id)).all()
    album_participants = {album.id: set(db.scalars(select(AlbumParticipant.artist_id).where(AlbumParticipant.album_id == album.id)).all()) for album in albums}
    track_participants = {track.id: set(db.scalars(select(TrackParticipant.artist_id).where(TrackParticipant.track_id == track.id)).all()) for track in tracks}
    return page(request, "label_cp.html", label=label, tracks=tracks, albums=albums, collaboration_artists=collaboration_artists, album_participants=album_participants, track_participants=track_participants)


@app.post('/cp/label/{label_id}/albums/{album_id}/participants')
async def update_label_album_participants(label_id: int, album_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    form = await checked_form(request)
    if user.role != 'admin' and not manages_label(db, user.id, label_id):
        raise HTTPException(403, 'Dieses Label ist deinem Konto nicht zugeordnet.')
    album = db.get(Album, album_id)
    artist = db.get(Artist, album.artist_id) if album else None
    if not album or not artist or artist.label_id != label_id:
        raise HTTPException(404, 'Album dieses Labels nicht gefunden.')
    album_tracks = db.scalars(select(Track).where(Track.album_id == album.id)).all()
    def selected(name):
        values = form.getlist(name)
        if any(not str(value).isdecimal() or int(value) < 1 for value in values):
            raise HTTPException(422, 'Ungültige Künstlerauswahl.')
        ids = {int(value) for value in values}
        if ids and set(db.scalars(select(Artist.id).where(Artist.id.in_(ids))).all()) != ids:
            raise HTTPException(422, 'Künstlerprofil nicht gefunden.')
        return ids
    album_ids = selected('album_artist_ids')
    edited = form.getlist('edited_track_ids')
    if any(not str(value).isdecimal() for value in edited):
        raise HTTPException(422, 'Ungültige Titelauswahl.')
    edited_ids = {int(value) for value in edited}
    if not edited_ids.issubset({track.id for track in album_tracks}):
        raise HTTPException(422, 'Titel gehört nicht zum Album.')
    per_track = {track.id: selected(f'track_artist_ids_{track.id}') for track in album_tracks if track.id in edited_ids}
    album_ids.update(id for ids in per_track.values() for id in ids)
    album_ids.discard(album.artist_id)
    db.execute(delete(AlbumParticipant).where(AlbumParticipant.album_id == album.id))
    db.add_all([AlbumParticipant(album_id=album.id, artist_id=id) for id in album_ids])
    for track in album_tracks:
        if track.id not in per_track:
            continue
        db.execute(delete(TrackParticipant).where(TrackParticipant.track_id == track.id))
        db.add_all([TrackParticipant(track_id=track.id, artist_id=id) for id in per_track[track.id] if id != track.artist_id])
    if not db.get(AlbumLabel, (album.id, label_id)):
        db.add(AlbumLabel(album_id=album.id, label_id=label_id))
    db.commit()
    return RedirectResponse(f'/cp/label?label_id={label_id}#label-releases', status_code=303)


def remove_unused_label_images(db: Session, filenames: set[str]) -> None:
    for filename in filenames:
        if not re.fullmatch(r"[0-9a-f]{32}\.webp", filename):
            logger.warning("Ungültiger Label-Bildname wird nicht gelöscht: %r", filename)
            continue
        used_by_label = db.scalar(select(Label.id).where(or_(
            Label.profile_image_filename == filename, Label.banner_image_filename == filename
        )).limit(1))
        used_by_artist = db.scalar(select(Artist.id).where(or_(
            Artist.profile_image_filename == filename, Artist.banner_image_filename == filename
        )).limit(1))
        if not used_by_label and not used_by_artist:
            try:
                (ARTIST_IMAGE_DIR / filename).unlink(missing_ok=True)
            except OSError:
                logger.exception("Nicht mehr verwendetes Label-Bild konnte nicht entfernt werden: %s", filename)


@app.post("/cp/label/{label_id}/profile")
async def update_label_profile(label_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, "Label nicht gefunden.")
    if not manages_label(db, user.id, label.id):
        raise HTTPException(403, "Dieses Label ist deinem Konto nicht zugeordnet.")
    form = await checked_form(request)
    try:
        description = str(form.get("description", "")).strip()
        if len(description) > 5000:
            raise HTTPException(400, "Der Text über das Label darf höchstens 5000 Zeichen lang sein.")
        profile_image = await profile_image_payload(form, "profile_image")
        banner_image = await profile_image_payload(form, "banner_image")
    finally:
        await form.close()
    old_images = {name for name in (label.profile_image_filename, label.banner_image_filename) if name}
    new_paths: list[Path] = []
    try:
        for field, payload in (("profile_image_filename", profile_image), ("banner_image_filename", banner_image)):
            if payload is not None:
                path = ARTIST_IMAGE_DIR / f"{uuid.uuid4().hex}.webp"
                new_paths.append(path)
                path.write_bytes(payload)
                setattr(label, field, path.name)
            elif form.get("remove_" + field.removesuffix("_filename")) == "on":
                setattr(label, field, None)
        label.description = description
        db.commit()
    except Exception:
        db.rollback()
        for path in new_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Nicht gespeichertes Label-Bild konnte nicht entfernt werden: %s", path.name)
        raise
    current_images = {label.profile_image_filename, label.banner_image_filename}
    remove_unused_label_images(db, old_images - current_images)
    return RedirectResponse(f"/cp/label?label_id={label.id}#label-profile", status_code=303)


@app.get("/cp/admin")
def admin_control_panel(request: Request, db: DbSession):
    require_admin(request, db)
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/labels")
async def save_label(request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    name = str(form.get("name", "")).strip()
    description = str(form.get("description", "")).strip()
    if not name or len(name) > 150 or len(description) > 5000:
        raise HTTPException(status_code=400, detail="Label-Name oder Beschreibung ist ungültig.")
    website = safe_http_url(str(form.get("website_url", "")), "Label-Website")
    try:
        user_id = int(str(form.get("user_id", "")))
    except ValueError:
        raise HTTPException(status_code=400, detail="Bitte ein Label-Konto zuordnen.")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Benutzerkonto nicht gefunden.")
    existing = db.scalar(select(Label).where(Label.linked_user_id == user_id))
    label = Label(linked_user_id=None if existing else user_id)
    db.add(label)
    label.name = name
    label.description = description
    label.website_url = website
    if existing:
        db.flush()
        db.add(LabelManager(label_id=label.id, user_id=user_id))
    db.commit()
    return RedirectResponse("/admin#labels", status_code=303)

@app.post("/admin/labels/{label_id}/edit")
async def edit_label(label_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, "Label nicht gefunden.")
    name = str(form.get("name", "")).strip()
    description = str(form.get("description", "")).strip()
    if not name or len(name) > 150 or len(description) > 5000:
        raise HTTPException(400, "Label-Name oder Beschreibung ist ungültig.")
    label.name = name
    label.description = description
    label.website_url = safe_http_url(str(form.get("website_url", "")), "Label-Website")
    db.commit()
    return RedirectResponse("/admin#labels", status_code=303)

@app.post("/admin/labels/{label_id}/managers")
async def change_label_manager(label_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, "Label nicht gefunden.")
    try:
        user_id = int(str(form.get("user_id", "")))
    except ValueError:
        raise HTTPException(400, "Bitte ein Benutzerkonto auswählen.")
    if not db.get(User, user_id):
        raise HTTPException(404, "Benutzerkonto nicht gefunden.")
    action = str(form.get("action", ""))
    if action == "add":
        if label.linked_user_id != user_id and not db.get(LabelManager, (label_id, user_id)):
            db.add(LabelManager(label_id=label_id, user_id=user_id))
    elif action == "remove":
        if label.linked_user_id == user_id:
            label.linked_user_id = None
        member = db.get(LabelManager, (label_id, user_id))
        if member:
            db.delete(member)
    else:
        raise HTTPException(400, "Ungültige Aktion.")
    db.commit()
    return RedirectResponse("/admin#labels", status_code=303)

@app.post("/admin/labels/{label_id}/delete")
async def delete_label(label_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    await checked_form(request)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, "Label nicht gefunden.")
    images = {name for name in (label.profile_image_filename, label.banner_image_filename) if name}
    db.execute(update(Artist).where(Artist.label_id == label_id).values(label_id=None))
    db.execute(update(Track).where(Track.label_id == label_id).values(label_id=None))
    db.execute(delete(LabelManager).where(LabelManager.label_id == label_id))
    db.execute(delete(Label).where(Label.id == label_id))
    db.commit()
    remove_unused_label_images(db, images)
    return RedirectResponse("/admin#labels", status_code=303)


@app.post("/admin/labels/{label_id}/video-channel")
async def assign_label_video_channel(label_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    label = db.get(Label, label_id)
    if not label:
        raise HTTPException(404, "Label nicht gefunden.")
    try:
        channel_id = int(str(form.get("channel_id", "") or "0"))
    except ValueError:
        raise HTTPException(400, "Ungültige Video-Channel-Auswahl.")
    if channel_id < 0:
        raise HTTPException(400, "Ungültige Video-Channel-Auswahl.")
    if channel_id:
        try:
            channels = video_admin_request("GET", "/internal/music/admin/channels").get("channels", [])
        except (RuntimeError, httpx.HTTPError) as exc:
            raise HTTPException(502, "SAL Videos ist nicht erreichbar: " + str(exc)) from exc
        if not any(channel.get("id") == channel_id for channel in channels):
            raise HTTPException(404, "Video-Channel nicht gefunden.")
    label.video_channel_id = channel_id or None
    db.commit()
    return RedirectResponse("/admin#labels", status_code=303)


@app.post("/admin/labels/{label_id}/artists")
async def assign_artist_label(label_id: int, request: Request, db: DbSession):
    require_admin(request, db)
    form = await checked_form(request)
    label = db.get(Label, label_id)
    if label is None:
        raise HTTPException(status_code=404, detail="Label nicht gefunden.")
    try:
        artist_id = int(str(form.get("artist_id", "")))
    except ValueError:
        raise HTTPException(status_code=400, detail="Bitte einen Künstler auswählen.")
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    action = str(form.get("action", "assign"))
    if action not in {"assign", "remove"}:
        raise HTTPException(status_code=400, detail="Ungültige Aktion.")
    if action == "remove" and artist.label_id != label.id:
        raise HTTPException(409, "Dieser Künstler ist dem Label nicht zugeordnet.")
    artist.label_id = label.id if action == "assign" else None
    db.commit()
    return RedirectResponse("/admin#labels", status_code=303)


@app.post("/artists/{artist_id}/albums")
async def create_album(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    form = await checked_form(request)
    title = str(form.get("title", "")).strip()
    if not title or len(title) > 200:
        raise HTTPException(status_code=400, detail="Albumtitel muss 1–200 Zeichen lang sein.")
    db.add(Album(title=title, artist_id=artist.id))
    db.commit()
    return RedirectResponse(f"/artists/{artist.id}/manage#uploads", status_code=303)


@app.post("/artists/{artist_id}/tracks/order")
async def reorder_artist_tracks(artist_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    form = await checked_form(request)
    try:
        track_ids = json.loads(str(form.get("track_ids", "")))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="Ungültige Titelliste.") from exc
    if not isinstance(track_ids, list) or len(track_ids) > 500 or any(not isinstance(item, int) for item in track_ids):
        raise HTTPException(status_code=400, detail="Ungültige Titelliste.")
    tracks = db.scalars(select(Track).where(Track.artist_id == artist.id, Track.id.in_(track_ids))).all()
    if {track.id for track in tracks} != set(track_ids) or len(track_ids) != len(set(track_ids)):
        raise HTTPException(status_code=400, detail="Die Titelliste enthält fremde oder doppelte Titel.")
    album_value = str(form.get("album_id", "")).strip()
    if album_value:
        try:
            album_id = int(album_value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Ungültiges Album.") from exc
        album = db.get(Album, album_id)
        if album is None or album.artist_id != artist.id:
            raise HTTPException(status_code=404, detail="Album nicht gefunden.")
        expected = set(db.scalars(select(Track.id).where(Track.artist_id == artist.id, Track.album_id == album.id)).all())
        if set(track_ids) != expected:
            raise HTTPException(status_code=400, detail="Die Titelliste muss alle Titel dieses Albums enthalten.")
    by_id = {track.id: track for track in tracks}
    for position, track_id in enumerate(track_ids):
        by_id[track_id].sort_order = position
    db.commit()
    return {"ok": True}


@app.post("/artists/{artist_id}/tracks/{track_id}/album")
async def assign_album(artist_id: int, track_id: int, request: Request, db: DbSession):
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise HTTPException(status_code=404, detail="Künstlerprofil nicht gefunden.")
    require_artist_manager(request, db, artist)
    form = await checked_form(request)
    track = db.get(Track, track_id)
    if track is None or track.artist_id != artist.id:
        raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    value = str(form.get("album_id", "")).strip()
    album = None
    if value:
        try:
            album = db.get(Album, int(value))
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiges Album.")
        if album is None or album.artist_id != artist.id:
            raise HTTPException(status_code=400, detail="Das Album gehört nicht zu diesem Künstler.")
    track.album_id = album.id if album else None
    db.commit()
    return RedirectResponse(f"/artists/{artist.id}/manage#uploads", status_code=303)


@app.get("/albums/{album_id}")
def album_detail(album_id: int, request: Request, db: DbSession):
    technical = request.query_params.get("version") == "technical"
    album = db.get(Album, album_id)
    tracks = db.scalars(
        select(Track).where(Track.album_id == album_id, Track.status == "approved", Track.is_technical.is_(technical))
        .options(joinedload(Track.artist)).order_by(Track.sort_order, Track.created_at)
    ).all()
    if album is None or not tracks:
        raise HTTPException(status_code=404, detail="Album nicht gefunden.")
    album_artist = db.get(Artist, album.artist_id)
    redirect = canonical_release_redirect(request, album, album_artist)
    if redirect is not None:
        return redirect
    comments = db.scalars(select(AlbumComment).options(joinedload(AlbumComment.user)).where(AlbumComment.album_id == album.id).order_by(AlbumComment.created_at.desc(), AlbumComment.id.desc())).all()
    comment_artist_ids = set(db.scalars(select(ArtistAccount.user_id)).all()) | set(db.scalars(select(Artist.linked_user_id).where(Artist.linked_user_id.is_not(None))).all())
    viewer = current_user(request)
    recordjet_preflight = None
    if viewer and viewer.role == "admin":
        from app.modules.recordjet_export import preflight_recordjet_release
        recordjet_preflight = preflight_recordjet_release(album, album_artist, list(tracks), AUDIO_DIR, track_audio_path)
    return page(request, "album.html", album=album, album_artist=album_artist, tracks=tracks, technical_release=technical, comments=comments, comment_artist_ids=comment_artist_ids, recordjet_preflight=recordjet_preflight, release_at=release_day(album.release_date) or release_day(*(t.release_date for t in tracks)))

@app.post('/albums/{album_id}/comments')
async def create_album_comment(album_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    form = await checked_form(request)
    album = db.get(Album, album_id)
    if not album or not db.scalar(select(Track.id).where(Track.album_id == album_id, Track.status == 'approved').limit(1)):
        raise HTTPException(404)
    body = str(form.get('body', '')).strip()
    if not 1 <= len(body) <= 3000:
        raise HTTPException(422, 'Bitte einen Kommentar mit höchstens 3000 Zeichen eingeben.')
    author_name, author_avatar = await comment_identity(request, db, user, form)
    db.add(AlbumComment(album_id=album.id, user_id=user.id, body=body, author_name=author_name, author_avatar=author_avatar))
    db.commit()
    return RedirectResponse(f'/albums/{album.id}#comments', status_code=303)


@app.get("/discover")
def discover(request: Request, db: DbSession):
    artists = db.scalars(select(Artist).order_by(Artist.name)).all()
    tracks = db.scalars(
        select(Track).where(Track.status == "approved", Track.is_technical.is_(False))
        .options(joinedload(Track.artist)).order_by(Track.created_at.desc()).limit(30)
    ).all()
    return page(request, "discover.html", artists=artists, tracks=tracks)


@app.get("/account")
def account(request: Request, db: DbSession):
    return _render_user_account_page(request, db)


@app.get("/library")
def library(request: Request, db: DbSession):
    user = require_user(request, db)
    tracks = db.scalars(
        select(Track).join(Favorite, Favorite.track_id == Track.id)
        .where(Favorite.user_id == user.id, Track.status == "approved")
        .options(joinedload(Track.artist), joinedload(Track.album)).order_by(Track.created_at.desc())
    ).all()
    playlists = db.scalars(select(Playlist).where(Playlist.user_id == user.id).order_by(Playlist.created_at.desc())).all()
    cards = {p.id: {"count": 0, "covers": []} for p in playlists}
    if cards:
        rows = db.execute(select(PlaylistTrack.playlist_id, Track.id, Track.cover_filename, Track.source_cover_url).join(Track, Track.id == PlaylistTrack.track_id).where(PlaylistTrack.playlist_id.in_(cards), Track.status == "approved").order_by(PlaylistTrack.id)).all()
        for pid, track_id, cover_filename, source_cover_url in rows:
            card = cards[pid]
            card["count"] += 1
            cover = cover_filename or source_cover_url
            if cover and len(card["covers"]) < 4 and cover not in [c[0] for c in card["covers"]]:
                card["covers"].append((cover, track_id))
    albums = {}
    for track in tracks:
        if track.album_id and track.album_id not in albums:
            albums[track.album_id] = (track.album, track)
    artists = db.scalars(select(Artist).join(ArtistSubscription, ArtistSubscription.artist_id == Artist.id).where(ArtistSubscription.user_id == user.id).order_by(Artist.name)).all()
    return page(request, "library.html", tracks=tracks, playlists=playlists, playlist_cards=cards, albums=albums.values(), artists=artists, library_filter=request.query_params.get("view", "all"), library_sort=request.query_params.get("sort", "recent"))


@app.get("/tracks/{track_id}/reaction")
def get_track_reaction(track_id: int, request: Request, db: DbSession):
    track = db.get(Track, track_id)
    if track is None or track.status != "approved":
        raise HTTPException(404, "Titel nicht gefunden.")
    user = current_user(request)
    reaction = "like" if user and db.get(Favorite, (user.id, track_id)) else "dislike" if user and db.get(TrackDislike, (user.id, track_id)) else None
    return JSONResponse({"reaction": reaction, "logged_in": bool(user)}, headers={"Cache-Control": "private, no-store"})


@app.post("/tracks/{track_id}/reaction")
async def set_track_reaction(track_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    form = await checked_form(request)
    track = db.get(Track, track_id)
    if track is None or track.status != "approved":
        raise HTTPException(404, "Titel nicht gefunden.")
    choice = str(form.get("reaction", ""))
    if choice not in ("like", "dislike"):
        raise HTTPException(422, "Ungültige Bewertung.")
    favorite = db.get(Favorite, (user.id, track_id))
    dislike = db.get(TrackDislike, (user.id, track_id))
    selected = (choice == "like" and favorite is not None) or (choice == "dislike" and dislike is not None)
    if favorite:
        db.delete(favorite)
    if dislike:
        db.delete(dislike)
    if not selected:
        db.add(Favorite(user_id=user.id, track_id=track_id) if choice == "like" else TrackDislike(user_id=user.id, track_id=track_id))
    db.commit()
    count = db.scalar(select(func.count()).select_from(Favorite).where(Favorite.track_id == track_id)) or 0
    return JSONResponse({"reaction": None if selected else choice, "likes": count}, headers={"Cache-Control": "private, no-store"})


@app.post("/tracks/{track_id}/favorite")
async def toggle_favorite(track_id: int, request: Request, db: DbSession):
    user = require_user(request, db)
    await checked_form(request)
    track = db.get(Track, track_id)
    if track is None or track.status != "approved":
        raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
    favorite = db.get(Favorite, (user.id, track_id))
    if favorite:
        db.delete(favorite)
    else:
        dislike = db.get(TrackDislike, (user.id, track_id))
        if dislike:
            db.delete(dislike)
        db.add(Favorite(user_id=user.id, track_id=track_id))
    db.commit()
    return RedirectResponse(f"/tracks/{track_id}", status_code=303)


from app.modules.downloads import install_downloads_module
from app.modules.memberships import install_memberships_module
from app.modules.playlists import install_playlists_module
from app.module_manager import (
    install_music_module_guard,
    install_music_module_routes,
    scan_and_load_music_plugins,
)

install_downloads_module(app, get_db, require_user, page)
install_memberships_module(app, get_db, current_user, page)
owned_playlist, render_playlist = install_playlists_module(app, get_db, require_user, csrf_token, checked_form, page)
install_music_module_guard(app, SessionLocal)
install_music_module_routes(app, get_db, SessionLocal, require_admin, csrf_token, checked_form, page)
scan_and_load_music_plugins(app, SessionLocal, require_admin, page)


@app.get("/impressum")
def impressum(request: Request, db: DbSession):
    heading, content = legal_document(db, "impressum")
    return page(request, "info_page.html", heading=heading, content=content)


@app.get("/health")
def health() -> Response:
    return Response(content="ok", media_type="text/plain")


@app.get("/manifest.webmanifest")
def pwa_manifest(db: DbSession) -> JSONResponse:
    settings = db.get(SiteSettings, 1)
    name = (settings.site_name if settings and settings.site_name else "SAL Music")
    return JSONResponse(
        {
            "name": name,
            "short_name": name,
            "start_url": "/downloads",
            "scope": "/",
            "display": "standalone",
            "background_color": "#101114",
            "theme_color": "#101114",
            "description": "SAL Music – Streaming & Offline-Mediathek",
        },
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/sw.js")
def service_worker() -> Response:
    sw_code = """const SW_VERSION = "sal-music-shell-v3";
const STATIC_CACHE = SW_VERSION + "-static";
const PAGE_CACHE = SW_VERSION + "-pages";
const PRECACHE_URLS = [
  "/static/style.css?v=release-layout3",
  "/static/offline-music.js?v=3",
  "/static/player.js?v=now4",
  "/static/navigation.js?v=7",
  "/static/sidebar.js?v=2",
  "/static/track-actions.js?v=menu3"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE).then((cache) =>
      Promise.allSettled(PRECACHE_URLS.map((u) => cache.add(u)))
    ).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((k) => k.startsWith("sal-music-shell-") && !k.startsWith(SW_VERSION))
          .map((k) => caches.delete(k))
      )
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never intercept audio/video streaming or API writes
  if (url.pathname.startsWith("/stream/") || url.pathname.startsWith("/admin/")) return;

  // Static assets: cache-first, update in background
  if (url.pathname.startsWith("/static/")) {
    event.respondWith(
      caches.open(STATIC_CACHE).then(async (cache) => {
        const cached = await cache.match(req);
        const net = fetch(req).then((res) => {
          if (res && res.ok) cache.put(req, res.clone());
          return res;
        }).catch(() => cached);
        return cached || net;
      })
    );
    return;
  }

  // /downloads shell: stale-while-revalidate / network-with-cache-fallback so offline opens cleanly
  if (url.pathname === "/downloads") {
    event.respondWith(
      caches.open(PAGE_CACHE).then(async (cache) => {
        try {
          const res = await fetch(req);
          if (res && res.ok) cache.put("/downloads", res.clone());
          return res;
        } catch (_) {
          const cached = await cache.match("/downloads");
          if (cached) return cached;
          return new Response("<!doctype html><html lang='de'><meta charset='utf-8'><title>Offline</title><body style='background:#101114;color:#fff;font-family:system-ui;padding:24px'><h1>Offline-Modus</h1><p>Bitte öffne die Seite einmal online, damit der Offline-Shell-Cache gespeichert wird.</p></body></html>", {
            status: 200,
            headers: { "Content-Type": "text/html; charset=utf-8" }
          });
        }
      })
    );
  }
});
"""
    return Response(
        content=sw_code,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )

# Template access uses the same policy as the media endpoints.
templates.env.globals.update(technical_access=technical_access, can_play_track=can_play_track)

def profile_key_html(rows, token, action, fresh=''):
    import html as _html
    esc = lambda x: _html.escape(str(x), quote=True)
    body = '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>html{color-scheme:light dark}body{font:16px system-ui;margin:16px}form{margin:18px 0;padding:12px;border:1px solid #8886;border-radius:10px}input,button{font:inherit;padding:10px;border-radius:7px;border:1px solid #888}button{cursor:pointer;background:#087fa8;color:white;margin:6px}input[readonly]{width:90%;box-sizing:border-box}</style><h2>API-Schlüssel · Profilzugriff</h2><p>Nur lesender Zugriff auf berechtigte Suite-Profile. Schlüssel werden einmal angezeigt.</p>'
    if fresh:
        body += '<p>Jetzt kopieren:</p><input readonly value="' + esc(fresh) + '">'
    if not rows: body += '<p>Noch keine API-Schlüssel erstellt.</p>'
    for name in rows:
        body += '<form method="post" action="'+esc(action)+'"><input type="hidden" name="csrf_token" value="'+esc(token)+'"><input type="hidden" name="name" value="'+esc(name)+'">'+esc(name)+' <button name="operation" value="revoke">Widerrufen</button></form>'
    return body + '<form method="post" action="'+esc(action)+'"><input type="hidden" name="csrf_token" value="'+esc(token)+'"><label>Dienstname <input name="name" required maxlength="80" placeholder="SAL Chat"></label><button name="operation" value="create">API-Key erstellen / erneuern</button></form>'

@app.api_route('/admin/profile-api-keys', methods=['GET','POST'])
async def profile_api_keys_admin(request: Request, db: DbSession):
    require_admin(request, db)
    fresh = ''
    if request.method == 'POST':
        form = await checked_form(request)
        name = str(form.get('name','')).strip()
        if not name or len(name)>80: raise HTTPException(422)
        old = db.get(ProfileApiKey,name)
        if form.get('operation') == 'revoke':
            if old: db.delete(old)
        elif form.get('operation') == 'create':
            fresh = secrets.token_urlsafe(48)
            digest = hashlib.sha256(fresh.encode()).hexdigest()
            if old: old.digest = digest
            else: db.add(ProfileApiKey(name=name,digest=digest))
        else: raise HTTPException(422)
        db.commit()
    return Response(profile_key_html(db.scalars(select(ProfileApiKey.name).order_by(ProfileApiKey.name)).all(),csrf_token(request),'/admin/profile-api-keys',fresh),media_type='text/html',headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})

@app.get('/api/profile/v1/{agency_user_id}')
def chat_profile_api(agency_user_id: int, request: Request, db: DbSession):
    auth = request.headers.get('authorization','')
    token = auth[7:] if auth.startswith('Bearer ') else ''
    if not token or not db.scalar(select(ProfileApiKey.name).where(ProfileApiKey.digest == hashlib.sha256(token.encode()).hexdigest())): raise HTTPException(401)
    link = db.get(AgencyUserLink, agency_user_id)
    artists = artists_for_user(db, link.music_user_id) if link else []
    labels = labels_for_user(db, link.music_user_id) if link else []
    return JSONResponse({'labels':[{'id':a.id,'name':a.name,'about':a.description or '', 'links':[a.website_url] if a.website_url else [], 'profile_image_filename':a.profile_image_filename,'banner_image_filename':a.banner_image_filename} for a in labels], 'artists':[{'id':a.id,'name':a.name,'profile_image_filename':a.profile_image_filename,'banner_image_filename':a.banner_image_filename,'short_description':a.bio or '', 'about':a.about_text or '', 'links':[a.website_url] if a.website_url else [], 'social_links':[v for v in (a.instagram_url,a.youtube_url,a.tiktok_url,a.spotify_url,a.soundcloud_url) if v]} for a in artists]},headers={'Cache-Control':'no-store'})


@app.get('/api/chat-sso-token')
def api_chat_sso_token(request: Request, db: DbSession):
    import base64 as _b64, hmac as _hmac, json as _json, time as _time
    user = current_user(request)
    if not user:
        return JSONResponse({'authenticated': False}, headers={'Cache-Control': 'no-store'})
    key = (os.environ.get('SAL_MUSIC_API_KEY') or os.environ.get('SAL_AGENCY_API_KEY') or os.environ.get('SAL_SESSION_SECRET') or '').strip()
    if not key:
        return JSONResponse({'authenticated': False}, headers={'Cache-Control': 'no-store'})
    link = db.scalar(select(AgencyUserLink).where(AgencyUserLink.music_user_id == user.id))
    artist = active_artist_for_request(request, artists_for_user(db, user.id))
    label_id = request.session.get("label_id")
    label = next((item for item in labels_for_user(db, user.id) if item.id == label_id), None) if label_id else None
    profile = label or artist
    claims = {
        'platform': 'music',
        'profile_kind': 'label' if label else 'artist' if artist else 'account',
        'suite_subject': str(link.agency_user_id) if link else '',
        'username': str(user.username or f'music_{user.id}'),
        'display_name': str(user.username or 'SAL Music'),
        'external_id': int(profile.id) if profile else 0,
        'external_name': str(profile.name) if profile else '',
        'is_admin': str(user.role or '') == 'admin',
        'exp': int(_time.time()) + 90,
    }
    b64 = _b64.urlsafe_b64encode(_json.dumps(claims, separators=(',', ':')).encode('utf-8')).decode('ascii').rstrip('=')
    sig = _hmac.new(key.encode('utf-8'), b64.encode('utf-8'), hashlib.sha256).hexdigest()
    return JSONResponse({'authenticated': True, 'token': f'{b64}.{sig}'}, headers={'Cache-Control': 'no-store'})


from app.modules.storage_compression import install_music_storage_routes, resume_pending_music_jobs
from app.modules.music_seo import install_music_seo
from app.modules.recordjet_export import install_recordjet_routes
from app.modules.ai_lyrics import (
    install_ai_lyrics_routes,
    resume_pending_lyrics_jobs,
    strip_lrc_timestamps,
)

templates.env.globals.update(strip_lrc_timestamps=strip_lrc_timestamps)

_MUSIC_TMP_DIR = Path(os.environ.get("TMPDIR", "/data/tmp")).resolve() if os.environ.get("TMPDIR") else None
install_music_storage_routes(
    app,
    SessionLocal,
    require_admin,
    checked_form,
    AUDIO_DIR,
    ARTIST_IMAGE_DIR,
    AGENCY_RELEASE_AUDIO_DIR,
    tmp_dir=_MUSIC_TMP_DIR,
)
install_ai_lyrics_routes(
    app,
    SessionLocal,
    require_admin,
    checked_form,
    track_audio_path,
)
MUSIC_SEO_HANDLE = install_music_seo(
    app,
    SessionLocal,
    require_admin,
    strip_lrc_timestamps,
)
install_recordjet_routes(
    app,
    SessionLocal,
    require_admin,
    AUDIO_DIR,
    track_audio_path,
    strip_lrc_timestamps,
)


@app.on_event("startup")
def _start_music_storage_worker() -> None:
    try:
        resume_pending_music_jobs(SessionLocal, AUDIO_DIR, ARTIST_IMAGE_DIR)
    except Exception:
        pass
    try:
        resume_pending_lyrics_jobs(SessionLocal, track_audio_path)
    except Exception:
        pass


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