import asyncio
import hashlib
import hmac
import html
import logging
import secrets
import time
from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from modules.roles import ADMIN_ROLES

try:
    import plugins.backups_restore_support as backup_support
except ModuleNotFoundError as error:
    if error.name not in ("plugins", "plugins.backups_restore_support"):
        raise
    from modules import database_backup as backup_support

BackupError = backup_support.BackupError
CHUNK_SIZE = backup_support.CHUNK_SIZE
DIGEST = backup_support.DIGEST
IDENTIFIER = backup_support.IDENTIFIER
MAX_BACKUP_BYTES = backup_support.MAX_BACKUP_BYTES
RECEIVE_PATH = backup_support.RECEIVE_PATH
backup_endpoint = backup_support.backup_endpoint
backups = backup_support.backups
tls_context = backup_support.tls_context

PLUGIN_META = {
    "id": "backups_restore",
    "name": "Backups & Restore",
    "version": "1.1.1",
    "description": "Sichert PostgreSQL und die SAL-Dateiordner. Unterstützt Wiederherstellung und geplante Übertragung.",
    "admin_sec": ("backups_restore", "💾 Backups & Restore"),
    "route_prefixes": ("/admin/backups", RECEIVE_PATH),
}
ADMIN_PATH = "/admin/backups"
PAGE = "/?tab=admin&sec=backups_restore"
CATEGORIES = {
    "manual": "Manuell", "upload": "Upload", "received": "Empfangen", "before-restore": "Vor Wiederherstellung",
}
logger = logging.getLogger(__name__)


def csrf_token(request, state):
    cookie = request.cookies.get("ret_user", "")
    return hmac.new(state["receive_token"].encode(), cookie.encode(), hashlib.sha256).hexdigest()


def return_to_page(message):
    return RedirectResponse(PAGE + "&" + urlencode({"msg": message}), status_code=303)


