"""SAL Suite SSO Login & direkte SAL-Music-Album-Veröffentlichung für SAL AI Music Studio."""
from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import auth, daw, db

log = logging.getLogger("uvicorn.error")
router = APIRouter()

# In-Memory Einmal-States für SSO (kurzlebig, max. 10 Min)
_sso_states: dict[str, dict] = {}
_sso_lock = threading.Lock()


def init() -> None:
    with db.transaction() as con:
        db.ensure_column("users", "sal_agency_user_id", "INTEGER", con)
        db.ensure_column("users", "sal_sso_name", "TEXT", con)
        db.ensure_column("users", "active_profile_kind", "TEXT", con)
        db.ensure_column("users", "active_profile_id", "TEXT", con)
        db.ensure_column("users", "active_profile_name", "TEXT", con)
        con.execute("CREATE INDEX IF NOT EXISTS idx_users_sal_agency_uid ON users(sal_agency_user_id)")


def _cfg(setting_key: str, *env_keys: str, default: str = "") -> str:
    val = str(db.get_settings().get(setting_key) or "").strip()
    if val:
        return val
    for ek in env_keys:
        ev = os.environ.get(ek, "").strip()
        if ev:
            return ev
    return default


def sal_suite_url() -> str:
    return _cfg("sal_suite_url", "SAL_SUITE_URL", "SAL_BACKEND_URL", default="https://sal-sys.de").rstrip("/")


def sal_sso_url() -> str:
    return _cfg("sal_sso_url", "SAL_SSO_URL", default="https://sso.sal-sys.de").rstrip("/")


def sal_music_url() -> str:
    return _cfg("sal_music_url", "SAL_MUSIC_URL", default="https://music.sal-sys.de").rstrip("/")


def sal_video_url() -> str:
    return _cfg("sal_video_url", "SAL_VIDEO_URL", default="https://videos.sal-sys.de").rstrip("/")


def sal_social_url() -> str:
    return _cfg("sal_social_url", "SAL_SOCIAL_URL", default="https://sal-sys.de/SALSocial").rstrip("/")


def sso_secret() -> str:
    return _cfg("sal_sso_secret", "SAL_AI_SSO_SECRET", "SAL_MUSIC_SSO_SECRET", "SAL_AGENCY_API_KEY", default="")


def agency_api_key() -> str:
    return _cfg("sal_agency_api_key", "SAL_AGENCY_API_KEY", "SAL_MUSIC_API_KEY", "SAL_VIDEO_PLATFORM_API_KEY", "SAL_MUSIC_SSO_SECRET", default="")


def _cleanup_states() -> None:
    now = time.time()
    expired = [k for k, v in _sso_states.items() if v.get("exp", 0) < now]
    for k in expired:
        _sso_states.pop(k, None)


# ---------------------------------------------------------------- SAL Suite SSO Login & Verknüpfung

@router.get("/sso/start")
def sso_start(request: Request, link: int = 0):
    """Startet die SAL-Suite-SSO-Anmeldung oder verknüpft das aktuell angemeldete Konto mit SAL SSO."""
    secret = sso_secret()
    if not secret:
        return RedirectResponse("/login?sso_error=not_configured", status_code=303)
    suite = sal_suite_url()
    parts = urlsplit(suite)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HTTPException(503, "SAL_SUITE_URL ist nicht gültig konfiguriert.")

    state = secrets.token_urlsafe(32)
    link_account_id = None
    if link == 1:
        user = auth.current_user(request)
        if user:
            link_account_id = user["account_id"]

    with _sso_lock:
        _cleanup_states()
        _sso_states[state] = {
            "exp": time.time() + 600,
            "link_account_id": link_account_id,
        }

    # Rücksprung-URL für SAL Suite SSO (nutzt den neuen /agency/ai-login Endpunkt auf sal-sys.de / backend.sal-sys.de)
    callback_url = str(request.url_for("sso_callback"))
    target = f"{suite}/agency/ai-login?state={quote(state, safe='')}&return_to={quote(callback_url, safe='')}"
    return RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/sso/callback", name="sso_callback")
