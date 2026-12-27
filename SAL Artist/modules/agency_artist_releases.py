from zoneinfo import ZoneInfo
from datetime import datetime
import hashlib
import logging
import os
import re
import secrets
import subprocess
from datetime import date
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import Boolean, Column, Date, ForeignKey, Integer, String, func

from modules.agency_platform_content import platform_content


RELEASE_KINDS = {"album": "Album", "ep": "EP", "single": "Single"}
AUDIO_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}
AUDIO_ACCEPT = ",".join(AUDIO_MIME)
MAX_AUDIO_BYTES = 100 * 1024 * 1024
AUDIO_FILE_NAME = re.compile(r"[0-9a-f]{32}\.[a-z0-9]{3,4}")
UPLOAD_SCRIPT = Path(__file__).with_name("agency_artist_upload.js")
_logger = logging.getLogger(__name__)


def _escape(value):
    return escape(str(value), quote=True)


def _checked_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        url = urlsplit(value)
        if (
            url.scheme == "https" and url.hostname and
            url.username is None and url.password is None and
            (url.port is None or url.port > 0) and
            all(ord(char) >= 33 and not char.isspace() and char != "\\" for char in value)
        ):
            return value
    except ValueError:
        pass
    raise HTTPException(422, "Bitte eine gültige HTTPS-Adresse eingeben.")


def _track_header_matches(suffix, header):
    if suffix == ".mp3":
        return header.startswith(b"ID3") or (len(header) > 3 and header[0] == 255 and header[1] & 0xe0 == 0xe0)
    if suffix == ".wav":
        return header[:4] in {b"RIFF", b"RIFX", b"RF64"} and header[8:12] == b"WAVE"
    if suffix in {".ogg", ".opus"}:
        return header.startswith(b"OggS") and any(marker in header for marker in (b"OpusHead", b"\x01vorbis", b"fLaC"))
    if suffix == ".m4a":
        return header[4:8] == b"ftyp"
    if suffix == ".webm":
        return header.startswith(b"\x1aE\xdf\xa3") and b"\x42\x82\x84webm" in header
    return suffix == ".flac" and header.startswith(b"fLaC")


def _release_fields(release=None):
    kind = release.kind if release else "single"
    options = "".join(f'<option value="{key}" {"selected" if key == kind else ""}>{label}</option>'
                      for key, label in RELEASE_KINDS.items())
    return (
        f'<label>Titel<input name="title" maxlength="160" required value="{_escape(release.title if release else "")}"></label>'
        f'<label>Typ<select name="kind">{options}</select></label>'
        f'<label>Veröffentlichungsdatum<input name="release_date" type="date" value="{release.release_date if release and release.release_date else ""}"></label>'
        f'<label>Cover-URL<input name="cover_url" type="url" maxlength="2048" value="{_escape(release.cover_url if release else "")}"></label>'
        f'<label>Veröffentlichungslink<input name="link_url" type="url" maxlength="2048" value="{_escape(release.link_url if release else "")}"></label>'
        f'<label class="check"><input name="published" type="checkbox" value="true" '
        f'{"checked" if release and release.published else ""}> Auf veröffentlichter Künstlerwebsite anzeigen</label>'
        f'<label class="check"><input name="publish_music" type="checkbox" value="true" '
        f'{"checked" if release is None or release.publish_music else ""}> Auf SAL Music anzeigen</label>'
        f'<label class="check"><input name="publish_video" type="checkbox" value="true" '
        f'{"checked" if release is None or release.publish_video else ""}> Im SAL-Videos-Topic-Kanal anzeigen</label>'
    )


def _track_fields(track=None, *, position=1):
    remove = ('<label class="check"><input name="remove_audio" type="checkbox" value="true"> '
              'Aktuelle Audiodatei entfernen</label>' if track and track.audio_file else "")
    return (
        f'<label>Tracktitel<input name="title" maxlength="160" required value="{_escape(track.title if track else "")}"></label>'
        f'<label>Position<input name="position" type="number" min="1" max="9999" required value="{track.position if track else position}"></label>'
        f'<label>Direkte Audio-URL<input name="audio_url" type="url" maxlength="2048" value="{_escape(track.audio_url if track else "")}"></label>'
        f'<label>Audiodatei<input name="audio" type="file" accept="{AUDIO_ACCEPT}"></label>'
        + remove
    )