def render_admin(request, user, db):
    if user.role not in ADMIN_ROLES:
        return ""
    state = backups.state()
    csrf = f'<input type="hidden" name="csrf" value="{csrf_token(request, state)}">'
    receiver_url = html.escape(str(request.base_url).rstrip("/") + RECEIVE_PATH, quote=True)
    rows = []
    for archive in backups.archives():
        name = archive.name
        category, timestamp, _ = name.rsplit("-", 2)
        created = datetime.strptime(timestamp, "%Y%m%dT%H%M%S%fZ")
        size = archive.stat().st_size / 1024 ** 2
        contents = "Datenbank und Dateiordner" if archive.suffix == ".zip" else "Datenbank"
        rows.append(f"""
        <tr><td>{created:%d.%m.%Y %H:%M:%S} UTC</td><td>{CATEGORIES[category]}</td><td>{size:.2f} MiB</td>
        <td><code>{name}</code></td><td>
        <a href="{ADMIN_PATH}/download/{name}">Herunterladen</a>
        <form method="post" action="{ADMIN_PATH}/restore" style="margin-top:6px;"
              onsubmit="return confirm('Dieses Backup ersetzt: {contents}. Schreibzugriffe vor der Wiederherstellung beenden. Fortfahren?');">
            {csrf}<input type="hidden" name="name" value="{name}">
            <label><input type="checkbox" name="confirm" value="yes" required> {contents} ersetzen</label>
            <button type="submit" class="btn-amber">Wiederherstellen</button>
        </form></td></tr>
        """)
    archive_rows = "".join(rows) or '<tr><td colspan="5">Noch keine Backups vorhanden.</td></tr>'
    mode_options = "".join(
        f'<option value="{value}" {"selected" if state["mode"] == value else ""}>{label}</option>'
        for value, label in (("local", "Nur lokale Backups"), ("send", "Quelle · automatisch senden"), ("receive", "Ziel · empfangen und einspielen"))
    )
    interval_options = "".join(
        f'<option value="{minutes}" {"selected" if state["interval"] == minutes else ""}>{label}</option>'
        for minutes, label in ((5, "Alle 5 Minuten"), (60, "Stündlich"))
    )
    send_now = (
        f'<form method="post" action="{ADMIN_PATH}/send" style="margin-top:12px;">{csrf}'
        '<button type="submit" class="btn-cyan">Jetzt senden</button></form>'
        if state["mode"] == "send" else ""
    )
    next_run = state.get("next_run", 0)
    schedule = ""
    if state["mode"] == "send" and next_run:
        schedule = f"<p>Nächster Versand: {datetime.utcfromtimestamp(next_run):%d.%m.%Y %H:%M:%S} UTC</p>"
    return f"""
    <div class="card">
        <h2>💾 Backups &amp; Restore</h2>
        <p>Das Backup-ZIP enthält PostgreSQL, Uploads (unter anderem Retourenfotos), Chat-Medien, Cloud-Dateien
        und Kameraaufnahmen. Unterbrich Schreibzugriffe und Kameraaufzeichnungen während der Sicherung und Wiederherstellung.</p>
        <form method="post" action="{ADMIN_PATH}/create">{csrf}
            <button type="submit">Aktuelles Backup erstellen</button>
        </form>
        <form method="post" action="{ADMIN_PATH}/upload" enctype="multipart/form-data" style="margin-top:12px;">
            {csrf}<label>Backup-Datei <input type="file" name="archive" accept=".zip,.dump" required></label>
            <button type="submit" class="btn-secondary">Backup hochladen</button>
        </form>
        <p>Hochgeladene Sicherungen (bis 1 GiB) erscheinen in der Liste und lassen sich einzeln wiederherstellen.
        Verwende nur Backups einer vertrauenswürdigen SAL-Instanz mit passendem Datenbankschema.</p>
    </div>
    <div class="card" style="overflow-x:auto;">
        <h3>Gespeicherte Backups</h3>
        <table><thead><tr><th>Gespeichert</th><th>Herkunft</th><th>Größe</th><th>Datei</th><th>Aktionen</th></tr></thead>
        <tbody>{archive_rows}</tbody></table>
    </div>
    <div class="card">
        <h3>Server-Synchronisation</h3>
        <p>Die Quelle sendet Datenbank und Dateiordner (bis 1 GiB). Das Ziel ersetzt diesen Bestand automatisch
        und sichert den vorherigen Stand. Netzwerkname und Server-IP bleiben am Ziel erhalten.</p>
        <p>Trage auf der Quelle die Empfangsadresse und den Schlüssel dieser Instanz ein.</p>
        <p><label>Empfangsadresse <input readonly type="url" value="{receiver_url}" style="width:min(100%,520px);"></label></p>
        <p><label>Empfangsschlüssel <input readonly type="password" id="backup-receive-token"
            value="{html.escape(state['receive_token'], quote=True)}" autocomplete="off"></label>
            <button type="button" class="btn-secondary"
                onclick="const field=document.getElementById('backup-receive-token'); field.type=field.type==='password'?'text':'password';">Ein-/ausblenden</button></p>
        <form method="post" action="{ADMIN_PATH}/settings" style="display:grid;gap:10px;max-width:660px;">
            {csrf}
            <label>Betriebsart <select name="mode">{mode_options}</select></label>
            <label>Zieladresse <input name="target" type="url" value="{html.escape(state.get('target', ''), quote=True)}"
                placeholder="https://zielserver" style="width:100%;"></label>
            <label>Empfangsschlüssel des Ziels <input name="send_token" type="password" autocomplete="new-password"
                placeholder="Leer lassen, um den gespeicherten Schlüssel zu behalten" style="width:100%;"></label>
            <label>Intervall <select name="interval">{interval_options}</select></label>
            <label>Zielzertifikat (PEM, bei selbstsigniertem HTTPS)
                <textarea name="target_ca" rows="3" style="width:100%;">{html.escape(state.get('target_ca', ''))}</textarea></label>
            <label><input type="checkbox" name="allow_receive" value="yes" {"checked" if state["mode"] == "receive" else ""}>
                Diese Instanz darf beim Empfang automatisch überschrieben werden</label>
            <div><button type="submit">Synchronisation speichern</button></div>
        </form>
        {send_now}{schedule}
        <p>Letzter Lauf: {html.escape(state.get('last_run', 'Noch kein Lauf'))}</p>
        <p><b>Status:</b> {html.escape(state.get('status', 'Bereit'))}</p>
        <form method="post" action="{ADMIN_PATH}/rotate" onsubmit="return confirm('Empfangsschlüssel erneuern?');">
            {csrf}<button type="submit" class="btn-secondary">Empfangsschlüssel erneuern</button>
        </form>
    </div>
    """


