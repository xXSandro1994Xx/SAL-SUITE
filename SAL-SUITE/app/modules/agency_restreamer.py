import json
import os
import re
import secrets
from html import escape
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fastapi import Depends, Form, HTTPException, Request as IncomingRequest
from fastapi.responses import RedirectResponse, Response


PROCESS_PREFIX = "sal-agency-"
PROCESS_ID = re.compile(r"sal-agency-[a-f0-9]{24}")
PROCESS_STATES = {
    "failed": "Übertragung unterbrochen",
    "finished": "Beendet",
    "finished_error": "Übertragung unterbrochen",
    "killed": "Beendet",
    "running": "Überträgt",
    "starting": "Verbindet",
    "pending": "Wartet auf Verbindung",
}
SETUP_MESSAGE = "Der Streaming-Dienst ist noch nicht eingerichtet."
OBS_FRAME = """
<style>
#agency-obs-surface{display:grid;grid-template-rows:auto minmax(0,1fr);height:clamp(420px,72vh,900px);overflow:hidden;border:1px solid #cbd5e1;border-radius:8px;background:#0f172a}
#agency-obs-surface:fullscreen{width:100%;height:100%;border:0;border-radius:0}
.agency-obs-toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:10px;padding:8px 12px;background:#f8fafc;border-bottom:1px solid #cbd5e1}
.agency-obs-toolbar strong{margin-right:auto}
.agency-obs-toolbar button[hidden]{display:none}
#agency-obs-surface iframe{display:block;width:100%;height:100%;aspect-ratio:auto;border:0}
</style>
<section aria-label="OBS Studio">
  <div id="agency-obs-surface">
    <div class="agency-obs-toolbar">
      <strong>OBS Studio</strong>
      <a href="/studio-obs/" target="_blank" rel="noopener">OBS separat öffnen</a>
      <button id="agency-obs-fullscreen" type="button" aria-controls="agency-obs-surface" aria-pressed="false" hidden>Vollbild</button>
      <span id="agency-obs-status" role="status"></span>
    </div>
    <iframe src="/studio-obs/" title="OBS Studio – Regie"
            allow="fullscreen; autoplay; clipboard-read; clipboard-write" allowfullscreen></iframe>
  </div>
</section>
<script>
(() => {
  const surface = document.getElementById("agency-obs-surface");
  const button = document.getElementById("agency-obs-fullscreen");
  const status = document.getElementById("agency-obs-status");
  if (!surface.requestFullscreen || !document.fullscreenEnabled) return;
  button.hidden = false;
  function syncButton() {
    const fullscreen = document.fullscreenElement === surface;
    button.textContent = fullscreen ? "Vollbild beenden" : "Vollbild";
    button.setAttribute("aria-pressed", String(fullscreen));
  }
  document.addEventListener("fullscreenchange", syncButton);
  button.addEventListener("click", async () => {
    status.textContent = "";
    try {
      if (document.fullscreenElement === surface) await document.exitFullscreen();
      else await surface.requestFullscreen();
    } catch {
      status.textContent = "Vollbild ist gerade nicht verfügbar. OBS kann separat geöffnet werden.";
    }
  });
})();
</script>
"""