def sso_callback(request: Request, token: str = "", state: str = ""):
    """Empfängt das signierte SAL-Suite-SSO-JWT, verknüpft oder meldet den Benutzer an."""
    try:
        import jwt  # type: ignore
    except ImportError as exc:
        raise HTTPException(503, "PyJWT ist nicht installiert (pip install PyJWT).") from exc

    candidate_secrets = []
    for sec in (sso_secret(), agency_api_key()):
        if sec and sec not in candidate_secrets:
            candidate_secrets.append(sec)
    if not candidate_secrets or not token:
        return RedirectResponse("/login?sso_error=invalid", status_code=303)

    claims = None
    last_err: Exception | None = None
    for sec in candidate_secrets:
        for aud in ("sal-ai-sso", "sal-music-sso"):
            try:
                claims = jwt.decode(
                    token,
                    sec,
                    algorithms=["HS256"],
                    issuer="sal-agency",
                    audience=aud,
                    leeway=180,
                    options={"require": ["exp", "iat", "sub", "state"]},
                )
                break
            except jwt.InvalidTokenError as exc:
                last_err = exc
                continue
        if claims:
            break

    if not claims:
        err_name = type(last_err).__name__ if last_err else "Unknown"
        log.warning("[SAL SSO] Callback JWT-Prüfung fehlgeschlagen (%s): %s", err_name, last_err)
        err_code = "bad_secret" if isinstance(last_err, jwt.InvalidSignatureError) else "expired"
        return RedirectResponse(f"/login?sso_error={err_code}", status_code=303)

    st_val = str(claims.get("state") or state or "")
    with _sso_lock:
        _cleanup_states()
        st_entry = _sso_states.pop(st_val, None)
    if not st_entry:
        return RedirectResponse("/login?sso_error=state", status_code=303)

    try:
        agency_uid = int(claims["sub"])
        if agency_uid < 1:
            raise ValueError
    except (ValueError, TypeError):
        return RedirectResponse("/login?sso_error=sub", status_code=303)

    sso_name = str(claims.get("name") or f"sal_{agency_uid}").strip()[:80]
    is_admin = claims.get("music_admin") is True or str(claims.get("role") or "").lower() == "admin"

    # Fall 1: Bestehendes Konto explizit verknüpfen (?link=1)
    link_account_id = st_entry.get("link_account_id")
    if link_account_id:
        existing_owner = db.one("SELECT account_id FROM users WHERE sal_agency_user_id=?", (agency_uid,))
        if existing_owner and existing_owner["account_id"] != link_account_id:
            return RedirectResponse("/?sso_error=already_linked", status_code=303)
        db.execute(
            "UPDATE users SET sal_agency_user_id=?, sal_sso_name=? WHERE account_id=?",
            (agency_uid, sso_name, link_account_id),
        )
        return RedirectResponse("/?sso_linked=1", status_code=303, headers={"Cache-Control": "no-store"})

    # Fall 2: Bereits verknüpften Benutzer finden
    user = db.one("SELECT * FROM users WHERE sal_agency_user_id=?", (agency_uid,))

    # Fall 3: Neuen lokalen Benutzer automatisch für SSO anlegen
    if not user:
        base_uname = re.sub(r"[^a-z0-9_.-]+", "_", sso_name.lower()).strip("_.-")[:24] or f"sal_{agency_uid}"
        if len(base_uname) < 3:
            base_uname = f"sal_{agency_uid}"
        uname = base_uname
        suffix = 1
        while db.one("SELECT username FROM users WHERE username=?", (uname,)):
            uname = f"{base_uname[:20]}_{suffix}"
            suffix += 1
        rand_pw = secrets.token_urlsafe(32)
        auth.create_account(uname, rand_pw, "admin" if is_admin else "user")
        db.execute(
            "UPDATE users SET sal_agency_user_id=?, sal_sso_name=? WHERE username=?",
            (agency_uid, sso_name, uname),
        )
        db.execute(
            "INSERT INTO profiles(username, display_name) VALUES(?, ?) ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name",
            (uname, sso_name),
        )
        user = db.one("SELECT * FROM users WHERE username=?", (uname,))

    # Session setzen (gleiche Logik wie auth.login)
    sess_token = secrets.token_urlsafe(32)
    now_ts = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (now_ts,))
    db.execute(
        "INSERT INTO sessions(token_hash, username, expires_at) VALUES(?, ?, ?)",
        (auth.token_hash(sess_token), user["username"], now_ts + auth.SESSION_SECONDS),
    )
    response = RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        auth.COOKIE,
        sess_token,
        max_age=auth.SESSION_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
    )
    return response