def register_plugin(app, SessionLocal, get_current_user):
    router = APIRouter()

    def plugin_enabled(db):
        disabled = db.execute(text("SELECT value FROM settings WHERE key = 'disabled_plugins'")).scalar() or ""
        return PLUGIN_META["id"] not in {value.strip() for value in disabled.split(",")}

    def database_url(*, request=None, admin=False):
        with SessionLocal() as db:
            if not plugin_enabled(db):
                raise HTTPException(status_code=404, detail="Backup-Plugin deaktiviert.")
            if admin:
                user = get_current_user(request, db)
                if not user or user.role not in ADMIN_ROLES:
                    raise HTTPException(status_code=403, detail="Keine Backup-Berechtigung.")
            return db.get_bind().url

    def authorize_admin(request, csrf=None):
        url = database_url(request=request, admin=True)
        if csrf is not None and (
            not DIGEST.fullmatch(csrf) or not hmac.compare_digest(csrf, csrf_token(request, backups.state()))
        ):
            raise HTTPException(status_code=403, detail="Ungültiges Formular. Bitte die Seite neu laden.")
        return url

    def run_transfer(force=False):
        try:
            with backups.operation():
                state = backups.state()
                if state["mode"] != "send" or (not force and state.get("next_run", 0) > time.time()):
                    return "Kein Versand fällig."
                url = database_url()
                started = datetime.utcnow().strftime("%d.%m.%Y %H:%M:%S UTC")
                backups.state(next_run=time.time() + state["interval"] * 60, last_run=started, status="Backup wird gesendet …")
                try:
                    backups.send(url, state)
                except (BackupError, OSError) as error:
                    message = str(error) if isinstance(error, BackupError) else "Backup-Datei konnte nicht verarbeitet werden."
                    backups.state(status=message)
                    return message
                backups.state(status="Backup am Ziel erfolgreich eingespielt.")
                return "Backup am Ziel erfolgreich eingespielt."
        except BackupError as error:
            return str(error)

    async def scheduler():
        while True:
            try:
                await run_in_threadpool(run_transfer)
            except HTTPException as error:
                if error.status_code != 404:
                    logger.warning("Backup scheduler authorization failed")
            except Exception:
                logger.warning("Backup scheduler failed")
            await asyncio.sleep(10)

    @router.post(ADMIN_PATH + "/create")
    def create_backup(request: Request, csrf: str = Form("")):
        url = authorize_admin(request, csrf)
        try:
            with backups.operation(), backups.staging_file() as path:
                backups.create(url, path)
                backups.publish(path, "manual")
            return return_to_page("Backup erstellt.")
        except BackupError as error:
            return return_to_page(str(error))
        except OSError:
            return return_to_page("Backup konnte nicht geschrieben werden.")

    @router.get(ADMIN_PATH + "/download/{name}")
    def download_backup(name: str, request: Request):
        authorize_admin(request)
        archive = backups.archive(name)
        if not archive:
            raise HTTPException(status_code=404, detail="Backup nicht gefunden.")
        return FileResponse(archive, filename=archive.name, media_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})

    @router.post(ADMIN_PATH + "/upload")
    async def upload_backup(request: Request):
        await run_in_threadpool(authorize_admin, request)
        async with request.form(max_files=1, max_fields=3) as fields:
            await run_in_threadpool(authorize_admin, request, str(fields.get("csrf", "")))
            upload = fields.get("archive")
            if not isinstance(upload, UploadFile):
                return return_to_page("Bitte eine Backup-Datei auswählen.")
            try:
                with backups.operation(), backups.staging_file() as path:
                    if upload.size and upload.size > MAX_BACKUP_BYTES:
                        return return_to_page("Die Backup-Datei darf höchstens 1 GiB groß sein.")
                    await run_in_threadpool(backups.ensure_space, upload.size or 0)
                    with path.open("wb") as file:
                        total = 0
                        while chunk := await upload.read(CHUNK_SIZE):
                            total += len(chunk)
                            if total > MAX_BACKUP_BYTES:
                                return return_to_page("Die Backup-Datei darf höchstens 1 GiB groß sein.")
                            await run_in_threadpool(file.write, chunk)
                    await run_in_threadpool(backups.inspect, path)
                    backups.publish(path, "upload")
                return return_to_page("Backup hochgeladen.")
            except BackupError as error:
                return return_to_page(str(error))
            except OSError:
                return return_to_page("Backup-Datei konnte nicht verarbeitet werden.")

    @router.post(ADMIN_PATH + "/restore")
    def restore_backup(request: Request, name: str = Form(""), confirm: str = Form(""), csrf: str = Form("")):
        url = authorize_admin(request, csrf)
        if confirm != "yes":
            return return_to_page("Bitte die Wiederherstellung bestätigen.")
        archive = backups.archive(name)
        if not archive:
            raise HTTPException(status_code=404, detail="Backup nicht gefunden.")
        try:
            with backups.operation():
                backups.restore(url, archive)
                backups.state(last_digest="", status="Backup manuell wiederhergestellt.")
            return return_to_page("Backup wiederhergestellt.")
        except BackupError as error:
            return return_to_page(str(error))
        except OSError:
            return return_to_page("Wiederherstellung fehlgeschlagen. Prüfe den Speicherplatz und die Sicherung vor Wiederherstellung.")

    @router.post(ADMIN_PATH + "/settings")
    def save_settings(
        request: Request, mode: str = Form("local"), target: str = Form(""), send_token: str = Form(""),
        interval: int = Form(60), target_ca: str = Form(""), allow_receive: str = Form(""), csrf: str = Form(""),
    ):
        authorize_admin(request, csrf)
        if mode not in ("local", "send", "receive") or interval not in (5, 60):
            return return_to_page("Ungültige Betriebsart oder ungültiges Intervall.")
        if mode == "receive" and allow_receive != "yes":
            return return_to_page("Bitte das automatische Einspielen auf dem Ziel bestätigen.")
        try:
            with backups.operation():
                state = backups.state()
                target = backup_endpoint(target) if target.strip() or mode == "send" else ""
                send_token = send_token.strip() or state.get("send_token", "")
                if mode == "send" and not send_token:
                    return return_to_page("Bitte den Empfangsschlüssel der Zielinstanz eintragen.")
                if len(send_token) > 256 or any(
                    not char.isascii() or not (char.isalnum() or char in "-_") for char in send_token
                ):
                    return return_to_page("Ungültiger Empfangsschlüssel.")
                target_ca = target_ca.strip()
                tls_context(target_ca)
                next_run = time.time() + interval * 60 if mode == "send" else 0
                backups.state(mode=mode, target=target, send_token=send_token, target_ca=target_ca,
                              interval=interval, next_run=next_run, status="Einstellungen gespeichert.")
            return return_to_page("Synchronisation gespeichert.")
        except BackupError as error:
            return return_to_page(str(error))

    @router.post(ADMIN_PATH + "/rotate")
    def rotate_token(request: Request, csrf: str = Form("")):
        authorize_admin(request, csrf)
        try:
            with backups.operation():
                backups.state(receive_token=secrets.token_urlsafe(32), source="", last_digest="")
            return return_to_page("Empfangsschlüssel erneuert.")
        except BackupError as error:
            return return_to_page(str(error))

    @router.post(ADMIN_PATH + "/send")
    def send_now(request: Request, csrf: str = Form("")):
        authorize_admin(request, csrf)
        return return_to_page(run_transfer(force=True))

    @router.post(RECEIVE_PATH)
    async def receive_backup(request: Request):
        state = backups.state()
        auth = request.headers.get("authorization", "")
        expected = "Bearer " + state["receive_token"]
        if request.url.scheme != "https" or not hmac.compare_digest(auth.encode(), expected.encode()):
            raise HTTPException(status_code=403, detail="Empfang nicht autorisiert.")
        if state["mode"] != "receive":
            raise HTTPException(status_code=409, detail="Empfang nicht aktiviert.")
        source = request.headers.get("x-sal-backup-source", "")
        digest = request.headers.get("x-sal-backup-sha256", "")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            length = 0
        if (not IDENTIFIER.fullmatch(source) or source == state["instance"] or not DIGEST.fullmatch(digest)
                or length <= 0 or request.headers.get("content-type") != "application/octet-stream"):
            raise HTTPException(status_code=400, detail="Ungültige Backup-Metadaten.")
        if length > MAX_BACKUP_BYTES:
            raise HTTPException(status_code=413, detail="Backup überschreitet 1 GiB.")

        try:
            with backups.operation():
                state = backups.state()
                if state["mode"] != "receive" or state["receive_token"] != expected.removeprefix("Bearer "):
                    raise HTTPException(status_code=409, detail="Empfangskonfiguration geändert.")
                if state.get("source") and state["source"] != source:
                    raise HTTPException(status_code=409, detail="Empfangsschlüssel ist bereits einer anderen Quelle zugeordnet.")
                url = await run_in_threadpool(database_url)
                with backups.staging_file() as path:
                    await run_in_threadpool(backups.ensure_space, length)
                    hash_value = hashlib.sha256()
                    total = 0
                    with path.open("wb") as file:
                        async for chunk in request.stream():
                            total += len(chunk)
                            if total > length:
                                raise HTTPException(status_code=413, detail="Backup überschreitet die angegebene Größe.")
                            hash_value.update(chunk)
                            await run_in_threadpool(file.write, chunk)
                    if total != length or not hmac.compare_digest(hash_value.hexdigest(), digest):
                        raise HTTPException(status_code=400, detail="Backup unvollständig oder Prüfsumme ungültig.")
                    if state.get("last_digest") == digest:
                        return JSONResponse({"status": "duplicate"})
                    started = datetime.utcnow().strftime("%d.%m.%Y %H:%M:%S UTC")
                    backups.state(last_run=started, status="Empfangenes Backup wird eingespielt …")
                    try:
                        await run_in_threadpool(lambda: backups.restore(url, path, preserve_network=True))
                    except (BackupError, OSError) as error:
                        message = str(error) if isinstance(error, BackupError) else "Backup konnte nicht wiederhergestellt werden."
                        backups.state(status=message)
                        raise HTTPException(status_code=422, detail=message) from None
                    backups.publish(path, "received")
                    backups.state(source=source, last_digest=digest, status="Empfangenes Backup erfolgreich eingespielt.")
                    return JSONResponse({"status": "restored"})
        except BackupError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    async def start_scheduler():
        app.state.backup_scheduler = asyncio.create_task(scheduler())

    async def stop_scheduler():
        task = getattr(app.state, "backup_scheduler", None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app.router.add_event_handler("startup", start_scheduler)
    app.router.add_event_handler("shutdown", stop_scheduler)
    app.include_router(router)

