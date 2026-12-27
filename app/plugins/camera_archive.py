import asyncio
import hashlib
import hmac
import html
import logging
import os
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import bindparam, text

from modules import camera_streams as streams
from modules.roles import ADMIN_ROLES

PLUGIN_META = {
    "id": "camera_archive",
    "name": "Kamera-Aufnahmen",
    "version": "1.0.1",
    "description": "Kameraarchiv mit 1- oder 2-Stunden-Clips, Download und Löschschutz.",
    "admin_sec": ("camera_archive", "📼 Kamera-Aufnahmen"),
    "route_prefixes": ("/camera-archive",),
}
ARCHIVE_PAGE = "/agency/cameras?view=recordings"
ADMIN_PAGE = "/?tab=admin&sec=camera_archive"
API = "/camera-archive"
LENGTH_KEY = "camera_archive_hours"
RETENTION_KEY = "camera_archive_retention_start"
RETENTION = 14 * 24 * 60 * 60
MARKER = ".sal-camera-archive"
CAMERA_DIR = re.compile(r"[1-9][0-9]{0,9}")
ARCHIVE_NAME = re.compile(r"(\d{8}T\d{6})-([0-9a-f]{12})-(\d{8,})-(\d+)s\.mp4")
logger = logging.getLogger(__name__)


def setting_values(db, *keys):
    return dict(db.execute(text("SELECT key, value FROM settings WHERE key IN :keys").bindparams(
        bindparam("keys", expanding=True),
    ), {"keys": keys}).all())


def active_plugin(db):
    if not Path(__file__).is_file():
        return False
    disabled = setting_values(db, "disabled_plugins").get("disabled_plugins") or ""
    return PLUGIN_META["id"] not in {part.strip() for part in disabled.split(",")}


def archive_hours(settings):
    return 2 if settings.get(LENGTH_KEY) == "2" else 1


def can_view(user):
    return user and (user.role in ADMIN_ROLES or "cams" in (user.allowed_views or "").split(","))


def csrf_token(request):
    session = request.cookies.get("ret_user", "")
    secret = os.getenv("SECRET_SALT", "GpcRetouren#2026!Salt")
    return hmac.new(secret.encode(), f"camera-archive:{session}".encode(), hashlib.sha256).hexdigest()


def url(base, **params):
    return html.escape(base + ("&" if "?" in base else "?") + urlencode(params), quote=True)


def local_time(timestamp, zone):
    if zone:
        try:
            return timestamp.astimezone(ZoneInfo(zone)).replace(tzinfo=None)
        except ZoneInfoNotFoundError:
            pass
    return timestamp


@dataclass(frozen=True)
class Recording:
    path: Path
    key: str
    started: datetime
    duration: int
    legacy: bool = False

    @property
    def protection(self):
        return self.path.with_suffix(".mp4.keep")

    @property
    def protected(self):
        return self.protection.is_file()