@router.get("/api/site/sso-status")
def public_sso_status():
    """Öffentlicher Status für die Login-Seite (zeigt den SAL-SSO-Button, wenn konfiguriert)."""
    return {
        "sso_enabled": bool(sso_secret()),
        "suite_url": sal_suite_url(),
    }


@router.get("/api/sal-music/status")
def sal_music_status(request: Request):
    """Status der SAL-SSO-Verknüpfung & SAL-Suite-Anbindung für den aktuellen Benutzer."""
    account_id = request.state.user["account_id"]
    u = db.one(
        "SELECT username, sal_agency_user_id, sal_sso_name, active_profile_kind, active_profile_id, active_profile_name "
        "FROM users WHERE account_id=?",
        (account_id,),
    )
    return {
        "sso_enabled": bool(sso_secret()),
        "sal_music_configured": bool(sal_music_url() and agency_api_key()),
        "sal_music_url": sal_music_url(),
        "sal_suite_url": sal_suite_url(),
        "sal_sso_url": sal_sso_url(),
        "sal_video_url": sal_video_url(),
        "sal_social_url": sal_social_url(),
        "linked": bool(u and u.get("sal_agency_user_id")),
        "agency_user_id": u.get("sal_agency_user_id") if u else None,
        "sso_name": (u.get("sal_sso_name") or "") if u else "",
        "active_profile": {
            "kind": (u.get("active_profile_kind") or "account") if u else "account",
            "id": (u.get("active_profile_id") or "") if u else "",
            "name": (u.get("active_profile_name") or "") if u else "",
        },
    }


class ProfileSwitchIn(BaseModel):
    kind: str = Field("account", pattern="^(account|artist|channel|fanpage|label)$")
    profile_id: str = Field("", max_length=64)
    name: str = Field("", max_length=120)