def _wav_upload_form(action):
    return (
        f'<form data-wav-upload method="post" action="{action}">'
        '<label class="wav-drop" data-wav-drop>WAV-Dateien hier ablegen oder auswählen'
        '<input type="file" accept=".wav,audio/wav" multiple></label>'
        '<p>Bis zu 100 MiB pro Datei. Die Dateinamen werden als Tracktitel übernommen.</p>'
        '<ul data-wav-queue aria-label="Upload-Warteschlange"></ul>'
        '<p data-wav-status role="status" aria-live="polite"></p>'
        '<button type="submit" disabled>WAV-Dateien hochladen</button>'
        '</form>'
    )


def _wav_stream_copy(source):
    target = source.with_suffix(".mp3")
    if target.is_file():
        return target
    temp = target.with_name(f".{target.stem}-{secrets.token_hex(8)}.mp3")
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
             "-f", "wav", "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1",
             "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k", str(temp)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=180,
        )
        if not source.is_file():
            raise HTTPException(404)
        try:
            os.replace(temp, target)
        except PermissionError:
            if not target.is_file():
                raise
        if not source.is_file():
            target.unlink(missing_ok=True)
            raise HTTPException(404)
    except subprocess.CalledProcessError as exc:
        raise HTTPException(422, "Die WAV-Datei enthält keine unterstützte Audiospur.") from exc
    except (subprocess.TimeoutExpired, OSError) as exc:
        _logger.warning("Artist WAV stream conversion failed", exc_info=True)
        raise HTTPException(503, "Die Streamingfassung konnte gerade nicht erstellt werden.") from exc
    finally:
        temp.unlink(missing_ok=True)
    return target