class RecordingArchive:
    def __init__(self, root):
        self.root = root
        self.lock = threading.RLock()

    def cameras(self):
        if self.root.is_symlink():
            return []
        return [
            path for path in self.root.glob("*")
            if CAMERA_DIR.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
        ]

    def camera_root(self, cam_id):
        name = str(cam_id)
        if not CAMERA_DIR.fullmatch(name) or self.root.is_symlink():
            return None
        root = self.root / name
        return None if root.is_symlink() else root

    def session_clips(self, session):
        try:
            yield from streams.completed_camera_clips(session)
        except (OSError, UnicodeError, ValueError):
            logger.warning("Aufnahmeliste in Kameraordner %s konnte nicht gelesen werden", session.name)

    def dated_recording(self, root, path):
        match = ARCHIVE_NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            return None
        try:
            started = datetime.strptime(match[1], "%Y%m%dT%H%M%S")
            duration = int(match[4])
        except ValueError:
            return None
        if path.relative_to(root).parts[:-1] != tuple(started.strftime("%Y-%m-%d").split("-")):
            return None
        return Recording(path, path.relative_to(root).as_posix(), started, duration)

    def recordings(self, cam_id, zone=None, *, legacy_only=False):
        root = self.camera_root(cam_id)
        if root is None:
            return
        for path in root.glob("*"):
            if path.is_symlink() or not path.is_dir():
                continue
            if streams.SESSION_NAME.fullmatch(path.name):
                if not legacy_only and (path / MARKER).exists():
                    continue
                for clip, started, duration in self.session_clips(path):
                    if not clip.is_symlink():
                        yield Recording(clip, clip.relative_to(root).as_posix(), local_time(started, zone), duration, True)
            elif not legacy_only and re.fullmatch(r"\d{4}", path.name):
                for month in path.glob("[0-9][0-9]"):
                    if month.is_symlink() or not month.is_dir():
                        continue
                    for day in month.glob("[0-9][0-9]"):
                        if day.is_symlink() or not day.is_dir():
                            continue
                        for clip in day.glob("*.mp4"):
                            recording = self.dated_recording(root, clip)
                            if recording:
                                yield recording

    def find(self, cam_id, key, zone=None):
        root = self.camera_root(cam_id)
        parts = key.split("/")
        if root is None or len(key) > 180:
            return None
        if len(parts) == 4 and all(re.fullmatch(r"\d{4}" if index == 0 else r"\d{2}", part)
                                   for index, part in enumerate(parts[:3])) and ARCHIVE_NAME.fullmatch(parts[3]):
            path = root.joinpath(*parts)
            if not any(parent.is_symlink() for parent in (path.parent, path.parent.parent, path.parent.parent.parent)):
                return self.dated_recording(root, path)
        if len(parts) == 2 and streams.SESSION_NAME.fullmatch(parts[0]) and streams.CLIP_NAME.fullmatch(parts[1]):
            session = root / parts[0]
            if not session.is_symlink() and not (session / MARKER).exists():
                for clip, started, duration in self.session_clips(session):
                    if clip.name == parts[1] and not clip.is_symlink():
                        return Recording(clip, key, local_time(started, zone), duration, True)
        return None

    def collect(self, zone):
        with self.lock:
            for camera in self.cameras():
                for session in camera.glob("*"):
                    if (not streams.SESSION_NAME.fullmatch(session.name) or session.is_symlink()
                            or not (session / MARKER).is_file() or not any(session.glob("*.mp4"))):
                        continue
                    for clip, started, duration in self.session_clips(session):
                        if clip.is_symlink():
                            continue
                        started = local_time(started, zone)
                        folder = camera
                        for component in (started.strftime("%Y"), started.strftime("%m"), started.strftime("%d")):
                            folder /= component
                            if folder.is_symlink():
                                break
                            folder.mkdir(exist_ok=True)
                        else:
                            destination = folder / (
                                f"{started:%Y%m%dT%H%M%S}-{session.name.rsplit('-', 1)[1]}-"
                                f"{clip.stem.removeprefix('clip-')}-{duration}s.mp4"
                            )
                            if not destination.exists():
                                clip.rename(destination)

    def remove(self, recording):
        recording.path.unlink()
        recording.protection.unlink(missing_ok=True)
        if not recording.legacy:
            for folder in (recording.path.parent, recording.path.parent.parent, recording.path.parent.parent.parent):
                try:
                    folder.rmdir()
                except OSError:
                    break

    def expire(self, now, retention_start, zone=None):
        with self.lock:
            for camera in self.cameras():
                for recording in list(self.recordings(int(camera.name), zone)):
                    if recording.protected or (recording.legacy and now - retention_start < RETENTION):
                        continue
                    try:
                        if now - recording.path.stat().st_mtime >= RETENTION:
                            self.remove(recording)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        logger.warning("Alte Kameraaufnahme konnte nicht gelöscht werden: %s", recording.path.name)


archive = RecordingArchive(streams.RECORDINGS_ROOT)


def camera_options(db, is_admin):
    query = "SELECT id, name FROM cameras" + ("" if is_admin else " WHERE is_active = TRUE")
    cameras = {cam_id: name or f"Kamera {cam_id}" for cam_id, name in db.execute(text(
        query + " ORDER BY id",
    ))}
    if is_admin:
        for path in archive.cameras():
            cameras.setdefault(int(path.name), f"Kamera {path.name} (Archiv)")
    return cameras