@router.get("/api/sal-suite/profiles")
async def get_sal_suite_profiles(request: Request):
    """Liefert alle verknüpften Artist-, Label-, Video-Channel- & Fanseiten-Profile des angemeldeten Benutzers."""
    account_id = request.state.user["account_id"]
    u = db.one(
        "SELECT username, sal_agency_user_id, sal_sso_name, active_profile_kind, active_profile_id, active_profile_name "
        "FROM users WHERE account_id=?",
        (account_id,),
    )
    agency_uid = int((u or {}).get("sal_agency_user_id") or 0)
    active = {
        "kind": (u.get("active_profile_kind") or "account") if u else "account",
        "id": (u.get("active_profile_id") or "") if u else "",
        "name": (u.get("active_profile_name") or "") if u else "",
    }
    urls = {
        "music": sal_music_url(),
        "video": sal_video_url(),
        "sso": sal_sso_url(),
        "backend": sal_suite_url(),
        "social": sal_social_url(),
    }
    artists: list[dict] = []
    labels: list[dict] = []
    channels: list[dict] = []
    fanpages: list[dict] = []
    warnings: list[str] = []

    key = agency_api_key()
    if agency_uid > 0 and key:
        async with httpx.AsyncClient(timeout=12.0, verify=False) as client:
            # 1) SAL Music Artists & Alben (mit automatischem Fallback auf /social-profile)
            try:
                r = await client.get(
                    f"{sal_music_url()}/api/agency/v1/sso/user-albums/{agency_uid}",
                    headers={"Authorization": f"Bearer {key}"},
                )
                if r.status_code == 200:
                    data = r.json()
                    artists = data.get("artists") or []
                else:
                    fb = await client.get(
                        f"{sal_music_url()}/api/agency/v1/social-profile/{agency_uid}",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                    if fb.status_code == 200:
                        artists = fb.json().get("artists") or []
            except Exception as exc:
                warnings.append(f"SAL Music: {exc}")

            # Avatare der Artists von SAL Music (/api/agency/v1/public-artists/{id}) nachladen
            mbase = sal_music_url()
            for a in artists:
                aid = a.get("id")
                fname = a.get("profile_image_filename") or ""
                if not fname and aid:
                    try:
                        pr = await client.get(f"{mbase}/api/agency/v1/public-artists/{aid}", headers={"Authorization": f"Bearer {key}"})
                        if pr.status_code == 200:
                            pdata = pr.json()
                            fname = pdata.get("profile_image_filename") or ""
                            if pdata.get("profile_image_url"):
                                a["avatar_url"] = pdata["profile_image_url"] if str(pdata["profile_image_url"]).startswith("http") else f"{mbase}{pdata['profile_image_url']}"
                            elif pdata.get("avatar_url"):
                                a["avatar_url"] = pdata["avatar_url"] if str(pdata["avatar_url"]).startswith("http") else f"{mbase}{pdata['avatar_url']}"
                    except Exception:
                        pass
                if fname and not a.get("avatar_url"):
                    a["avatar_url"] = f"{mbase}/media/{fname}"
                if active.get("kind") == "artist" and str(active.get("id")) == str(aid) and a.get("avatar_url"):
                    active["avatar_url"] = a["avatar_url"]

            # 2) SAL Music Labels
            try:
                r = await client.get(
                    f"{sal_music_url()}/api/agency/v1/labels/by-user/{agency_uid}",
                    headers={"Authorization": f"Bearer {key}"},
                )
                if r.status_code == 200:
                    d = r.json()
                    labels = d.get("labels") if isinstance(d, dict) else (d if isinstance(d, list) else [])
            except Exception:
                pass

    return {
        "linked": agency_uid > 0,
        "agency_user_id": agency_uid or None,
        "username": (u or {}).get("username", ""),
        "sso_name": (u or {}).get("sal_sso_name") or "",
        "active_profile": active,
        "urls": urls,
        "artists": artists,
        "labels": labels,
        "channels": channels,
        "fanpages": fanpages,
        "warnings": warnings,
    }


@router.post("/api/sal-suite/profiles/select")
def select_sal_suite_profile(payload: ProfileSwitchIn, request: Request):
    """Wechselt das aktive Profil (Account, Artist, Channel, Label, Fanpage) in SAL AI Studio."""
    account_id = request.state.user["account_id"]
    kind = payload.kind if payload.kind in ("account", "artist", "channel", "fanpage", "label") else "account"
    pid = "" if kind == "account" else payload.profile_id.strip()[:64]
    pname = "" if kind == "account" else payload.name.strip()[:120]
    db.execute(
        "UPDATE users SET active_profile_kind=?, active_profile_id=?, active_profile_name=? WHERE account_id=?",
        (kind, pid, pname, account_id),
    )
    return {"ok": True, "active_profile": {"kind": kind, "id": pid, "name": pname}}


@router.post("/api/sal-music/unlink")
def sal_music_unlink(request: Request):
    account_id = request.state.user["account_id"]
    db.execute("UPDATE users SET sal_agency_user_id=NULL, sal_sso_name=NULL WHERE account_id=?", (account_id,))
    return {"ok": True}


class SalMusicConfigIn(BaseModel):
    sal_music_url: str = Field("", max_length=300)
    sal_suite_url: str = Field("", max_length=300)
    sal_sso_secret: str = Field("", max_length=300)
    sal_agency_api_key: str = Field("", max_length=300)


@router.get("/api/admin/sal-music-config")
def get_sal_music_config():
    return {
        "sal_music_url": sal_music_url(),
        "sal_suite_url": sal_suite_url(),
        "has_sso_secret": bool(sso_secret()),
        "has_agency_api_key": bool(agency_api_key()),
    }


@router.put("/api/admin/sal-music-config")
def put_sal_music_config(payload: SalMusicConfigIn):
    updates: dict[str, str] = {}
    if payload.sal_music_url is not None:
        updates["sal_music_url"] = payload.sal_music_url.strip().rstrip("/")
    if payload.sal_suite_url is not None:
        updates["sal_suite_url"] = payload.sal_suite_url.strip().rstrip("/")
    if payload.sal_sso_secret.strip():
        updates["sal_sso_secret"] = payload.sal_sso_secret.strip()
    if payload.sal_agency_api_key.strip():
        updates["sal_agency_api_key"] = payload.sal_agency_api_key.strip()
    if updates:
        db.save_settings(updates)
    return get_sal_music_config()


# ---------------------------------------------------------------- SAL Music Künstler-Alben & Upload

def _require_sal_music_ready(request: Request) -> tuple[str, str, int, bool]:
    base = sal_music_url()
    key = agency_api_key()
    if not base or not key:
        raise HTTPException(
            503,
            "SAL Music ist noch nicht verbunden. Bitte in den Admin-Einstellungen 'SAL Music URL' und 'API-Schlüssel' eintragen.",
        )
    u = db.one(
        "SELECT sal_agency_user_id, role FROM users WHERE account_id=?",
        (request.state.user["account_id"],),
    )
    agency_uid = int(u["sal_agency_user_id"] or 0) if u else 0
    if agency_uid < 1:
        raise HTTPException(
            409,
            "Dein Konto ist noch nicht mit SAL Suite SSO verknüpft. Bitte verknüpfe dein Konto zuerst im Profil unter 'SAL Music & SSO'.",
        )
    return base, key, agency_uid, bool(u and u.get("role") == "admin")


@router.get("/api/sal-music/albums")
async def list_sal_music_albums(request: Request):
    """Lädt alle Künstler & Alben des angemeldeten SSO-Benutzers direkt von SAL Music."""
    base, key, agency_uid, _ = _require_sal_music_ready(request)
    try:
        async with httpx.AsyncClient(timeout=20.0, verify=False) as client:
            res = await client.get(
                f"{base}/api/agency/v1/sso/user-albums/{agency_uid}",
                headers={"Authorization": f"Bearer {key}"},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"SAL Music ({base}) nicht erreichbar: {exc}") from exc
    if res.status_code >= 400:
        raise HTTPException(res.status_code, f"SAL Music Fehler: {res.text[:240]}")
    return res.json()


class CreateSalAlbumIn(BaseModel):
    artist_id: int = Field(..., ge=1)
    title: str = Field(..., min_length=1, max_length=160)
    release_type: str = Field("album", pattern="^(single|ep|album)$")
    genre: str = Field("", max_length=80)
    release_date: str = Field("", max_length=20)


@router.post("/api/sal-music/albums")
async def create_sal_music_album(payload: CreateSalAlbumIn, request: Request):
    """Legt ein neues Album bei SAL Music für einen Künstler des Benutzers an."""
    base, key, agency_uid, is_admin = _require_sal_music_ready(request)
    try:
        async with httpx.AsyncClient(timeout=20.0, verify=False) as client:
            res = await client.post(
                f"{base}/api/agency/v1/sso/artists/{payload.artist_id}/albums",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "agency_user_id": agency_uid,
                    "is_admin": is_admin,
                    "title": payload.title.strip(),
                    "release_type": payload.release_type,
                    "genre": payload.genre.strip(),
                    "release_date": payload.release_date.strip(),
                },
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"SAL Music nicht erreichbar: {exc}") from exc
    if res.status_code >= 400:
        raise HTTPException(res.status_code, f"Album konnte nicht erstellt werden: {res.text[:240]}")
    return res.json()