def obs_enabled():
    return os.getenv("SAL_OBS_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


class RestreamerUnavailable(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Restreamer:
    def __init__(self):
        self.url = os.environ.get("SAL_RESTREAMER_API_URL", "").strip().rstrip("/")
        self.username = os.environ.get("SAL_RESTREAMER_USERNAME", "").strip()
        self.password = os.environ.get("SAL_RESTREAMER_PASSWORD", "")
        self.source = os.environ.get("SAL_RESTREAMER_SOURCE", "http://mediamtx:8888/live/index.m3u8")
        self.opener = build_opener(NoRedirect())
        self.access_token = None

    @property
    def configured(self):
        return bool(self.url and self.username and self.password)

    def request(self, method, path, payload=None):
        if not self.configured:
            raise RestreamerUnavailable(SETUP_MESSAGE)
        if self.access_token is None:
            login = self._request("POST", "/api/login", {"username": self.username, "password": self.password})
            token = login.get("access_token") if isinstance(login, dict) else None
            if not isinstance(token, str) or not token or re.search(r"[^a-zA-Z0-9_.-]", token):
                raise RestreamerUnavailable("Der Streaming-Dienst hat die Anmeldung nicht bestätigt.")
            self.access_token = token
        return self._request(method, path, payload)

    def _request(self, method, path, payload):
        headers = {"Accept": "application/json"}
        data = None
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        try:
            request = Request(self.url + path, data=data, headers=headers, method=method)
            with self.opener.open(request, timeout=4) as response:
                body = response.read(2 * 1024 * 1024 + 1)
                if len(body) > 2 * 1024 * 1024:
                    raise RestreamerUnavailable("Die Antwort des Streaming-Dienstes ist zu groß.")
                return json.loads(body) if body else None
        except HTTPError as exc:
            if exc.code in {401, 403}:
                message = "Der Streaming-Dienst verweigert den Zugriff."
            elif exc.code == 404:
                message = "Der Streaming-Dienst hat das Ziel nicht gefunden."
            else:
                message = f"Der Streaming-Dienst hat die Anfrage nicht bestätigt (HTTP {exc.code})."
            raise RestreamerUnavailable(message) from None
        except (OSError, ValueError):
            raise RestreamerUnavailable("Der Streaming-Dienst ist momentan nicht erreichbar.") from None

    def destinations(self):
        query = urlencode({"filter": "state", "idpattern": PROCESS_PREFIX + "*"})
        processes = self.request("GET", f"/api/v3/process?{query}")
        if not isinstance(processes, list):
            raise RestreamerUnavailable("Der Streaming-Dienst hat keine gültige Zielliste geliefert.")
        return [
            process for process in processes
            if isinstance(process, dict) and PROCESS_ID.fullmatch(str(process.get("id", "")))
        ]

    def add_destination(self, name, address):
        return self.request("POST", "/api/v3/process", {
            "id": PROCESS_PREFIX + secrets.token_hex(12),
            "type": "ffmpeg",
            "reference": name,
            "options": ["-loglevel", "error"],
            "input": [{"id": "source", "address": self.source, "options": []}],
            "output": [{"id": "target", "address": address,
                        "options": ["-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-f", "flv"]}],
            "autostart": False,
            "reconnect": True,
            "reconnect_delay_seconds": 10,
            "stale_timeout_seconds": 30,
        })


def valid_destination(address):
    if not 1 <= len(address) <= 2048 or any(
        ord(char) < 33 or char.isspace() or char in "\\{}" for char in address
    ):
        return False
    try:
        parsed = urlsplit(address)
        port = parsed.port
    except ValueError:
        return False
    return (parsed.scheme in {"rtmp", "rtmps"} and bool(parsed.hostname) and
            (port is None or port > 0) and bool(parsed.path.strip("/")) and
            not parsed.fragment and not parsed.username and not parsed.password)


def destination_card(process, controls):
    state = process.get("state") or {}
    execution = state.get("exec")
    started = state.get("order") == "start"
    status = PROCESS_STATES.get(execution, "Verbindet" if started else "Gestoppt")
    name = escape(str(process.get("reference") or "Streaming-Ziel"))
    bitrate = (state.get("progress") or {}).get("bitrate_kbit")
    rate_text = f" · {bitrate:.0f} kbit/s" if execution == "running" and isinstance(bitrate, (float, int)) and bitrate > 0 else ""
    html = f'<article class="card"><h3>{name}</h3><p>{status}{rate_text}</p>'
    if controls:
        primary = '<button name="command" value="stop">Stoppen</button>' if started else (
            '<button name="command" value="start">Starten</button>'
            '<button class="btn-secondary" name="command" value="remove">Entfernen</button>'
        )
        html += f'<form method="post" action="/agency/studio/destinations/{process["id"]}/command">{primary}</form>'
    return html + "</article>"


def install_restreamer(app, get_db, account, admin, portal_page, current_user):
    def updated(note):
        return RedirectResponse("/agency/studio?" + urlencode({"notice": note}), status_code=303)

    @app.get("/agency/studio/obs-access", include_in_schema=False)
    def obs_access(request: IncomingRequest, db=Depends(get_db)):
        headers = {"Cache-Control": "no-store"}
        if not obs_enabled():
            return Response(status_code=403, headers=headers)
        user = current_user(request, db)
        if user is None:
            return Response(status_code=401, headers=headers)
        return Response(status_code=204 if user.role == "admin" else 403, headers=headers)

    @app.get("/agency/studio")
    def restreamer_studio(notice: str = "", db=Depends(get_db), user=Depends(account)):
        body = OBS_FRAME if obs_enabled() and user.role == "admin" else ""
        if not body and user.role == "admin":
            body = '<p>OBS Studio kann über SAL_OBS_ENABLED für dieses Portal aktiviert werden.</p>'
        body += """
            <p><a href="/agency/live">Streamvorschau und OBS-Zugang</a> · <a href="/agency/radio">SAL Radio</a></p>
            <section><h2>Live-Übertragungsziele</h2>
        """
        service = Restreamer()
        try:
            destinations = service.destinations()
        except RestreamerUnavailable as exc:
            body += f'<p role="status">{escape(str(exc))}</p>'
        else:
            if not destinations:
                body += "<p>Es sind noch keine Übertragungsziele angelegt.</p>"
            for process in destinations:
                body += destination_card(process, user.role == "admin")
            if user.role == "admin":
                body += """
                    <h3>Übertragungsziel hinzufügen</h3>
                    <p>Gib die vollständige RTMP- oder RTMPS-Adresse einschließlich Streamschlüssel an.</p>
                    <form method="post" action="/agency/studio/destinations">
                        <label>Name des Ziels<input name="name" maxlength="100" required></label>
                        <label>Zieladresse mit Streamschlüssel
                            <input type="password" name="address" maxlength="2048" autocomplete="off" required>
                        </label>
                        <button>Ziel hinzufügen</button>
                    </form>
                """
            body += '<p><a href="/agency/studio">Status aktualisieren</a></p>'
        return portal_page(db, user, "studio", "Live Studio", body + "</section>", notice)

    @app.post("/agency/studio/destinations")
    def restreamer_create(name: str = Form(min_length=1, max_length=100),
                          address: str = Form(...), user=Depends(admin)):
        name, address = name.strip(), address.strip()
        if not name or not valid_destination(address):
            return updated("Gib einen Namen und eine gültige RTMP- oder RTMPS-Zieladresse an.")
        try:
            Restreamer().add_destination(name, address)
        except RestreamerUnavailable as exc:
            return updated(str(exc))
        return updated("Übertragungsziel hinzugefügt.")

    @app.post("/agency/studio/destinations/{process_id}/command")
    def restreamer_command(process_id: str, command: str = Form(...), user=Depends(admin)):
        if not PROCESS_ID.fullmatch(process_id):
            raise HTTPException(404)
        if command not in {"start", "stop", "remove"}:
            raise HTTPException(400)
        service = Restreamer()
        path = f"/api/v3/process/{process_id}"
        try:
            if command == "remove":
                service.request("DELETE", path)
            else:
                service.request("PUT", path + "/command", {"command": command})
        except RestreamerUnavailable as exc:
            return updated(str(exc))
        notice = {"start": "Start angefordert.", "stop": "Stopp angefordert.", "remove": "Übertragungsziel entfernt."}
        return updated(notice[command])