def install_artist_releases(app, base, get_db, account, workspace, Artist, ArtistWebsite, uploads_dir, artist_access):
    class ArtistRelease(base):
        __tablename__ = "agency_artist_releases"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        title = Column(String(160), nullable=False)
        kind = Column(String(10), nullable=False)
        release_date = Column(Date, nullable=True)
        cover_url = Column(String(2048), nullable=False, default="")
        link_url = Column(String(2048), nullable=False, default="")
        published = Column(Boolean, nullable=False, default=False)
        publish_music = Column(Boolean, nullable=False, default=True)
        publish_video = Column(Boolean, nullable=False, default=True)

    class ArtistReleaseTrack(base):
        __tablename__ = "agency_artist_release_tracks"
        id = Column(Integer, primary_key=True)
        release_id = Column(Integer, ForeignKey(ArtistRelease.id, ondelete="CASCADE"), nullable=False, index=True)
        position = Column(Integer, nullable=False)
        title = Column(String(160), nullable=False)
        audio_url = Column(String(2048), nullable=False, default="")
        audio_file = Column(String(64), nullable=False, default="")

    audio_dir = Path(uploads_dir) / "artist-release-audio"

    def audio_path(filename):
        if not filename or not AUDIO_FILE_NAME.fullmatch(filename):
            return None
        path = audio_dir / filename
        return path if path.suffix in AUDIO_MIME else None

    def remove_file(filename):
        path = audio_path(filename)
        if path:
            files = (path, path.with_suffix(".mp3")) if path.suffix == ".wav" else (path,)
            for file in files:
                try:
                    file.unlink(missing_ok=True)
                except OSError:
                    _logger.warning("Artist release audio file could not be removed")

    def store_audio(upload, filename=None):
        if not upload or not upload.filename:
            return ""
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in AUDIO_MIME:
            raise HTTPException(422, "Bitte MP3, WAV, Ogg, Opus, M4A, WebM oder FLAC hochladen.")
        if upload.size is not None and upload.size > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Audiodateien dürfen höchstens 100 MiB groß sein.")
        header = upload.file.read(4096)
        if not _track_header_matches(suffix, header):
            raise HTTPException(422, "Der Dateiinhalt passt nicht zum gewählten Audioformat.")
        name = filename or secrets.token_hex(16) + suffix
        audio_dir.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            with (audio_dir / name).open("xb") as output:
                created = True
                output.write(header)
                total = len(header)
                while chunk := upload.file.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_AUDIO_BYTES:
                        raise HTTPException(413, "Audiodateien dürfen höchstens 100 MiB groß sein.")
                    output.write(chunk)
            if suffix == ".wav":
                _wav_stream_copy(audio_dir / name)
        except Exception:
            if created:
                remove_file(name)
            raise
        return name

    def release_list(db, artist_id, *, published=False):
        query = db.query(ArtistRelease).filter(ArtistRelease.artist_id == artist_id)
        if published:
            query = query.filter(ArtistRelease.published.is_(True))
        return query.order_by(ArtistRelease.release_date.desc().nullslast(), ArtistRelease.id.desc()).all()

    def track_groups(db, releases):
        groups = {release.id: [] for release in releases}
        if groups:
            tracks = (db.query(ArtistReleaseTrack).filter(ArtistReleaseTrack.release_id.in_(list(groups)))
                      .order_by(ArtistReleaseTrack.position.asc(), ArtistReleaseTrack.id.asc()))
            for track in tracks:
                groups[track.release_id].append(track)
        return groups

    def find_artist(db, artist_id):
        artist = db.get(Artist, artist_id)
        if not artist:
            raise HTTPException(404)
        return artist

    def find_release(db, artist_id, release_id, *, lock=False):
        query = db.query(ArtistRelease).filter_by(artist_id=artist_id, id=release_id)
        release = (query.with_for_update() if lock else query).first()
        if not release:
            raise HTTPException(404)
        return release

    def editable_track(db, release_id, track_id):
        track = (db.query(ArtistReleaseTrack).filter_by(id=track_id, release_id=release_id)
                 .with_for_update().first())
        if not track:
            raise HTTPException(404)
        return track

    def manage_url(artist_id):
        return f"/agency/artists/{artist_id}/releases"

    def can_manage(db, user, artist_id):
        return user.role == "admin" or artist_access(db, user, artist_id)

    def release_manager(artist_id: int, db=Depends(get_db), user=Depends(account)):
        if not can_manage(db, user, artist_id):
            raise HTTPException(403)
        return user

    def redirect(artist_id, notice, *, release_id=None):
        query = {"notice": notice}
        if release_id:
            query["release_id"] = release_id
        return RedirectResponse(f"{manage_url(artist_id)}?{urlencode(query)}", status_code=303)

    def form(action, fields, button, *, multipart=False):
        enctype = ' enctype="multipart/form-data"' if multipart else ""
        return f'<form method="post" action="{action}"{enctype}>{fields}<button type="submit">{button}</button></form>'

    def track_editor(track_url, track):
        edit_url = f"{track_url}/{track.id}"
        return (
            f'<details data-track-id="{track.id}"><summary>{track.position}. {_escape(track.title)}</summary>'
            + form(edit_url, _track_fields(track), "Track speichern", multipart=True)
            + form(f"{edit_url}/remove", "", "Track entfernen") + '</details>'
        )

    def set_release(release, title, kind, release_date, cover_url, link_url, published, publish_music, publish_video):
        title = title.strip()
        if not title or kind not in RELEASE_KINDS:
            raise HTTPException(422, "Bitte Titel und Typ der Veröffentlichung angeben.")
        release.title, release.kind, release.release_date = title, kind, release_date
        release.cover_url, release.link_url = _checked_url(cover_url), _checked_url(link_url)
        release.published, release.publish_music, release.publish_video = published, publish_music, publish_video

    def save_track(db, track, title, position, audio_url, upload, *, remove_audio=False):
        title = title.strip()
        if not title:
            raise HTTPException(422, "Bitte einen Tracktitel angeben.")
        audio_url = _checked_url(audio_url)
        new_file = store_audio(upload)
        old_file = track.audio_file
        track.title, track.position, track.audio_url = title, position, audio_url
        track.audio_file = new_file or ("" if remove_audio else old_file or "")
        db.add(track)
        try:
            db.commit()
        except Exception:
            db.rollback()
            remove_file(new_file)
            raise
        if new_file or remove_audio:
            remove_file(old_file)

    class ArtistReleases:
        def controls(self, db, artist_id, user):
            if can_manage(db, user, artist_id):
                return (f'<section><h3>Veröffentlichungen</h3>'
                        f'<nav class="agency-section-menu"><a href="{manage_url(artist_id)}">Musik verwalten</a></nav></section>')
            return ""

        def public_releases(self, db, artist_id, slug):
            site = db.get(ArtistWebsite, artist_id)
            if not site or not site.published or site.slug != slug:
                return []
            releases = release_list(db, artist_id, published=True)
            tracks = track_groups(db, releases)
            data = []
            for release in releases:
                track_data = []
                for track in tracks[release.id]:
                    path = audio_path(track.audio_file)
                    source = (f"/@{slug}/musik/{release.id}/{track.id}" if path and path.is_file()
                              else track.audio_url)
                    track_data.append({"title": track.title, "src": source})
                data.append({
                    "id": release.id, "title": release.title, "kind": release.kind,
                    "label": RELEASE_KINDS[release.kind],
                    "date": release.release_date.isoformat() if release.release_date else "",
                    "cover": release.cover_url, "link": release.link_url, "tracks": track_data,
                })
            return data

    @app.get("/agency/artist-upload.js", include_in_schema=False)
    def upload_script(user=Depends(account)):
        return FileResponse(UPLOAD_SCRIPT, media_type="application/javascript",
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    @app.get("/agency/artists/{artist_id}/releases")
    def manage_releases(artist_id: int, notice: str = "", release_id: int | None = None,
                        db=Depends(get_db), user=Depends(release_manager)):
        artist = find_artist(db, artist_id)
        url = manage_url(artist_id)
        releases = release_list(db, artist_id)
        tracks = track_groups(db, releases)
        if not releases:
            return workspace(db, user, artist_id, "releases", f"Veröffentlichungen · {artist.name}", platform_content(artist_id, "music"), notice)

        rows = [
            platform_content(artist_id, "music"),
            f'<details style="margin-top:26px;padding:14px 16px;border:1px solid #e2e8f0;border-radius:12px;background:#f8fafc"><summary style="cursor:pointer;font-weight:700;color:#475569">Archiv: Frühere lokale Agency-Releases ({len(releases)})</summary>'
            '<div style="margin-top:12px">'
            '<style>.wav-drop{border:2px dashed #9db0c8;border-radius:8px;padding:16px}'
            '.wav-drop.is-dragging,.wav-drop:focus-within{border-color:#2563eb;background:#eff6ff}'
            '[data-wav-queue]{padding-inline-start:22px;overflow-wrap:anywhere}'
            '[data-wav-queue] progress{width:min(100%,280px);margin-inline:8px}'
            '.release-editors>details{margin:12px 0}.release-editors summary{font-weight:800;cursor:pointer}.release-editor-danger{border-top:1px solid #fecaca;margin-top:18px;padding-top:14px}.release-editor-danger p{color:#991b1b}.release-editor-danger button{background:#dc2626}</style>'
            '<script src="/agency/artist-upload.js" defer></script>'
            '<div style="margin-bottom:12px"><form method="post" action="/agency/artists/' + str(artist_id) + '/music-sync"><button type="submit">Alte lokale Releases zu SAL Music übertragen</button></form></div>'
            '<section class="release-editors">',
        ]
        for release in releases:
            release_url = f"{url}/{release.id}"
            track_url = f"{release_url}/tracks"
            status = "Freigegeben" if release.published else "Entwurf"
            opened = " open" if release.id == release_id else ""
            rows.append(
                f'<details id="release-editor-{release.id}" data-release-editor{opened}><summary>{_escape(release.title)} · {RELEASE_KINDS.get(release.kind, release.kind)} · {status} ({len(tracks[release.id])} Tracks)</summary>'
                + form(release_url, _release_fields(release), "Veröffentlichung speichern")
                + '<h3>Tracks</h3>'
                + _wav_upload_form(f"{track_url}/upload-wav")
                + '<div data-track-list>'
            )
            for track in tracks[release.id]:
                rows.append(track_editor(track_url, track))
            next_position = min(9999, (tracks[release.id][-1].position + 1) if tracks[release.id] else 1)
            rows.append('</div><details data-single-track><summary>Track hinzufügen</summary>'
                        + form(track_url, _track_fields(position=next_position), "Track anlegen", multipart=True)
                        + '</details><div class="release-editor-danger"><p>Das Löschen entfernt dieses lokale Archiv-Release.</p>'
                        + f'<form method="post" action="{release_url}/remove" onsubmit="return confirm(\'Release inklusive aller Track-Einträge löschen?\');"><button type="submit">Release löschen</button></form>'
                        + '</div></details>')
        rows.append('</section></div></details>')
        return workspace(db, user, artist_id, "releases", f"Veröffentlichungen · {artist.name}", "".join(rows), notice)

    @app.post("/agency/artists/{artist_id}/releases")
    def create_release(artist_id: int, title: str = Form(min_length=1, max_length=160),
                       kind: str = Form(...), release_date: date | None = Form(None),
                       cover_url: str = Form("", max_length=2048), link_url: str = Form("", max_length=2048),
                       published: bool = Form(False), publish_music: bool = Form(False), publish_video: bool = Form(False), db=Depends(get_db), user=Depends(release_manager)):
        find_artist(db, artist_id)
        release = ArtistRelease(artist_id=artist_id)
        set_release(release, title, kind, release_date, cover_url, link_url, published, publish_music, publish_video)
        db.add(release)
        db.flush()
        release_id = release.id
        db.commit()
        return redirect(artist_id, "Veröffentlichung angelegt.", release_id=release_id)

    @app.post("/agency/artists/{artist_id}/releases/{release_id}")
    def update_release(artist_id: int, release_id: int, title: str = Form(min_length=1, max_length=160),
                       kind: str = Form(...), release_date: date | None = Form(None),
                       cover_url: str = Form("", max_length=2048), link_url: str = Form("", max_length=2048),
                       published: bool = Form(False), publish_music: bool = Form(False), publish_video: bool = Form(False), db=Depends(get_db), user=Depends(release_manager)):
        release = find_release(db, artist_id, release_id, lock=True)
        set_release(release, title, kind, release_date, cover_url, link_url, published, publish_music, publish_video)
        db.commit()
        return redirect(artist_id, "Veröffentlichung gespeichert.", release_id=release_id)

    @app.post("/agency/artists/{artist_id}/releases/{release_id}/remove")
    def delete_release(artist_id: int, release_id: int, db=Depends(get_db), user=Depends(release_manager)):
        release = find_release(db, artist_id, release_id, lock=True)
        release_tracks = (db.query(ArtistReleaseTrack)
                          .filter(ArtistReleaseTrack.release_id == release.id).all())
        filenames = {track.audio_file for track in release_tracks if track.audio_file}
        db.query(ArtistReleaseTrack).filter(ArtistReleaseTrack.release_id == release.id).delete(
            synchronize_session=False)
        db.delete(release)
        try:
            db.commit()
        except Exception:
            db.rollback()
            raise
        for filename in filenames:
            still_used = (db.query(ArtistReleaseTrack.id)
                          .filter(ArtistReleaseTrack.audio_file == filename).first())
            if not still_used:
                remove_file(filename)
        return redirect(artist_id, "Release gelöscht.")

    @app.post("/agency/artists/{artist_id}/releases/{release_id}/tracks")
    def create_track(artist_id: int, release_id: int, title: str = Form(min_length=1, max_length=160),
                     position: int = Form(ge=1, le=9999), audio_url: str = Form("", max_length=2048),
                     audio: UploadFile | None = File(None), db=Depends(get_db), user=Depends(release_manager)):
        find_release(db, artist_id, release_id, lock=True)
        save_track(db, ArtistReleaseTrack(release_id=release_id), title, position, audio_url, audio)
        return redirect(artist_id, "Track angelegt.", release_id=release_id)

    @app.post("/agency/artists/{artist_id}/releases/{release_id}/tracks/upload-wav")
    def upload_wav(artist_id: int, release_id: int, audio: UploadFile = File(...),
                   upload_id: str = Form(..., pattern=r"^[0-9a-f]{32}$"),
                   db=Depends(get_db), user=Depends(release_manager)):
        find_release(db, artist_id, release_id, lock=True)
        if not audio.filename or Path(audio.filename).suffix.lower() != ".wav":
            raise HTTPException(422, "Bitte eine WAV-Datei auswählen.")
        filename = hashlib.sha256(f"{release_id}:{upload_id}".encode()).hexdigest()[:32] + ".wav"
        track_url = f"{manage_url(artist_id)}/{release_id}/tracks"
        track = db.query(ArtistReleaseTrack).filter_by(release_id=release_id, audio_file=filename).first()
        if track:
            return {"id": track.id, "position": track.position, "html": track_editor(track_url, track)}
        position = db.query(func.max(ArtistReleaseTrack.position)).filter_by(release_id=release_id).scalar() or 0
        if position >= 9999:
            raise HTTPException(409, "Bitte zuerst Platz in der Track-Reihenfolge schaffen.")
        title = Path(audio.filename.replace("\\", "/")).stem.strip()[:160] or "Track"
        try:
            store_audio(audio, filename)
        except FileExistsError as exc:
            raise HTTPException(409, "Dieser Upload wird bereits verarbeitet. Bitte erneut versuchen.") from exc
        track = ArtistReleaseTrack(release_id=release_id, title=title, position=position + 1, audio_file=filename)
        db.add(track)
        try:
            db.commit()
        except Exception:
            db.rollback()
            remove_file(filename)
            raise
        return {"id": track.id, "position": track.position, "html": track_editor(track_url, track)}

    @app.post("/agency/artists/{artist_id}/releases/{release_id}/tracks/{track_id}")
    def update_track(artist_id: int, release_id: int, track_id: int, title: str = Form(min_length=1, max_length=160),
                     position: int = Form(ge=1, le=9999), audio_url: str = Form("", max_length=2048),
                     audio: UploadFile | None = File(None), remove_audio: bool = Form(False),
                     db=Depends(get_db), user=Depends(release_manager)):
        find_release(db, artist_id, release_id, lock=True)
        track = editable_track(db, release_id, track_id)
        save_track(db, track, title, position, audio_url, audio, remove_audio=remove_audio)
        return redirect(artist_id, "Track gespeichert.", release_id=release_id)

    @app.post("/agency/artists/{artist_id}/releases/{release_id}/tracks/{track_id}/remove")
    def delete_track(artist_id: int, release_id: int, track_id: int, db=Depends(get_db), user=Depends(release_manager)):
        find_release(db, artist_id, release_id, lock=True)
        track = editable_track(db, release_id, track_id)
        filename = track.audio_file
        db.delete(track)
        db.commit()
        remove_file(filename)
        return redirect(artist_id, "Track entfernt.", release_id=release_id)

    @app.api_route("/@{slug}/musik/{release_id}/{track_id}", methods=["GET", "HEAD"])
    def public_track(slug: str, release_id: int, track_id: int, request: Request, db=Depends(get_db)):
        if request.headers.get("sec-fetch-mode") == "navigate":
            raise HTTPException(404)
        track = (db.query(ArtistReleaseTrack)
                 .join(ArtistRelease, ArtistRelease.id == ArtistReleaseTrack.release_id)
                 .join(ArtistWebsite, ArtistWebsite.artist_id == ArtistRelease.artist_id)
                 .join(Artist, Artist.id == ArtistWebsite.artist_id)
                 .filter(ArtistWebsite.slug == slug, ArtistWebsite.published.is_(True),
                         ArtistRelease.id == release_id, ArtistRelease.published.is_(True),
                         (ArtistRelease.release_date.is_(None) | (ArtistRelease.release_date <= datetime.now(ZoneInfo("Europe/Berlin")).date())),
                         ArtistReleaseTrack.id == track_id).first())
        path = audio_path(track.audio_file) if track else None
        if not path or not path.is_file():
            raise HTTPException(404)
        if path.suffix == ".wav":
            path = _wav_stream_copy(path)
        return FileResponse(path, media_type=AUDIO_MIME[path.suffix], headers={
            "Content-Disposition": "inline", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })

    return ArtistReleases()
