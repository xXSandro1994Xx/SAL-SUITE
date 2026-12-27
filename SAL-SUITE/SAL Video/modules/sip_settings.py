"""Per-channel SIP credentials and the authenticated gateway inventory."""
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from html import escape
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

HOST_PATTERN = r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?"
USER_PATTERN = r"[A-Za-z0-9+_.@%!*~$'()=-]{1,120}"
PASSWORD_PATTERN = r"[^\x00-\x1f\x7f]{1,256}"
MAX_CHANNEL_ID = 0xFFFFFFFF
MAX_MUSIC_BYTES = 20 * 1024 * 1024
REGISTRATION_MESSAGES = {
    "Registered": "Beim SIP-Anbieter angemeldet.",
    "Unregistered": "Noch nicht beim SIP-Anbieter angemeldet.",
    "Rejected": "SIP-Anmeldung abgelehnt. Prüfe Zugangsdaten und Anbieter-Einstellungen.",
    "Stopped": "Asterisk hat die Anmeldeversuche beendet.",
    "Missing": "Asterisk meldet noch keine Registrierung für diesen Kanal.",
    "Skipped": "Das Gateway hat den Anschluss nicht für die Registrierung übernommen.",
}


class RegistrationReport(BaseModel):
    channel_id: int = Field(gt=0, le=MAX_CHANNEL_ID)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    state: Literal["Registered", "Unregistered", "Rejected", "Stopped", "Missing", "Skipped"]
    detail: str = Field(default="", max_length=250)


def account_revision(account):
    fields = ("registrar", "username", "domain", "proxy", "password_token")
    return hashlib.sha256(json.dumps([account[field] for field in fields]).encode()).hexdigest()


def hold_music_path(directory, channel_id):
    return directory / "sip-hold" / f"{channel_id}.wav"


def gateway_enabled():
    return bool(os.getenv("SAL_SIP_GATEWAY_HOST") and os.getenv("SAL_SIP_CONFIG_KEY"))


def ensure_sip_settings(db):
    db.execute("""CREATE TABLE IF NOT EXISTS channel_sip_accounts (
        channel_id INTEGER PRIMARY KEY REFERENCES channels(id) ON DELETE CASCADE,
        registrar TEXT NOT NULL, username TEXT NOT NULL, domain TEXT NOT NULL,
        proxy TEXT NOT NULL DEFAULT '', password_token TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 0,
        UNIQUE (registrar, username, domain)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS channel_phone_limits (
        channel_id INTEGER PRIMARY KEY REFERENCES channels(id) ON DELETE CASCADE,
        line_limit INTEGER NOT NULL CHECK (line_limit BETWEEN 1 AND 16)
    )""")


def phone_line_limit(db, channel_id):
    row = db.execute('SELECT line_limit FROM channel_phone_limits WHERE channel_id=?', (channel_id,)).fetchone()
    return int(row['line_limit']) if row else 16


def sip_enabled(db, channel_id):
    return bool(db.execute("""SELECT 1 FROM channel_sip_accounts s JOIN channels c ON c.id=s.channel_id
                              JOIN users u ON u.id=c.user_id
                              WHERE s.channel_id=? AND s.enabled=1 AND u.status='active'""",
                           (channel_id,)).fetchone())