class PublishSongIn(BaseModel):
    artist_id: int = Field(..., ge=1)
    album_id: int | None = None
    title: str = Field("", max_length=160)
    genre: str = Field("", max_length=80)
    release_date: str = Field("", max_length=20)


@router.post("/api/sal-music/publish/{sid}")
async def publish_song_to_sal_music(sid: str, payload: PublishSongIn, request: Request):
    """Speichert einen fertigen Song (inkl. Cover & Lyrics) direkt in ein SAL-Music-Album."""
    base, key, agency_uid, is_admin = _require_sal_music_ready(request)
    owner = request.state.user["account_id"]
    song = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (sid, owner))
    if not song or song["status"] != "done" or not song.get("file"):
        raise HTTPException(404, "Fertiger Song nicht gefunden.")
    audio_path = db.songs_dir() / song["file"]
    if not audio_path.is_file():
        raise HTTPException(404, "Audiodatei des Songs wurde nicht gefunden.")

    cover_row = db.one("SELECT png FROM song_covers WHERE song_id=?", (sid,))
    clean_title = payload.title.strip() or (song.get("title") or song.get("caption", "")[:60] or f"Song {sid}")
    lyrics = str(song.get("lyrics") or "")
    if lyrics.strip().lower() == "[instrumental]":
        lyrics = ""

    files = {
        "audio": (audio_path.name, audio_path.read_bytes(), "audio/wav" if audio_path.suffix == ".wav" else "audio/mpeg"),
    }
    if cover_row and cover_row.get("png"):
        files["cover"] = (f"{sid}.png", bytes(cover_row["png"]), "image/png")

    form_data = {
        "agency_user_id": str(agency_uid),
        "is_admin": "true" if is_admin else "false",
        "title": clean_title[:160],
        "album_id": str(payload.album_id) if payload.album_id else "",
        "genre": payload.genre.strip()[:80],
        "lyrics": lyrics[:20000],
        "release_date": payload.release_date.strip()[:20],
    }

    try:
        async with httpx.AsyncClient(timeout=120.0, verify=False) as client:
            res = await client.post(
                f"{base}/api/agency/v1/sso/artists/{payload.artist_id}/tracks/upload",
                headers={"Authorization": f"Bearer {key}"},
                data=form_data,
                files=files,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Upload zu SAL Music fehlgeschlagen: {exc}") from exc
    if res.status_code >= 400:
        raise HTTPException(res.status_code, f"SAL Music Upload-Fehler: {res.text[:260]}")
    return res.json()


@router.post("/api/sal-music/publish-daw/{pid}")
async def publish_daw_mix_to_sal_music(pid: str, payload: PublishSongIn, request: Request):
    """Speichert einen fertigen Studio-DAW-Mix direkt in ein SAL-Music-Album."""
    base, key, agency_uid, is_admin = _require_sal_music_ready(request)
    owner = request.state.user["account_id"]
    row = daw._get_project_row(pid, owner)
    mix_path = daw._project_dir(pid) / "mixdown.wav"
    if not mix_path.is_file():
        raise HTTPException(409, "Bitte exportiere den Studio-Mix zuerst einmal, bevor du ihn zu SAL Music hochlädst.")

    clean_title = payload.title.strip() or f"{row['title']} (Studio Mix)"
    files = {"audio": (f"{pid}_mixdown.wav", mix_path.read_bytes(), "audio/wav")}
    form_data = {
        "agency_user_id": str(agency_uid),
        "is_admin": "true" if is_admin else "false",
        "title": clean_title[:160],
        "album_id": str(payload.album_id) if payload.album_id else "",
        "genre": payload.genre.strip()[:80],
        "lyrics": "",
        "release_date": payload.release_date.strip()[:20],
    }

    try:
        async with httpx.AsyncClient(timeout=120.0, verify=False) as client:
            res = await client.post(
                f"{base}/api/agency/v1/sso/artists/{payload.artist_id}/tracks/upload",
                headers={"Authorization": f"Bearer {key}"},
                data=form_data,
                files=files,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Upload zu SAL Music fehlgeschlagen: {exc}") from exc
    if res.status_code >= 400:
        raise HTTPException(res.status_code, f"SAL Music Upload-Fehler: {res.text[:260]}")
    return res.json()
