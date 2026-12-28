"""Mediathek – Hierarchische Ordner & Unterordner für Aufnahmen, Musik-Metadaten-Editor,
Ordner-Export an SAL Agency / SAL Music und Ansicht bereits veröffentlichter Songs über API."""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from . import daw, db, sal_sso

log = logging.getLogger("uvicorn.error")
router = APIRouter()

ALLOWED_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".webm"}
MAX_UPLOAD_BYTES = 120 * 1024 * 1024


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def mediathek_dir() -> Path:
    d = db.DATA / "mediathek"
    d.mkdir(parents=True, exist_ok=True)
    return d


def init() -> None:
    mediathek_dir()
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS mediathek_folders (
                id         TEXT PRIMARY KEY,
                owner      TEXT NOT NULL,
                parent_id  TEXT,
                name       TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_med_folders_owner
                ON mediathek_folders(owner, parent_id, name);

            CREATE TABLE IF NOT EXISTS mediathek_items (
                id           TEXT PRIMARY KEY,
                owner        TEXT NOT NULL,
                folder_id    TEXT,
                title        TEXT NOT NULL,
                artist       TEXT NOT NULL DEFAULT '',
                album        TEXT NOT NULL DEFAULT '',
                label        TEXT NOT NULL DEFAULT '',
                track_number INTEGER NOT NULL DEFAULT 1,
                genre        TEXT NOT NULL DEFAULT '',
                release_date TEXT NOT NULL DEFAULT '',
                lyrics       TEXT NOT NULL DEFAULT '',
                file_path    TEXT NOT NULL,
                ext          TEXT NOT NULL DEFAULT '.wav',
                duration     REAL NOT NULL DEFAULT 0,
                cover_path   TEXT NOT NULL DEFAULT '',
                source_type  TEXT NOT NULL DEFAULT 'upload',
                source_id    TEXT NOT NULL DEFAULT '',
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_med_items_owner
                ON mediathek_items(owner, folder_id, track_number, created_at);
            """
        )


def _item_out(r: dict) -> dict:
    has_cover = bool(r.get("cover_path") and Path(r["cover_path"]).is_file())
    return {
        "id": r["id"],
        "folder_id": r.get("folder_id") or "",
        "title": r["title"],
        "artist": r.get("artist", ""),
        "album": r.get("album", ""),
        "label": r.get("label", ""),
        "track_number": int(r.get("track_number") or 0),
        "genre": r.get("genre", ""),
        "release_date": r.get("release_date", ""),
        "lyrics": r.get("lyrics", ""),
        "ext": r.get("ext", ".wav"),
        "duration": float(r.get("duration") or 0),
        "has_cover": has_cover,
        "cover_url": f"/api/mediathek/items/{r['id']}/cover" if has_cover else None,
        "audio_url": f"/api/mediathek/items/{r['id']}/audio",
        "download_url": f"/api/mediathek/items/{r['id']}/download",
        "source_type": r.get("source_type", "upload"),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _probe_duration(audio_path: Path) -> float:
    try:
        stereo, sr = daw._decode_to_wav_array(audio_path, daw.TARGET_SR)
        return round(len(stereo) / max(sr, 1), 2)
    except Exception:
        return 0.0


# ---------------------------------------------------------------- Ordner & Unterordner

@router.get("/api/mediathek/folders")
def list_folders(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query(
        "SELECT id, parent_id, name, created_at FROM mediathek_folders WHERE owner=? ORDER BY name COLLATE NOCASE",
        (owner,),
    )
    counts = {
        r["folder_id"]: int(r["cnt"])
        for r in db.query(
            "SELECT folder_id, COUNT(*) AS cnt FROM mediathek_items WHERE owner=? AND folder_id IS NOT NULL GROUP BY folder_id",
            (owner,),
        )
    }
    return {
        "folders": [
            {
                "id": r["id"],
                "parent_id": r.get("parent_id") or "",
                "name": r["name"],
                "item_count": counts.get(r["id"], 0),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    }


class MedFolderIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    parent_id: str | None = None


@router.post("/api/mediathek/folders")
def create_folder(payload: MedFolderIn, request: Request):
    owner = request.state.user["account_id"]
    parent_id = (payload.parent_id or "").strip() or None
    if parent_id:
        if not db.one("SELECT id FROM mediathek_folders WHERE id=? AND owner=?", (parent_id, owner)):
            raise HTTPException(404, "Übergeordneter Ordner nicht gefunden.")
    fid = uuid.uuid4().hex[:12]
    db.execute(
        "INSERT INTO mediathek_folders(id, owner, parent_id, name, created_at) VALUES(?,?,?,?,?)",
        (fid, owner, parent_id, payload.name.strip()[:120], _now()),
    )
    return {"id": fid, "parent_id": parent_id or "", "name": payload.name.strip()[:120], "item_count": 0}


class MedFolderPatchIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


@router.patch("/api/mediathek/folders/{fid}")
def rename_folder(fid: str, payload: MedFolderPatchIn, request: Request):
    owner = request.state.user["account_id"]
    if not db.execute("UPDATE mediathek_folders SET name=? WHERE id=? AND owner=?", (payload.name.strip()[:120], fid, owner)):
        raise HTTPException(404, "Ordner nicht gefunden.")
    return {"id": fid, "name": payload.name.strip()[:120]}


@router.delete("/api/mediathek/folders/{fid}")
def delete_folder(fid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT id, parent_id FROM mediathek_folders WHERE id=? AND owner=?", (fid, owner))
    if not row:
        raise HTTPException(404, "Ordner nicht gefunden.")
    parent_id = row.get("parent_id")
    with db.transaction() as con:
        # Unterordner & Dateien eine Ebene höher hängen, damit nichts verloren geht
        con.execute("UPDATE mediathek_folders SET parent_id=? WHERE parent_id=? AND owner=?", (parent_id, fid, owner))
        con.execute("UPDATE mediathek_items SET folder_id=? WHERE folder_id=? AND owner=?", (parent_id, fid, owner))
        con.execute("DELETE FROM mediathek_folders WHERE id=? AND owner=?", (fid, owner))
    return {"deleted": True}


# ---------------------------------------------------------------- Aufnahmen & Metadaten

@router.get("/api/mediathek/items")
def list_items(request: Request, folder_id: str = ""):
    owner = request.state.user["account_id"]
    if folder_id:
        rows = db.query(
            "SELECT * FROM mediathek_items WHERE owner=? AND folder_id=? ORDER BY track_number ASC, created_at DESC",
            (owner, folder_id),
        )
    else:
        rows = db.query(
            "SELECT * FROM mediathek_items WHERE owner=? ORDER BY created_at DESC LIMIT 500",
            (owner,),
        )
    return {"items": [_item_out(r) for r in rows]}


@router.post("/api/mediathek/upload")
async def upload_items(
    request: Request,
    files: list[UploadFile] = File(...),
    folder_id: str = Form(""),
    artist: str = Form(""),
    album: str = Form(""),
    label: str = Form(""),
    genre: str = Form(""),
):
    owner = request.state.user["account_id"]
    fid = folder_id.strip() or None
    if fid and not db.one("SELECT id FROM mediathek_folders WHERE id=? AND owner=?", (fid, owner)):
        fid = None

    existing = db.one(
        "SELECT COALESCE(MAX(track_number), 0) AS mx FROM mediathek_items WHERE owner=? AND COALESCE(folder_id, '')=?",
        (owner, fid or ""),
    )
    next_num = int((existing or {}).get("mx") or 0) + 1
    created = []
    for f in files:
        raw = await f.read()
        if not raw or len(raw) > MAX_UPLOAD_BYTES:
            continue
        ext = Path(f.filename or "aufnahme.wav").suffix.lower()
        if ext not in ALLOWED_AUDIO_EXTS:
            continue
        iid = uuid.uuid4().hex[:12]
        dst = mediathek_dir() / f"{iid}{ext}"
        dst.write_bytes(raw)
        dur = _probe_duration(dst)
        title = Path(f.filename or "Aufnahme").stem[:160]
        ts = _now()
        db.execute(
            """
            INSERT INTO mediathek_items(
                id, owner, folder_id, title, artist, album, label, track_number, genre,
                release_date, lyrics, file_path, ext, duration, cover_path, source_type, source_id, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                iid, owner, fid, title, artist.strip()[:120], album.strip()[:120], label.strip()[:120],
                next_num, genre.strip()[:80], "", "", str(dst), ext, dur, "", "upload", "", ts, ts,
            ),
        )
        next_num += 1
        created.append(_item_out(db.one("SELECT * FROM mediathek_items WHERE id=?", (iid,))))

    if not created:
        raise HTTPException(415, "Keine gültigen Audiodateien (WAV, MP3, FLAC, M4A, OGG) erkannt.")
    return {"items": created}


class MedImportIn(BaseModel):
    source_key: str = Field(..., min_length=3, max_length=80)
    folder_id: str = ""
    title: str = Field("", max_length=160)
    artist: str = Field("", max_length=120)
    album: str = Field("", max_length=120)
    label: str = Field("", max_length=120)


@router.post("/api/mediathek/import")
def import_from_studio(payload: MedImportIn, request: Request):
    """Übernimmt einen Generator-Song oder eine DAW-Aufnahme in die Mediathek."""
    owner = request.state.user["account_id"]
    fid = payload.folder_id.strip() or None
    if fid and not db.one("SELECT id FROM mediathek_folders WHERE id=? AND owner=?", (fid, owner)):
        fid = None

    kind, _, src_id = payload.source_key.partition(":")
    src_path: Path | None = None
    orig_title = "Aufnahme"
    lyrics = ""
    genre = ""
    cover_bytes: bytes | None = None

    if kind == "song":
        s = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (src_id, owner))
        if not s or not s.get("file"):
            raise HTTPException(404, "Generator-Song nicht gefunden.")
        src_path = db.songs_dir() / s["file"]
        orig_title = (s.get("title") or s.get("caption", "")[:60] or f"Song {src_id}").strip()
        lyrics = str(s.get("lyrics") or "")
        if lyrics.strip().lower() == "[instrumental]":
            lyrics = ""
        cov = db.one("SELECT png FROM song_covers WHERE song_id=?", (src_id,))
        if cov and cov.get("png"):
            cover_bytes = bytes(cov["png"])
    elif kind == "rec":
        r = db.one("SELECT * FROM daw_recordings WHERE id=? AND owner=?", (src_id, owner))
        if not r:
            raise HTTPException(404, "Studio-Aufnahme nicht gefunden.")
        src_path = daw._recordings_dir() / r["filename"]
        orig_title = r["name"]
    else:
        raise HTTPException(400, "Unbekannte Quelle.")

    if not src_path or not src_path.is_file():
        raise HTTPException(404, "Audiodatei nicht gefunden.")

    iid = uuid.uuid4().hex[:12]
    ext = src_path.suffix.lower() or ".wav"
    dst = mediathek_dir() / f"{iid}{ext}"
    shutil.copy2(src_path, dst)

    cover_path = ""
    if cover_bytes:
        cp = mediathek_dir() / f"{iid}_cover.png"
        cp.write_bytes(cover_bytes)
        cover_path = str(cp)

    existing = db.one(
        "SELECT COALESCE(MAX(track_number), 0) AS mx FROM mediathek_items WHERE owner=? AND COALESCE(folder_id, '')=?",
        (owner, fid or ""),
    )
    next_num = int((existing or {}).get("mx") or 0) + 1
    dur = _probe_duration(dst)
    ts = _now()
    db.execute(
        """
        INSERT INTO mediathek_items(
            id, owner, folder_id, title, artist, album, label, track_number, genre,
            release_date, lyrics, file_path, ext, duration, cover_path, source_type, source_id, created_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            iid, owner, fid, (payload.title.strip() or orig_title)[:160],
            payload.artist.strip()[:120], payload.album.strip()[:120], payload.label.strip()[:120],
            next_num, genre, "", lyrics[:20000], str(dst), ext, dur, cover_path, kind, src_id, ts, ts,
        ),
    )
    return _item_out(db.one("SELECT * FROM mediathek_items WHERE id=?", (iid,)))


@router.put("/api/mediathek/items/{iid}")
async def update_item_metadata(
    iid: str,
    request: Request,
    title: str = Form(...),
    artist: str = Form(""),
    album: str = Form(""),
    label: str = Form(""),
    track_number: int = Form(1),
    genre: str = Form(""),
    release_date: str = Form(""),
    lyrics: str = Form(""),
    folder_id: str = Form(""),
    cover: UploadFile | None = File(None),
):
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM mediathek_items WHERE id=? AND owner=?", (iid, owner))
    if not row:
        raise HTTPException(404, "Mediathek-Eintrag nicht gefunden.")

    fid = folder_id.strip() or None
    if fid and not db.one("SELECT id FROM mediathek_folders WHERE id=? AND owner=?", (fid, owner)):
        fid = row.get("folder_id")

    cover_path = row.get("cover_path") or ""
    if cover and cover.filename:
        raw_img = await cover.read(12 * 1024 * 1024 + 1)
        if len(raw_img) > 12 * 1024 * 1024:
            raise HTTPException(413, "Cover-Bild darf maximal 12 MB groß sein.")
        c_ext = Path(cover.filename).suffix.lower()
        if c_ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            c_ext = ".png"
        cp = mediathek_dir() / f"{iid}_cover{c_ext}"
        cp.write_bytes(raw_img)
        cover_path = str(cp)

    db.execute(
        """
        UPDATE mediathek_items SET
            folder_id=?, title=?, artist=?, album=?, label=?, track_number=?,
            genre=?, release_date=?, lyrics=?, cover_path=?, updated_at=?
        WHERE id=? AND owner=?
        """,
        (
            fid, title.strip()[:160], artist.strip()[:120], album.strip()[:120], label.strip()[:120],
            max(0, int(track_number)), genre.strip()[:80], release_date.strip()[:20],
            lyrics[:20000], cover_path, _now(), iid, owner,
        ),
    )
    return _item_out(db.one("SELECT * FROM mediathek_items WHERE id=?", (iid,)))


@router.get("/api/mediathek/items/{iid}/audio")
def stream_item_audio(iid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT file_path, title, ext FROM mediathek_items WHERE id=? AND owner=?", (iid, owner))
    if not row or not Path(row["file_path"]).is_file():
        raise HTTPException(404)
    return FileResponse(row["file_path"])


@router.get("/api/mediathek/items/{iid}/cover")
def get_item_cover(iid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT cover_path FROM mediathek_items WHERE id=? AND owner=?", (iid, owner))
    if not row or not row.get("cover_path") or not Path(row["cover_path"]).is_file():
        raise HTTPException(404)
    return FileResponse(row["cover_path"])


@router.get("/api/mediathek/items/{iid}/download")
def download_item_with_metadata(iid: str, request: Request):
    """Exportiert die Audiodatei inkl. eingebetteter Musik-Metadaten (Titel, Artist, Album, Label, Track-Nr.)."""
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM mediathek_items WHERE id=? AND owner=?", (iid, owner))
    if not row or not Path(row["file_path"]).is_file():
        raise HTTPException(404)

    src = Path(row["file_path"])
    safe_name = "".join(c for c in row["title"] if c.isalnum() or c in " -_()").strip() or iid
    ffmpeg = daw._resolve_ffmpeg_path()
    if ffmpeg and src.suffix.lower() in (".mp3", ".wav", ".flac", ".m4a"):
        try:
            with tempfile.TemporaryDirectory(prefix="sal-med-tag-") as tmp:
                out_ext = ".mp3" if src.suffix.lower() == ".mp3" else src.suffix.lower()
                out_file = Path(tmp) / f"{safe_name}{out_ext}"
                cmd = [ffmpeg, "-y", "-i", str(src)]
                cover_p = Path(row["cover_path"]) if row.get("cover_path") else None
                if cover_p and cover_p.is_file() and out_ext == ".mp3":
                    cmd += ["-i", str(cover_p), "-map", "0:a", "-map", "1:v", "-c:a", "copy", "-c:v", "mjpeg", "-id3v2_version", "3"]
                else:
                    cmd += ["-c", "copy"]
                for k, v in (
                    ("title", row.get("title")),
                    ("artist", row.get("artist")),
                    ("album", row.get("album")),
                    ("publisher", row.get("label")),
                    ("track", str(row.get("track_number") or "")),
                    ("genre", row.get("genre")),
                    ("date", row.get("release_date")),
                ):
                    if v:
                        cmd += ["-metadata", f"{k}={v}"]
                cmd.append(str(out_file))
                res = subprocess.run(cmd, capture_output=True, timeout=60)
                if res.returncode == 0 and out_file.is_file():
                    return Response(
                        out_file.read_bytes(),
                        media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{safe_name}{out_ext}"'},
                    )
        except Exception:
            pass
    return FileResponse(src, filename=f"{safe_name}{src.suffix}")


@router.delete("/api/mediathek/items/{iid}")
def delete_item(iid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT file_path, cover_path FROM mediathek_items WHERE id=? AND owner=?", (iid, owner))
    if not row:
        raise HTTPException(404, "Eintrag nicht gefunden.")
    Path(row["file_path"]).unlink(missing_ok=True)
    if row.get("cover_path"):
        Path(row["cover_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM mediathek_items WHERE id=? AND owner=?", (iid, owner))
    return {"deleted": True}


# ---------------------------------------------------------------- Senden an SAL Agency / SAL Music & Veröffentlichte Songs

class SendFolderAgencyIn(BaseModel):
    artist_id: int = Field(..., ge=1)
    album_id: str = "__new__"
    new_album_title: str = Field("", max_length=160)
    release_type: str = Field("album", pattern="^(single|ep|album)$")
    genre: str = Field("", max_length=80)


@router.post("/api/mediathek/folders/{fid}/send-to-agency")
async def send_folder_to_agency(fid: str, payload: SendFolderAgencyIn, request: Request):
    """Sendet alle Tracks eines Mediathek-Ordners (sortiert nach Nummerierung inkl. Metadaten & Cover) an SAL Music / SAL Agency."""
    owner = request.state.user["account_id"]
    folder = db.one("SELECT * FROM mediathek_folders WHERE id=? AND owner=?", (fid, owner))
    if not folder:
        raise HTTPException(404, "Ordner nicht gefunden.")

    items = db.query(
        "SELECT * FROM mediathek_items WHERE owner=? AND folder_id=? ORDER BY track_number ASC, created_at ASC",
        (owner, fid),
    )
    if not items:
        raise HTTPException(422, "Dieser Ordner enthält noch keine Aufnahmen zum Senden.")

    base, key, agency_uid, is_admin = sal_sso._require_sal_music_ready(request)

    target_album_id: int | None = None
    if payload.album_id == "__new__":
        alb_title = payload.new_album_title.strip() or items[0].get("album") or folder["name"]
        try:
            async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                r = await client.post(
                    f"{base}/api/agency/v1/sso/artists/{payload.artist_id}/albums",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "agency_user_id": agency_uid,
                        "is_admin": is_admin,
                        "title": alb_title[:160],
                        "release_type": payload.release_type,
                        "genre": (payload.genre.strip() or items[0].get("genre") or "")[:80],
                        "release_date": items[0].get("release_date") or "",
                    },
                )
            if r.status_code >= 400:
                raise HTTPException(r.status_code, f"Album konnte nicht erstellt werden: {r.text[:220]}")
            target_album_id = int(r.json()["id"])
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"SAL Music / Agency nicht erreichbar: {exc}") from exc
    elif payload.album_id.strip().isdigit():
        target_album_id = int(payload.album_id.strip())

    uploaded = []
    errors = []
    async with httpx.AsyncClient(timeout=180.0, verify=False) as client:
        for it in items:
            p = Path(it["file_path"])
            if not p.is_file():
                errors.append(f"{it['title']}: Audiodatei fehlt")
                continue
            files = {
                "audio": (p.name, p.read_bytes(), "audio/wav" if p.suffix.lower() == ".wav" else "audio/mpeg"),
            }
            if it.get("cover_path") and Path(it["cover_path"]).is_file():
                cp = Path(it["cover_path"])
                files["cover"] = (cp.name, cp.read_bytes(), "image/png" if cp.suffix.lower() == ".png" else "image/jpeg")

            form_data = {
                "agency_user_id": str(agency_uid),
                "is_admin": "true" if is_admin else "false",
                "title": (it["title"] or "Track")[:160],
                "album_id": str(target_album_id) if target_album_id else "",
                "genre": (it.get("genre") or payload.genre or "")[:80],
                "lyrics": (it.get("lyrics") or "")[:20000],
                "release_date": (it.get("release_date") or "")[:20],
            }
            try:
                res = await client.post(
                    f"{base}/api/agency/v1/sso/artists/{payload.artist_id}/tracks/upload",
                    headers={"Authorization": f"Bearer {key}"},
                    data=form_data,
                    files=files,
                )
                if res.status_code >= 400:
                    errors.append(f"{it['title']}: HTTP {res.status_code} {res.text[:140]}")
                else:
                    uploaded.append({"title": it["title"], "track_number": it["track_number"], "result": res.json()})
            except httpx.HTTPError as exc:
                errors.append(f"{it['title']}: {exc}")

    return {
        "ok": len(uploaded) > 0,
        "album_id": target_album_id,
        "uploaded_count": len(uploaded),
        "uploaded": uploaded,
        "errors": errors,
    }


@router.get("/api/mediathek/published")
async def list_published_songs(request: Request):
    """Lädt bereits veröffentlichte Songs, Alben & Künstler direkt aus SAL Music / SAL Agency über die API."""
    base, key, agency_uid, _ = sal_sso._require_sal_music_ready(request)
    headers = {"Authorization": f"Bearer {key}"}
    try:
        async with httpx.AsyncClient(timeout=25.0, verify=False) as client:
            res = await client.get(f"{base}/api/agency/v1/sso/user-albums/{agency_uid}", headers=headers)
            if res.status_code < 400:
                data = res.json()
                data["sal_music_url"] = base
                return data
            # Fallback auf /api/agency/v1/social-profile/{agency_uid} (funktioniert auf allen SAL-Music-Versionen!)
            log.warning("[SAL AI Mediathek] user-albums HTTP %s – nutze social-profile Fallback.", res.status_code)
            fb = await client.get(f"{base}/api/agency/v1/social-profile/{agency_uid}", headers=headers)
            if fb.status_code < 400:
                raw = fb.json()
                out_artists = []
                for a in (raw.get("artists") or []):
                    tracks = a.get("tracks") or []
                    albums_seen: dict[str, dict] = {}
                    for t in tracks:
                        t.setdefault("page_url", f"/tracks/{t.get('id')}")
                        t.setdefault("status", "published")
                        aid = str(t.get("album_id") or "")
                        if aid and aid not in albums_seen:
                            albums_seen[aid] = {"id": t.get("album_id"), "title": t.get("album_title") or "Album", "track_count": 0}
                        if aid:
                            albums_seen[aid]["track_count"] += 1
                    out_artists.append({
                        "id": a.get("id"),
                        "name": a.get("name") or "",
                        "albums": list(albums_seen.values()),
                        "tracks": tracks,
                    })
                return {"account_linked": True, "artists": out_artists, "sal_music_url": base}
            raise HTTPException(res.status_code, f"SAL Music API-Fehler ({res.status_code}): {res.text[:240]}")
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"SAL Music ({base}) nicht erreichbar: {exc}") from exc