def encryptor():
    key = hashlib.sha256(("sal-video-sip:" + os.environ["SAL_VIDEO_SESSION_SECRET"]).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def host_field(value, *, optional=False):
    value = value.strip().lower()
    if not value and optional:
        return ""
    if not re.fullmatch(HOST_PATTERN, value) or (":" in value and not 1 <= int(value.rsplit(":", 1)[1]) <= 65535):
        raise HTTPException(422, "Bitte einen gültigen SIP-Hostnamen und optional einen Port eingeben.")
    return value


def install_sip_settings(app, database, current, page, prefix, data_dir):
    gateway_snapshot = (0, {})

    def require_gateway(request):
        key = os.getenv("SAL_SIP_CONFIG_KEY", "")
        if not gateway_enabled() or not hmac.compare_digest(request.headers.get("authorization", "").encode(),
                                                             ("Bearer " + key).encode()):
            raise HTTPException(403)

    def owner(request, db, channel_id):
        user = current(request)
        channel = db.execute("SELECT id,title,user_id FROM channels WHERE id=?", (channel_id,)).fetchone()
        if (not user or not channel or int(channel["user_id"]) != int(user["id"])
                or request.session.get("impersonator_id")):
            raise HTTPException(404)
        return user, channel

    @app.get("/channels/{channel_id}/sip")
    def sip_settings(channel_id: int, request: Request, saved: int = 0, music_saved: int = 0):
        with database() as db:
            user, channel = owner(request, db, channel_id)
            account = db.execute("SELECT registrar,username,domain,proxy,enabled FROM channel_sip_accounts WHERE channel_id=?",
                                 (channel_id,)).fetchone()
            name_row = db.execute("SELECT value FROM video_settings WHERE key=?", (f"sip_hold_name_{channel_id}",)).fetchone()
        embedded = request.query_params.get("panel") == "1"
        suffix = "?panel=1" if embedded else ""
        values = {key: escape(account[key], quote=True) if account else "" for key in ("registrar", "username", "domain", "proxy")}
        status = '<p role="status">SIP-Einstellungen gespeichert.</p>' if saved else ""
        if not gateway_enabled():
            status += '<p role="status">Das SIP-Gateway dieses Servers ist noch nicht aktiviert.</p>'
        checked = "checked" if not account or account["enabled"] else ""
        password_hint = "Leer lassen, um das gespeicherte Passwort zu behalten" if account else "SIP-Passwort"
        music_status = "Standard-Wartemusik aktiv."
        if hold_music_path(data_dir, channel_id).is_file():
            name = escape(name_row["value"]) if name_row else "Eigene Wartemusik (WAV)"
            music_status = f'Aktiv: <strong>{name}</strong><audio controls preload="none" src="{prefix}/channels/{channel_id}/sip/music"></audio>'
        if music_saved:
            music_status += " Gespeichert für neue Anrufe."
        body = f"""<section class="card">
          <h2>{escape(channel["title"])}</h2>{status}
          <p>Trage die Zugangsdaten eines eigenen SIP-Endgeräts ein. Die Rufnummer ordnest du diesem Endgerät bei deinem Anbieter zu.</p>
          <form method="post" action="{prefix}/channels/{channel_id}/sip{suffix}">
            <label>SIP-Registrar<input name="registrar" required maxlength="250" value="{values['registrar']}"></label>
            <label>SIP-Benutzername<input name="username" required maxlength="120" value="{values['username']}" autocomplete="off"></label>
            <label>SIP-Passwort<input type="password" name="password" maxlength="256" placeholder="{password_hint}" autocomplete="new-password"></label>
            <label>SIP-Domain (optional)<input name="domain" maxlength="250" value="{values['domain']}"></label>
            <label>SIP-Proxy (optional)<input name="proxy" maxlength="250" value="{values['proxy']}"></label>
            <label><input type="checkbox" name="enabled" value="true" {checked}> Anschluss aktivieren</label>
            <button type="submit">Speichern</button>
          </form>
          <h3>SIP-Verbindung testen</h3>
          <p>Der Test prüft die gespeicherten Zugangsdaten beim Anbieter. Speichere Änderungen zuerst.</p>
          <button type="button" id="sip-test" data-url="{prefix}/channels/{channel_id}/sip/test">Verbindung testen</button>
          <pre id="sip-test-output" role="status" style="white-space:pre-wrap;min-height:3em"></pre>
          <h3>Wartemusik</h3>
          <p role="status">{music_status}</p>
          <form method="post" enctype="multipart/form-data" action="{prefix}/channels/{channel_id}/sip/music{suffix}">
            <label>WAV oder MP3 (max. 20 MB, bis zu 10 Minuten, wird wiederholt)
              <input type="file" name="music" accept=".wav,.mp3,audio/wav,audio/mpeg" required>
            </label>
            <button type="submit">Wartemusik hochladen</button>
          </form>
          <p><a href="{prefix}/channels/manage">Kanäle verwalten</a> · <a href="{prefix}/studio/live">Live-Studio</a></p>
        </section>""" + r"""<script>
        (() => {
          const button = document.getElementById('sip-test');
          const output = document.getElementById('sip-test-output');
          button.onclick = async () => {
            button.disabled = true;
            output.textContent = 'SIP-Registrierung wird geprüft …';
            try {
              const response = await fetch(button.dataset.url, {cache: 'no-store'});
              if (!response.ok) throw new Error('HTTP ' + response.status);
              const result = await response.json();
              output.textContent = result.lines.join('\n');
            } catch (error) {
              output.textContent = 'Test konnte nicht ausgeführt werden: ' + error.message;
            } finally {
              button.disabled = false;
            }
          };
        })();
        </script>"""
        if embedded:
            request.state.sip_panel = True
            return HTMLResponse('<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                '<style>body{font:1rem system-ui;color:#eee;background:#191a20;margin:12px}label,audio{display:block;margin:.7em 0}input:not([type=checkbox]){width:100%;box-sizing:border-box}input,button{padding:.5em}section>p:last-child{display:none}</style>'
                + body + '</html>', headers={"Cache-Control":"private, no-store"})
        response = page("SIP-Anschluss", body, user["username"])
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.post("/channels/{channel_id}/sip")
    def save_sip(channel_id: int, request: Request, registrar: str = Form(..., max_length=250),
                 username: str = Form(..., max_length=120), password: str = Form("", max_length=256),
                 domain: str = Form("", max_length=250), proxy: str = Form("", max_length=250),
                 enabled: bool = Form(False)):
        if not 0 < channel_id <= MAX_CHANNEL_ID:
            raise HTTPException(422)
        registrar = host_field(registrar)
        if registrar.endswith(":5060"):
            registrar = registrar[:-5]
        username = username.strip()
        domain = host_field(domain, optional=True) or registrar.split(":")[0]
        proxy = host_field(proxy, optional=True)
        if not re.fullmatch(USER_PATTERN, username):
            raise HTTPException(422, "Bitte den SIP-Endgeräte-Benutzernamen eingeben, nicht die vollständige SIP-Adresse.")
        if password and (not re.fullmatch(PASSWORD_PATTERN, password) or password != password.strip()):
            raise HTTPException(422, "Das SIP-Passwort darf keine Zeilenumbrüche, Steuerzeichen oder Leerzeichen am Rand enthalten.")
        with database() as db:
            owner(request, db, channel_id)
            old = db.execute("SELECT * FROM channel_sip_accounts WHERE channel_id=?", (channel_id,)).fetchone()
            if password:
                token = encryptor().encrypt(password.encode()).decode()
            elif old and old["registrar"] == registrar and old["username"] == username and old["domain"] == domain:
                token = old["password_token"]
            else:
                raise HTTPException(422, "Bitte das SIP-Passwort eingeben.")
            if db.execute("""SELECT 1 FROM channel_sip_accounts WHERE registrar=? AND username=? AND domain=?
                             AND channel_id<>?""", (registrar, username, domain, channel_id)).fetchone():
                raise HTTPException(409, "Dieser SIP-Endgerätezugang ist bereits einem anderen Kanal zugeordnet.")
            db.execute("""INSERT INTO channel_sip_accounts(channel_id,registrar,username,domain,proxy,password_token,enabled)
                          VALUES (?,?,?,?,?,?,?) ON CONFLICT(channel_id) DO UPDATE SET
                          registrar=excluded.registrar,username=excluded.username,domain=excluded.domain,
                          proxy=excluded.proxy,password_token=excluded.password_token,enabled=excluded.enabled""",
                       (channel_id, registrar, username, domain, proxy, token, int(enabled)))
        panel = "&panel=1" if request.query_params.get("panel") == "1" else ""
        return RedirectResponse(f"{prefix}/channels/{channel_id}/sip?saved=1{panel}", status_code=303)

    @app.get("/channels/{channel_id}/sip/test")
    def test_sip(channel_id: int, request: Request):
        with database() as db:
            owner(request, db, channel_id)
            account = db.execute("SELECT * FROM channel_sip_accounts WHERE channel_id=?", (channel_id,)).fetchone()
            enabled = sip_enabled(db, channel_id)
        reported_at, reports = gateway_snapshot
        report = reports.get(channel_id)
        if not gateway_enabled():
            lines = ["Das SIP-Gateway ist auf diesem Server nicht aktiviert."]
        elif not account or not enabled:
            lines = ["Speichere zuerst einen aktivierten SIP-Anschluss für diesen Kanal."]
        elif time.monotonic() - reported_at > 45:
            lines = ["Kein aktueller Status vom SIP-Gateway.", "Prüfe, ob das Gateway läuft und aktualisiert ist."]
        elif not report or report.revision != account_revision(account):
            lines = ["Für diese Einstellungen liegt noch kein Gateway-Ergebnis vor.",
                     "Warte kurz auf den SIP-Abgleich und starte den Test erneut."]
        else:
            lines = [f"Asterisk: {report.state}", REGISTRATION_MESSAGES[report.state]]
            if report.detail:
                lines.append(report.detail)
        return JSONResponse({"lines": lines}, headers={"Cache-Control": "private, no-store"})

    @app.get("/channels/{channel_id}/sip/music")
    def preview_music(channel_id: int, request: Request):
        with database() as db:
            owner(request, db, channel_id)
        path = hold_music_path(data_dir, channel_id)
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "private, no-store"})

    @app.post("/channels/{channel_id}/sip/music")
    def upload_sip_music(channel_id: int, request: Request, music: UploadFile = File(...)):
        with database() as db:
            owner(request, db, channel_id)
        source_format = Path(music.filename or "").suffix.lower().removeprefix(".")
        if source_format not in {"mp3", "wav"}:
            raise HTTPException(422, "Bitte eine WAV- oder MP3-Datei hochladen.")
        if music.size is not None and music.size > MAX_MUSIC_BYTES:
            raise HTTPException(413, "Die Datei darf maximal 20 MB groß sein.")
        target = hold_music_path(data_dir, channel_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
            source = Path(scratch) / "upload"
            converted = Path(scratch) / "hold.wav"
            with source.open("wb") as stream:
                shutil.copyfileobj(music.file, stream)
            if source.stat().st_size > MAX_MUSIC_BYTES:
                raise HTTPException(413, "Die Datei darf maximal 20 MB groß sein.")
            try:
                subprocess.run([
                    "ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
                    "-f", source_format, "-i", str(source), "-map", "0:a:0", "-t", "600",
                    "-ac", "1", "-ar", "8000", "-c:a", "pcm_s16le", str(converted),
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True)
                with wave.open(str(converted), "rb") as audio:
                    if not audio.getnframes():
                        raise wave.Error("Empty audio")
            except FileNotFoundError as error:
                raise HTTPException(503, "Audiokonvertierung ist auf dem Server nicht verfügbar.") from error
            except (subprocess.SubprocessError, wave.Error, EOFError) as error:
                raise HTTPException(422, "Die Audiodatei konnte nicht verarbeitet werden.") from error
            converted.replace(target)
        with database() as db:
            name = (music.filename or "Wartemusik").replace(chr(92), "/").split("/")[-1][:240]
            db.execute("INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (f"sip_hold_name_{channel_id}", name))
        panel = "&panel=1" if request.query_params.get("panel") == "1" else ""
        return RedirectResponse(f"{prefix}/channels/{channel_id}/sip?music_saved=1{panel}", status_code=303)

    @app.post("/internal/sip/gateway-status", status_code=204)
    async def sip_gateway_status(request: Request, reports: list[RegistrationReport]):
        nonlocal gateway_snapshot
        require_gateway(request)
        gateway_snapshot = (time.monotonic(), {report.channel_id: report for report in reports})

    @app.get("/internal/sip/gateway-accounts")
    def sip_gateway_accounts(request: Request):
        require_gateway(request)
        with database() as db:
            rows = db.execute("""SELECT s.* FROM channel_sip_accounts s JOIN channels c ON c.id=s.channel_id
                                 JOIN users u ON u.id=c.user_id WHERE s.enabled=1 AND u.status='active'
                                 ORDER BY s.channel_id""").fetchall()
        box = encryptor()
        accounts = []
        for row in rows:
            try:
                password = box.decrypt(row["password_token"].encode()).decode()
            except InvalidToken:
                continue
            accounts.append({key: row[key] for key in ("channel_id", "registrar", "username", "domain", "proxy")}
                            | {"password": password, "revision": account_revision(row)})
        return JSONResponse(accounts, headers={"Cache-Control": "private, no-store"})