def duration_label(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def render_page(request, user, db):
    if not can_view(user):
        return '<div class="card"><h2>Kamera-Aufnahmen</h2><p>Keine Kameraberechtigung.</p></div>'
    is_admin = user.role in ADMIN_ROLES
    cameras = camera_options(db, is_admin)
    if not cameras:
        return '<div class="card"><h2>Kamera-Aufnahmen</h2><p>Es sind keine Kameras vorhanden.</p></div>'
    default_id = next(iter(cameras))
    raw_camera = request.query_params.get("camera", "")
    cam_id = int(raw_camera) if CAMERA_DIR.fullmatch(raw_camera) and int(raw_camera) in cameras else default_id
    zone = setting_values(db, "server_time_zone").get("server_time_zone")
    with archive.lock:
        recordings = sorted(archive.recordings(cam_id, zone), key=lambda item: item.started, reverse=True)
        protected = {item.key for item in recordings if item.protected}
    if request.query_params.get("protected") == "1":
        recordings = [item for item in recordings if item.key in protected]
        protection_filter = "1"
    else:
        protection_filter = "0"

    days = defaultdict(list)
    for recording in recordings:
        days[recording.started.date()].append(recording)
    try:
        current_day = date.fromisoformat(request.query_params.get("day", ""))
    except ValueError:
        current_day = next(iter(days), None)
    day_groups = defaultdict(lambda: defaultdict(list))
    for day in days:
        day_groups[day.year][day.month].append(day)
    date_tree = []
    for year, months in day_groups.items():
        month_tree = []
        for month, month_days in months.items():
            current_link = ' aria-current="page"'
            links = "".join(
                f'<a class="archive-day" href="{url(ARCHIVE_PAGE, camera=cam_id, day=day, protected=protection_filter)}"'
                f'{current_link if day == current_day else ""}>'
                f'{day:%d.%m.} <span>{len(days[day])}</span></a>'
                for day in month_days
            )
            month_tree.append(f'<details {"open" if current_day and (year, month) == (current_day.year, current_day.month) else ""}><summary>{month:02d}/{year}</summary>{links}</details>')
        date_tree.append(f'<details {"open" if current_day and year == current_day.year else ""}><summary>{year}</summary>{"".join(month_tree)}</details>')

    selected_key = request.query_params.get("play", "")
    day_recordings = days.get(current_day, ())
    selected = next((item for item in day_recordings if item.key == selected_key), None)
    player = ""
    if selected:
        source = url(f"{API}/file/{cam_id}", clip=selected.key)
        player = f'<div id="archive-player"><h3>{selected.started:%d.%m.%Y %H:%M:%S}</h3><video controls playsinline preload="metadata" src="{source}"></video></div>'
    rows = []
    for item in day_recordings:
        keep = item.key in protected
        badge = '<span class="badge bg-green">Geschützt</span>' if keep else ""
        play_url = url(ARCHIVE_PAGE, camera=cam_id, day=current_day, protected=protection_filter, play=item.key)
        download = url(f"{API}/file/{cam_id}", clip=item.key, download="1")
        controls = ""
        if is_admin:
            controls = f"""
                <form method="post" action="{API}/manage/{cam_id}">
                    <input type="hidden" name="csrf" value="{csrf_token(request)}">
                    <input type="hidden" name="clip" value="{html.escape(item.key, quote=True)}">
                    <input type="hidden" name="protected_only" value="{protection_filter}">
                    <button class="btn-secondary" name="action" value="{'unprotect' if keep else 'protect'}">{'Schutz aufheben' if keep else 'Schützen'}</button>
                    <button class="btn-danger" name="action" value="delete" onclick="return confirm('Diese Aufnahme endgültig löschen?');">Löschen</button>
                </form>
            """
        rows.append(f"""
            <tr><td><strong>{item.started:%H:%M:%S}</strong> {badge}</td>
                <td>{duration_label(item.duration)}</td>
                <td><div class="archive-actions"><a class="btn" href="{play_url}#archive-player">Abspielen</a>
                    <a class="btn btn-secondary" href="{download}">Download</a>{controls}</div></td></tr>
        """)
    options = "".join(
        f'<option value="{key}" {"selected" if key == cam_id else ""}>{html.escape(name)}</option>'
        for key, name in sorted(cameras.items(), key=lambda pair: pair[1].casefold())
    )
    empty = '<p>Für diesen Tag sind keine Aufnahmen vorhanden.</p>' if current_day else '<p>Es sind keine abgeschlossenen Aufnahmen vorhanden.</p>'
    table = f'<table><thead><tr><th>Beginn</th><th>Dauer</th><th>Aktionen</th></tr></thead><tbody>{"".join(rows)}</tbody></table>' if rows else empty
    status_text = {"protected": "Aufnahme geschützt.", "unprotected": "Löschschutz aufgehoben.", "deleted": "Aufnahme gelöscht."}
    status = status_text.get(request.query_params.get("archive_status", ""), "")
    day_title = f"{current_day:%d.%m.%Y}" if current_day else "Aufnahmen"
    return f"""
    <style>
    .archive-layout {{ display:grid;grid-template-columns:minmax(150px,200px) minmax(0,1fr);gap:16px; }}
    .archive-filters, .archive-actions, .archive-actions form {{ display:flex;flex-wrap:wrap;align-items:end;gap:6px;margin:0; }}
    .archive-date-tree details {{ padding:4px 0 4px 10px; }}
    .archive-date-tree summary {{ cursor:pointer;font-weight:650; }}
    .archive-day {{ display:flex;justify-content:space-between;padding:4px 8px;text-decoration:none;color:#1d4ed8; }}
    .archive-day[aria-current] {{ background:#dbeafe;border-radius:5px;font-weight:700; }}
    .archive-main {{ overflow-x:auto; }}
    #archive-player video {{ display:block;width:100%;max-height:55vh;background:#0f172a; }}
    @media(max-width:760px) {{ .archive-layout {{ grid-template-columns:minmax(0,1fr); }} }}
    </style>
    <div class="card">
        <h2>Kamera-Aufnahmen</h2>
        <form method="get" action="/agency/cameras" class="archive-filters">
            <input type="hidden" name="view" value="recordings">
            <label>Kamera <select name="camera">{options}</select></label>
            <label>Datum <input type="date" name="day" value="{current_day or ""}"></label>
            <label><input type="checkbox" name="protected" value="1" {"checked" if protection_filter == "1" else ""}> Nur geschützte Aufnahmen</label>
            <button type="submit">Anzeigen</button>
            <a class="btn btn-secondary" href="/?tab=cams">Live-Kameras</a>
        </form>
        {f'<p class="alert" role="status">{status}</p>' if status else ""}
    </div>
    <div class="archive-layout">
        <nav class="card archive-date-tree" aria-label="Aufnahmen nach Datum">{"".join(date_tree) or "Keine Aufnahmetage"}</nav>
        <section class="card archive-main"><h3>{day_title}</h3>{player}{table}</section>
    </div>
    """


def render_admin(request, user, db):
    if user.role not in ADMIN_ROLES:
        return ""
    hours = archive_hours(setting_values(db, LENGTH_KEY))
    return f"""
    <div class="card">
        <h2>Kamera-Aufnahmen</h2>
        <p>Die Dauer gilt für alle Kameras mit aktiver RTSP-Aufzeichnung. Bei Neustarts oder Verbindungsabbrüchen können Aufnahmen kürzer ausfallen.</p>
        <form method="post" action="{API}/settings" style="display:flex;align-items:end;gap:8px;">
            <input type="hidden" name="csrf" value="{csrf_token(request)}">
            <label>Aufnahmelänge <select name="hours"><option value="1" {"selected" if hours == 1 else ""}>1 Stunde</option>
            <option value="2" {"selected" if hours == 2 else ""}>2 Stunden</option></select></label>
            <button type="submit">Speichern</button>
        </form>
        <p>Abgeschlossene Aufnahmen werden nach 14 Tagen automatisch gelöscht. Mit „Schützen“ bleiben sie im Archiv.</p>
        <p>Bereits vorhandene Kurzclips erhalten ab dem ersten Start des Plugins 14 Tage Zeit zum Schützen.</p>
        <a class="btn" href="{ARCHIVE_PAGE}">Aufnahmen ansehen</a>
    </div>
    """


def register_plugin(app, SessionLocal, get_current_user):
    router = APIRouter()
    camera_dialog = APIRouter()
    core_camera_command = streams.camera_command

    def recording_command(url, transport, segment_prefix, archive_path=None):
        command = core_camera_command(url, transport, segment_prefix, archive_path)
        if not archive_path:
            return command
        try:
            with SessionLocal() as db:
                if not active_plugin(db):
                    return command
                hours = archive_hours(setting_values(db, LENGTH_KEY))
            folder = Path(archive_path)
            camera = archive.camera_root(folder.parent.name)
            if (camera is None or not streams.SESSION_NAME.fullmatch(folder.name)
                    or (camera / folder.name).is_symlink() or "segment_time=60:" not in command[-1]):
                return command
            (camera / folder.name / MARKER).touch(exist_ok=True)
            command[-1] = command[-1].replace("segment_time=60:", f"segment_time={hours * 3600}:", 1)
        except Exception:
            logger.exception("Archiv-Aufnahmedauer konnte nicht gesetzt werden")
        return command

    def sweep(cleanup):
        with SessionLocal() as db:
            if not active_plugin(db):
                return
            settings = setting_values(db, RETENTION_KEY, "server_time_zone")
            if RETENTION_KEY not in settings:
                db.execute(text(
                    "INSERT INTO settings (key, value) VALUES (:key, :value) ON CONFLICT (key) DO NOTHING"
                ), {"key": RETENTION_KEY, "value": str(time.time())})
                db.commit()
                settings.update(setting_values(db, RETENTION_KEY))
        zone = settings.get("server_time_zone")
        archive.collect(zone)
        if cleanup:
            archive.expire(time.time(), float(settings[RETENTION_KEY]), zone)

    async def supervise(stop):
        next_cleanup = 0
        while not stop.is_set():
            try:
                now = time.monotonic()
                cleanup = now >= next_cleanup
                await asyncio.to_thread(sweep, cleanup)
                if cleanup:
                    next_cleanup = now + 300
            except Exception:
                logger.exception("Kameraarchiv konnte nicht aktualisiert werden")
            try:
                await asyncio.wait_for(stop.wait(), timeout=12)
            except asyncio.TimeoutError:
                pass

    async def startup():
        stop = asyncio.Event()
        app.state.camera_archive_stop = stop
        app.state.camera_archive_task = asyncio.create_task(supervise(stop))

    async def shutdown():
        stop = getattr(app.state, "camera_archive_stop", None)
        if stop is not None:
            stop.set()
            await app.state.camera_archive_task
        if streams.camera_command is recording_command:
            streams.camera_command = core_camera_command

    def authorize(request, db, *, csrf=None):
        if not active_plugin(db):
            raise HTTPException(status_code=404, detail="Kamera-Archiv ist deaktiviert.")
        user = get_current_user(request, db)
        if not can_view(user):
            raise HTTPException(status_code=403, detail="Keine Kameraberechtigung.")
        if csrf is not None and (
            user.role not in ADMIN_ROLES or not hmac.compare_digest(csrf.encode(), csrf_token(request).encode())
        ):
            raise HTTPException(status_code=403, detail="Keine Berechtigung oder ungültiges Formular.")
        return user

    def load_recording(db, cam_id, clip, user):
        if user.role not in ADMIN_ROLES:
            camera = db.execute(text("SELECT id FROM cameras WHERE id = :id AND is_active = TRUE"), {"id": cam_id}).scalar()
            if camera is None:
                raise HTTPException(status_code=404, detail="Kamera nicht gefunden.")
        zone = setting_values(db, "server_time_zone").get("server_time_zone")
        recording = archive.find(cam_id, clip, zone)
        if recording is None:
            raise HTTPException(status_code=404, detail="Aufnahme nicht gefunden.")
        return recording

    @camera_dialog.get("/cams/recordings/{cam_id}", include_in_schema=False)
    def recordings_for_camera_dialog(cam_id: int, request: Request):
        if not 1 <= cam_id <= 2_147_483_647:
            raise HTTPException(status_code=404, detail="Kamera nicht gefunden.")
        with SessionLocal() as db:
            if not can_view(get_current_user(request, db)):
                raise HTTPException(status_code=403, detail="Keine Kameraberechtigung.")
            camera = db.execute(text(
                "SELECT id FROM cameras WHERE id = :id AND is_active = TRUE"
            ), {"id": cam_id}).scalar()
            if camera is None:
                raise HTTPException(status_code=404, detail="Kamera nicht gefunden.")
            enabled = active_plugin(db)
            zone = setting_values(db, "server_time_zone").get("server_time_zone") if enabled else None
        with archive.lock:
            clips = sorted(
                archive.recordings(cam_id, zone, legacy_only=not enabled), key=lambda item: item.started, reverse=True,
            )
        return JSONResponse([
            {
                "label": f"{clip.started:%d.%m.%Y %H:%M:%S} · {duration_label(clip.duration)}",
                "url": (
                    f"{API}/file/{cam_id}?{urlencode({'clip': clip.key})}"
                    if enabled else f"/cams/recordings/{cam_id}/{clip.key}"
                ),
            }
            for clip in clips
        ], headers={"Cache-Control": "no-store"})

    @router.get(API + "/file/{cam_id}")
    def recording_file(cam_id: int, request: Request, clip: str, download: bool = False):
        if not CAMERA_DIR.fullmatch(str(cam_id)) or cam_id > 2_147_483_647:
            raise HTTPException(status_code=404, detail="Kamera nicht gefunden.")
        with SessionLocal() as db, archive.lock:
            user = authorize(request, db)
            recording = load_recording(db, cam_id, clip, user)
            filename = f"Kamera-{cam_id}-{recording.started:%Y-%m-%d_%H-%M-%S}.mp4" if download else None
            return FileResponse(recording.path, media_type="video/mp4", filename=filename, headers={
                "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            })

    @router.post(API + "/manage/{cam_id}")
    def manage_recording(
        cam_id: int, request: Request, clip: str = Form(...), action: str = Form(...),
        csrf: str = Form(""), protected_only: str = Form("0"),
    ):
        with SessionLocal() as db, archive.lock:
            user = authorize(request, db, csrf=csrf)
            recording = load_recording(db, cam_id, clip, user)
            try:
                if action == "protect":
                    with recording.protection.open("x"):
                        pass
                    status = "protected"
                elif action == "unprotect":
                    recording.protection.unlink(missing_ok=True)
                    status = "unprotected"
                elif action == "delete":
                    archive.remove(recording)
                    status = "deleted"
                else:
                    raise HTTPException(status_code=400, detail="Unbekannte Aktion.")
            except FileExistsError:
                status = "protected"
            except OSError as error:
                raise HTTPException(status_code=409, detail="Aufnahme konnte nicht geändert werden.") from error
        query = urlencode({
            "camera": cam_id, "day": recording.started.date(), "archive_status": status,
            "protected": "1" if protected_only == "1" else "0",
        })
        return RedirectResponse(f"{ARCHIVE_PAGE}&{query}", status_code=303)

    @router.post(API + "/settings")
    def save_settings(request: Request, hours: str = Form(...), csrf: str = Form("")):
        with SessionLocal() as db:
            authorize(request, db, csrf=csrf)
            if hours not in ("1", "2"):
                raise HTTPException(status_code=400, detail="Wähle eine oder zwei Stunden.")
            previous = archive_hours(setting_values(db, LENGTH_KEY))
            db.execute(text(
                "INSERT INTO settings (key, value) VALUES (:key, :value) ON CONFLICT (key) DO UPDATE SET value = excluded.value"
            ), {"key": LENGTH_KEY, "value": hours})
            db.commit()
        if previous != int(hours):
            manager = streams.camera_streams
            with manager.lock:
                for cam_id, worker in list(manager.workers.items()):
                    if worker.recording:
                        worker.close()
                        del manager.workers[cam_id]
        return RedirectResponse(ADMIN_PAGE + "&msg=Aufnahmel%C3%A4nge+gespeichert", status_code=303)

    app.include_router(router)
    # Match the existing camera dialog URL before its original, flat-directory route.
    app.router.routes.insert(0, camera_dialog.routes[0])
    streams.camera_command = recording_command
    app.router.add_event_handler("startup", startup)
    app.router.add_event_handler("shutdown", shutdown)
