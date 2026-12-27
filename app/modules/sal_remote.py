"""SAL Remote – Integrierte Fernwartung (wie Remotely) mit SSO, Live-Chat, Dateiübertragung, Konsole & /RDP/ + example.local."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape as e
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, Form, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

_DEVICE_KEY_PREFIX = "salrem_"
_CLIENT_SSO_TTL = 600  # 10 minutes
_STANDALONE_RENDERER: Callable[..., Any] | None = None


def rdp_origin() -> str:
    pub = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/")
    default_url = (pub + "/RDP") if pub else "https://sal-suite/RDP"
    raw = (os.getenv("SAL_RDP_URL") or default_url).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return raw
    return default_url


def rdp_backup_url() -> str:
    pub = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/")
    default_url = (pub + "/RDP") if pub else "https://sal-suite/RDP"
    raw = (os.getenv("SAL_RDP_BACKUP_URL") or default_url).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return raw
    return default_url


def rdp_hostname() -> str:
    return (urllib.parse.urlsplit(rdp_origin()).hostname or "").lower().rstrip(".")


def is_rdp_host(request: Request) -> bool:
    from modules.sal_sso_portal import request_hostname

    target = rdp_hostname()
    if not target:
        return False
    return request_hostname(request) == target


def render_rdp_standalone(request: Request, db, notice: str = ""):
    if _STANDALONE_RENDERER is None:
        raise HTTPException(503, "SAL Remote ist nicht initialisiert.")
    return _STANDALONE_RENDERER(request, db, notice=notice)


@dataclass
class RemoteSession:
    code: str
    agent_ws: WebSocket
    hostname: str = "Unbekanntes Gerät"
    os_name: str = ""
    client_user: str = ""
    sso_user: str = ""
    client_version: str = ""
    remote_ip: str = ""
    monitors: list[dict[str, Any]] = field(default_factory=list)
    system_info: dict[str, Any] = field(default_factory=dict)
    owner_id: int | None = None
    device_id: str = ""
    device_name: str = ""
    unattended: bool = False
    control_allowed: bool = True
    shell_allowed: bool = False
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    last_seen: float = field(default_factory=time.time)
    viewers: list[dict[str, Any]] = field(default_factory=list)
    chat_history: list[dict[str, Any]] = field(default_factory=list)

    def public_summary(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "code_formatted": f"{self.code[:3]} {self.code[3:6]} {self.code[6:]}",
            "hostname": self.hostname,
            "os": self.os_name,
            "client_user": self.client_user,
            "sso_user": self.sso_user,
            "client_version": self.client_version,
            "remote_ip": self.remote_ip,
            "monitors": self.monitors,
            "system_info": self.system_info,
            "device_id": self.device_id,
            "device_name": self.device_name or self.hostname,
            "unattended": self.unattended,
            "control_allowed": self.control_allowed,
            "shell_allowed": self.shell_allowed,
            "connected_at": self.connected_at,
            "viewers_count": len(self.viewers),
            "chat_count": len(self.chat_history),
        }


class RemoteHub:
    """In-memory WebSocket relay between remote agents (Windows/Linux) and browser supporters."""

    def __init__(self) -> None:
        self.sessions: dict[str, RemoteSession] = {}
        self.client_sso_flows: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    def _new_code(self) -> str:
        for _ in range(50):
            code = "".join(str(secrets.randbelow(10)) for _ in range(9))
            if code not in self.sessions and not code.startswith("0"):
                return code
        return str(int(time.time()))[-9:]

    def _prune_sso_flows(self) -> None:
        now = time.time()
        expired = [k for k, v in self.client_sso_flows.items() if now - float(v.get("created_at", 0)) > _CLIENT_SSO_TTL]
        for k in expired:
            self.client_sso_flows.pop(k, None)

    def create_client_sso_flow(self, hostname: str, os_name: str, client_user: str) -> dict[str, Any]:
        self._prune_sso_flows()
        auth_id = secrets.token_urlsafe(18)
        poll_token = secrets.token_urlsafe(24)
        user_code = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        flow = {
            "auth_id": auth_id,
            "poll_token": poll_token,
            "user_code": user_code,
            "hostname": (hostname or "PC")[:120],
            "os": (os_name or "")[:120],
            "client_user": (client_user or "")[:120],
            "status": "pending",
            "created_at": time.time(),
            "result": None,
        }
        self.client_sso_flows[auth_id] = flow
        return flow

    def get_client_sso_by_code(self, user_code: str) -> dict[str, Any] | None:
        self._prune_sso_flows()
        clean = (user_code or "").strip().upper()
        for flow in self.client_sso_flows.values():
            if hmac.compare_digest(str(flow.get("user_code", "")), clean):
                return flow
        return None

    def get_client_sso(self, auth_id: str) -> dict[str, Any] | None:
        self._prune_sso_flows()
        return self.client_sso_flows.get(auth_id)

    async def register_agent(
        self,
        ws: WebSocket,
        hello: dict[str, Any],
        remote_ip: str,
        device_info: dict | None = None,
    ) -> RemoteSession:
        async with self._lock:
            code = self._new_code()
            sess = RemoteSession(
                code=code,
                agent_ws=ws,
                hostname=str(hello.get("hostname") or "PC")[:120],
                os_name=str(hello.get("os") or "")[:120],
                client_user=str(hello.get("user") or "")[:120],
                sso_user=str(device_info.get("owner_name") or hello.get("sso_user") or "")[:120] if device_info else "",
                client_version=str(hello.get("version") or "1.0")[:32],
                remote_ip=remote_ip,
                monitors=hello.get("monitors") if isinstance(hello.get("monitors"), list) else [],
                system_info=hello.get("system_info") if isinstance(hello.get("system_info"), dict) else {},
                owner_id=device_info.get("owner_id") if device_info else None,
                device_id=str(device_info.get("id") or "") if device_info else "",
                device_name=str(device_info.get("name") or "") if device_info else "",
                unattended=bool(device_info),
                control_allowed=bool(hello.get("control_allowed", True)),
                shell_allowed=bool(hello.get("shell_allowed", bool(device_info))),
            )
            if sess.device_id:
                for old_code, old_sess in list(self.sessions.items()):
                    if old_sess.device_id == sess.device_id:
                        self.sessions.pop(old_code, None)
            self.sessions[code] = sess
            return sess

    async def unregister_agent(self, code: str) -> None:
        async with self._lock:
            sess = self.sessions.pop(code, None)
        if not sess:
            return
        for viewer in list(sess.viewers):
            try:
                await viewer["ws"].send_json(
                    {"type": "agent_disconnected", "message": "Das entfernte Gerät hat die Verbindung getrennt."}
                )
                await viewer["ws"].close()
            except Exception:
                pass

    def get(self, code: str) -> RemoteSession | None:
        clean = re.sub(r"\D+", "", str(code or ""))
        return self.sessions.get(clean)

    async def broadcast_to_viewers_json(self, sess: RemoteSession, payload: dict[str, Any]) -> None:
        dead = []
        for viewer in list(sess.viewers):
            try:
                await viewer["ws"].send_json(payload)
            except Exception:
                dead.append(viewer)
        for d in dead:
            if d in sess.viewers:
                sess.viewers.remove(d)

    async def broadcast_to_viewers_bytes(self, sess: RemoteSession, data: bytes) -> None:
        dead = []
        for viewer in list(sess.viewers):
            try:
                await viewer["ws"].send_bytes(data)
            except Exception:
                dead.append(viewer)
        for d in dead:
            if d in sess.viewers:
                sess.viewers.remove(d)


_HUB = RemoteHub()


def install_sal_remote(
    app,
    get_db,
    account,
    portal_page,
    uploads_dir,
    User,
):
    """Install SAL Remote (Fernwartung + SSO + Live-Chat + Konsole + Dateiübertragung + /RDP/ & example.local)."""
    global _STANDALONE_RENDERER

    def _optional_user(request: Request, db):
        try:
            return account(request, db)
        except HTTPException:
            return None

    def _devices_file(user_id: int) -> Path:
        directory = Path(uploads_dir) / "private-cloud" / str(user_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory / ".remote-devices.json"

    def _load_devices(user_id: int) -> list[dict]:
        path = _devices_file(user_id)
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("devices", []) if isinstance(data, dict) else []
            return [item for item in items if isinstance(item, dict) and item.get("id")]
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []

    def _save_devices(user_id: int, devices: list[dict]) -> None:
        path = _devices_file(user_id)
        raw = json.dumps({"devices": devices[:100]}, ensure_ascii=False, separators=(",", ":"))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(raw, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(path)

    def _user_display_name(user) -> str:
        return (
            getattr(user, "display_name", "")
            or getattr(user, "name", "")
            or getattr(user, "username", "")
            or f"Supporter #{getattr(user, 'id', 0)}"
        ).strip()

    def _create_device(user_id: int, name: str, owner_name: str = "") -> tuple[str, dict]:
        raw_key = f"{_DEVICE_KEY_PREFIX}{user_id}_{secrets.token_urlsafe(24)}"
        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        rec = {
            "id": secrets.token_hex(6),
            "owner_id": int(user_id),
            "owner_name": (owner_name or "")[:100],
            "name": (name or "Fernwartungs-PC").strip()[:100] or "Fernwartungs-PC",
            "key_hash": digest,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_os": "",
            "last_hostname": "",
            "last_seen": "",
        }
        devices = _load_devices(user_id)
        devices.insert(0, rec)
        _save_devices(user_id, devices)
        return raw_key, rec

    def _verify_device_key(raw_key: str) -> dict | None:
        if not raw_key or not raw_key.startswith(_DEVICE_KEY_PREFIX):
            return None
        rest = raw_key[len(_DEVICE_KEY_PREFIX):]
        uid_str, sep, secret_part = rest.partition("_")
        if not sep or not uid_str.isdigit() or len(secret_part) < 16:
            return None
        uid = int(uid_str)
        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        devices = _load_devices(uid)
        for dev in devices:
            if hmac.compare_digest(str(dev.get("key_hash", "")), digest):
                dev["owner_id"] = uid
                return dev
        return None

    def _update_device_meta(owner_id: int, device_id: str, hostname: str, os_name: str) -> None:
        devices = _load_devices(owner_id)
        for dev in devices:
            if dev.get("id") == device_id:
                dev["last_hostname"] = hostname[:120]
                dev["last_os"] = os_name[:120]
                dev["last_seen"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _save_devices(owner_id, devices)
                break

    def _ws_user(websocket: WebSocket, db):
        try:
            return account(websocket, db)
        except HTTPException:
            return None

    def _public_server_url(request: Request) -> str:
        env_url = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/")
        return env_url or str(request.base_url).rstrip("/")

    def _client_server_urls(request: Request) -> tuple[str, list[str]]:
        primary = rdp_origin()
        backup = rdp_backup_url()
        current = _public_server_url(request)
        backups: list[str] = []
        for candidate in (backup, current):
            clean = (candidate or "").strip().rstrip("/")
            if clean and clean != primary and clean not in backups:
                backups.append(clean)
        return primary, backups

    def _sso_redirect_for(request: Request, fallback_path: str = "/RDP/") -> RedirectResponse:
        from modules.sal_sso_portal import sso_login_redirect_url

        if is_rdp_host(request):
            target = rdp_origin() + (request.url.path or "/")
            if request.url.query:
                target += "?" + request.url.query
        else:
            target = request.url.path or fallback_path
            if request.url.query:
                target += "?" + request.url.query
        return RedirectResponse(sso_login_redirect_url(target, request), status_code=303)

    def _find_windows_exe() -> Path | None:
        app_root = Path(__file__).resolve().parent.parent
        candidates = [
            app_root / "app-downloads" / "SAL-Remote.exe",
            app_root.parent / "app-downloads" / "SAL-Remote.exe",
            app_root / "remote-clients" / "SAL-Remote.exe",
            app_root / "remote-clients" / "dist" / "SAL-Remote.exe",
        ]
        for cand in candidates:
            if cand.is_file():
                return cand
        return None

    def _find_android_apk() -> Path | None:
        app_root = Path(__file__).resolve().parent.parent
        candidates = [
            app_root / "app-downloads" / "SAL-Remote.apk",
            app_root.parent / "app-downloads" / "SAL-Remote.apk",
            app_root / "remote-clients" / "android-app" / "SAL-Remote.apk",
        ]
        for cand in candidates:
            if cand.is_file():
                return cand
        return None

    def _build_client_zip(platform: str, request: Request, device_key: str = "") -> tuple[bytes, str]:
        platform = platform.lower().strip()
        if platform not in ("windows", "linux"):
            raise HTTPException(404, "Unbekannte Plattform (nur windows oder linux).")

        clients_dir = Path(__file__).resolve().parent.parent / "remote-clients"
        agent_file = clients_dir / "sal_remote_agent.py"
        if not agent_file.is_file():
            raise HTTPException(404, "Remote-Client-Dateien nicht gefunden.")

        primary_url, backup_urls = _client_server_urls(request)
        config_json = json.dumps(
            {
                "server_url": primary_url,
                "backup_urls": backup_urls,
                "device_key": device_key.strip(),
                "fps": 12,
                "quality": 65,
                "max_width": 1600,
                "allow_shell": bool(device_key.strip()),
            },
            ensure_ascii=False,
            indent=2,
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(agent_file, arcname="sal_remote_agent.py")
            zf.writestr("config.json", config_json)
            for optional_name in ("requirements.txt", "README.md"):
                p = clients_dir / optional_name
                if p.is_file():
                    zf.write(p, arcname=optional_name)

            if platform == "windows":
                exe_path = _find_windows_exe()
                if exe_path is not None:
                    zf.write(exe_path, arcname="SAL-Remote.exe")
                for fname in ("Start-SAL-Remote.bat", "Build-EXE.bat"):
                    p = clients_dir / fname
                    if p.is_file():
                        zf.write(p, arcname=fname)
                dl_name = "SAL-Remote-Windows.zip"
            else:
                for fname in ("start-sal-remote.sh", "install-systemd-service.sh"):
                    p = clients_dir / fname
                    if p.is_file():
                        info = zipfile.ZipInfo(fname)
                        info.external_attr = 0o755 << 16
                        zf.writestr(info, p.read_bytes())
                dl_name = "SAL-Remote-Linux.zip"

        return buf.getvalue(), dl_name

    # ------------------------------------------------------------------
    # Standalone Web View (example.local & /RDP/) + Backend Embedded View
    # ------------------------------------------------------------------

    def _render_standalone_page(request: Request, db, notice: str = ""):
        user = _optional_user(request, db)
        from modules.sal_sso_portal import backend_origin, sso_login_redirect_url, sso_origin
        primary_url = rdp_origin()
        backup_url = rdp_backup_url()
        backend_url = backend_origin()
        sso_url = sso_origin()

        if not user:
            login_url = sso_login_redirect_url(f"{primary_url}/", request)
            public_page = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>SAL Remote · Support anfordern &amp; Client</title>
  <style>
    :root{{color-scheme:dark}} *{{box-sizing:border-box}}
    body{{margin:0;min-height:100vh;background:#0b1120;color:#e2e8f0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;display:flex;flex-direction:column}}
    .rdp-top{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 20px;background:#0f172a;border-bottom:1px solid #1e293b}}
    .rdp-brand{{display:flex;align-items:center;gap:10px;font-weight:800;font-size:1.05rem;color:#f8fafc;text-decoration:none;margin-right:auto}}
    .rdp-badge{{font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;background:#1d4ed8;color:#dbeafe}}
    .rdp-main{{flex:1;padding:24px 20px;max-width:1100px;width:100%;margin:0 auto}}
    .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:18px}}
    .card{{background:#0f172a;border:1px solid #1e293b;border-radius:16px;padding:22px}}
    .card h2{{margin:0 0 8px;font-size:1.25rem}}
    .muted{{color:#94a3b8;font-size:13.5px;line-height:1.55}}
    .btn{{display:inline-flex;align-items:center;gap:8px;padding:10px 16px;border-radius:10px;border:0;background:#2563eb;color:#fff;font-weight:700;font-size:13.5px;cursor:pointer;text-decoration:none}}
    .btn.sec{{background:#1e293b;border:1px solid #334155;color:#e2e8f0}}
    input,textarea{{width:100%;padding:10px 12px;border-radius:10px;border:1px solid #334155;background:#020617;color:#f8fafc;font:inherit;margin-bottom:10px}}
    .id-box{{margin-top:14px;padding:14px;border-radius:12px;background:#052e16;border:1px solid #22c55e;color:#dcfce7;text-align:center}}
    .id-code{{font-family:ui-monospace,Consolas,monospace;font-size:1.8rem;font-weight:800;letter-spacing:.14em;color:#4ade80;margin:6px 0}}
  </style>
</head>
<body>
  <header class="rdp-top">
    <a class="rdp-brand" href="/"><span>🖥️ SAL Remote</span><span class="rdp-badge">Ohne Login · Support</span></a>
    <a class="btn" href="{e(login_url)}">🔐 Mit SAL Konto anmelden (Kontakte, Chat &amp; Geräte)</a>
  </header>
  <main class="rdp-main">
    <div class="grid">
      <section class="card">
        <h2>🆘 Support mit ID anfordern (ohne Login)</h2>
        <p class="muted">Fordere sofort eine 9-stellige Support-ID an, ohne dich anzumelden. Gib die ID deinem Supporter durch oder starte direkt den SAL Remote Client.</p>
        <form id="pubSupForm">
          <input id="pubName" maxlength="80" placeholder="Dein Name / Firma (z. B. Max Mustermann)" required>
          <textarea id="pubMsg" rows="3" maxlength="500" placeholder="Kurze Beschreibung deines Anliegens (optional)"></textarea>
          <button type="submit" class="btn">🎫 Support-ID anfordern</button>
        </form>
        <div id="pubIdBox" class="id-box" hidden>
          <div>Deine Support-ID:</div>
          <div id="pubIdCode" class="id-code">--- --- ---</div>
          <div style="font-size:12.5px">Teile diese ID deinem Supporter mit und starte den SAL Remote Client für die Bildschirmfreigabe.</div>
        </div>
      </section>
      <section class="card">
        <h2>⬇️ SAL Remote Client herunterladen</h2>
        <p class="muted">Kein Login nötig für Spontan-Support! Starte die Datei und gib die angezeigte 9-stellige ID weiter — oder melde dich im Client per <strong>SAL SSO</strong> an.</p>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin:16px 0">
          <a class="btn" href="/RDP/download-public/windows">🪟 SAL-Remote.exe (Windows)</a>
          <a class="btn sec" href="/RDP/download-public/android">📱 Android App (APK)</a>
          <a class="btn sec" href="/RDP/download-public/linux">🐧 Linux Client (.zip)</a>
        </div>
        <p class="muted" style="font-size:12.5px">Server: <code>{e(primary_url)}</code><br>Backup: <code>{e(backup_url)}</code></p>
        <hr style="border:0;border-top:1px solid #1e293b;margin:16px 0">
        <p class="muted" style="margin:0 0 10px">Du bist Supporter oder möchtest deine eigenen Geräte, Fremdgeräte, Kontakte &amp; Chat verwalten?</p>
        <a class="btn sec" href="{e(login_url)}">🔐 Jetzt per SAL SSO anmelden →</a>
      </section>
    </div>
  </main>
  <script>
  document.getElementById('pubSupForm').onsubmit = async (ev) => {{
    ev.preventDefault();
    const res = await fetch('/RDP/api/public/support-request', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ name: document.getElementById('pubName').value.trim(), message: document.getElementById('pubMsg').value.trim() }})
    }});
    const d = await res.json().catch(() => ({{}}));
    if (!res.ok) {{ alert(d.detail || 'Anfrage fehlgeschlagen.'); return; }}
    document.getElementById('pubIdCode').textContent = d.code_formatted || d.code;
    document.getElementById('pubIdBox').hidden = false;
  }};
  </script>
</body>
</html>"""
            return HTMLResponse(public_page, headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"})

        supporter_name = _user_display_name(user)
        notice_html = f'<div class="rdp-notice">{e(notice)}</div>' if notice else ""
        page = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>SAL Remote · Fernwartung</title>
  <style>
    :root{{color-scheme:dark}}
    *{{box-sizing:border-box}}
    body{{margin:0;min-height:100vh;background:#0b1120;color:#e2e8f0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;display:flex;flex-direction:column}}
    .rdp-top{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 20px;background:#0f172a;border-bottom:1px solid #1e293b}}
    .rdp-brand{{display:flex;align-items:center;gap:10px;font-weight:800;font-size:1.05rem;color:#f8fafc;text-decoration:none;margin-right:auto}}
    .rdp-badge{{font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;background:#1d4ed8;color:#dbeafe}}
    .rdp-links{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
    .rdp-links a{{color:#cbd5e1;text-decoration:none;font-size:13px;padding:6px 10px;border-radius:8px;border:1px solid #334155;background:#1e293b}}
    .rdp-links a:hover{{background:#334155;color:#fff}}
    .rdp-user{{font-size:13px;color:#93c5fd;font-weight:600;padding:0 6px}}
    .rdp-main{{flex:1;padding:18px 20px;max-width:1680px;width:100%;margin:0 auto}}
    .rdp-notice{{margin-bottom:14px;padding:10px 14px;border-radius:10px;background:#172554;border:1px solid #2563eb;color:#dbeafe;font-size:13.5px}}
  </style>
</head>
<body>
  <header class="rdp-top">
    <a class="rdp-brand" href="{e('/' if is_rdp_host(request) else '/RDP/')}">
      <span>🖥️ SAL Remote</span>
      <span class="rdp-badge">RDP · SSO</span>
    </a>
    <div class="rdp-links">
      <span class="rdp-user">👤 {e(supporter_name)}</span>
      <a href="{e(backend_url)}/agency/remote" title="Im Backend öffnen">🏢 Backend</a>
      <a href="{e(sso_url)}/" title="SAL SSO Konto">🔐 SSO</a>
      <a href="{e(sso_url)}/sso/logout">Abmelden</a>
    </div>
  </header>
  <main class="rdp-main">
    {notice_html}
    <div id="sal-remote-root"
         data-mode="standalone"
         data-api-base="/RDP"
         data-ws-base="/RDP/ws"
         data-primary-url="{e(primary_url)}"
         data-backup-url="{e(backup_url)}"
         data-supporter="{e(supporter_name)}"
         data-user-id="{user.id}"></div>
  </main>
  <script src="/RDP/ui.js" defer></script>
</body>
</html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"})

    _STANDALONE_RENDERER = _render_standalone_page

    @app.get("/RDP")
    @app.get("/rdp")
    @app.get("/rdp/")
    def rdp_redirect():
        return RedirectResponse("/RDP/", status_code=308)

    @app.get("/RDP/")
    def rdp_standalone_page(request: Request, notice: str = "", db=Depends(get_db)):
        return _render_standalone_page(request, db, notice=notice)

    @app.get("/RDP/support", response_class=HTMLResponse)
    @app.get("/agency/remote/support", response_class=HTMLResponse)
    def rdp_public_support_page(request: Request):
        """Öffentliche Kunden-Downloadseite für Spontan-Support (ohne Login)."""
        primary_url = rdp_origin()
        backup_url = rdp_backup_url()
        page = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>SAL Remote · Fernwartung herunterladen</title>
  <style>
    body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:#0b1120;color:#f8fafc;font-family:system-ui,-apple-system,Segoe UI,sans-serif}}
    .card{{max-width:560px;width:100%;background:#0f172a;border:1px solid #334155;border-radius:16px;padding:28px;box-shadow:0 20px 50px rgba(0,0,0,.45)}}
    h1{{margin:0 0 8px;font-size:1.5rem}}
    p{{color:#94a3b8;line-height:1.6}}
    .btns{{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}}
    a.btn{{display:inline-flex;align-items:center;gap:8px;padding:12px 18px;border-radius:10px;background:#2563eb;color:#fff;text-decoration:none;font-weight:700}}
    a.btn.sec{{background:#1e293b;border:1px solid #475569}}
    code{{background:#1e293b;padding:2px 6px;border-radius:6px;color:#38bdf8}}
  </style>
</head>
<body>
  <div class="card">
    <h1>🖥️ SAL Remote · Fernwartung</h1>
    <p>Lade den SAL Remote Client herunter, um direkt eine sichere Fernwartung mit Live-Chat zu starten – oder melde dich im Client direkt per <strong>SAL SSO</strong> an.</p>
    <div class="btns">
      <a class="btn" href="/RDP/download-public/windows">🪟 SAL-Remote.exe (Windows)</a>
      <a class="btn sec" href="/RDP/download-public/android">📱 Android App (APK)</a>
      <a class="btn sec" href="/RDP/download-public/linux">🐧 Linux Client (.zip)</a>
    </div>
    <p style="font-size:13px">Hauptserver: <code>{e(primary_url)}</code><br>Backup-Adresse: <code>{e(backup_url)}</code></p>
    <p style="font-size:13px;margin-bottom:0"><a href="/RDP/" style="color:#60a5fa">Supporter-Login (SAL SSO) →</a></p>
  </div>
</body>
</html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.get("/agency/remote/ui.js")
    @app.get("/RDP/ui.js")
    def remote_ui_script(user=Depends(account)):
        return FileResponse(
            Path(__file__).with_name("sal_remote_ui.js"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/agency/remote")
    def remote_console_page(request: Request, notice: str = "", db=Depends(get_db), user=Depends(account)):
        supporter_name = _user_display_name(user)
        primary_url = rdp_origin()
        backup_url = rdp_backup_url()
        body = f'''
        <div id="sal-remote-root"
             data-mode="embedded"
             data-api-base="/agency/remote"
             data-ws-base="/agency/remote/ws"
             data-primary-url="{e(primary_url)}"
             data-backup-url="{e(backup_url)}"
             data-supporter="{e(supporter_name)}"
             data-user-id="{user.id}"></div>
        <script src="/agency/remote/ui.js" defer></script>
        '''
        return portal_page(db, user, "home", "SAL Remote · Fernwartung", body, notice)

    # ------------------------------------------------------------------
    # Desktop Client SSO Login Flow (Browser Approval via SAL SSO)
    # ------------------------------------------------------------------

    @app.post("/agency/remote/api/client-sso/start")
    @app.post("/RDP/api/client-sso/start")
    async def remote_client_sso_start(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        flow = _HUB.create_client_sso_flow(
            hostname=str(body.get("hostname") or "PC"),
            os_name=str(body.get("os") or ""),
            client_user=str(body.get("user") or ""),
        )
        primary_url, backup_urls = _client_server_urls(request)
        q = urllib.parse.urlencode({"code": flow["user_code"]})
        verify_url = f"{primary_url}/RDP/client-auth?{q}"
        backup_verify = f"{backup_urls[0]}/client-auth?{q}" if backup_urls else verify_url
        return JSONResponse(
            {
                "auth_id": flow["auth_id"],
                "poll_token": flow["poll_token"],
                "user_code": flow["user_code"],
                "verify_url": verify_url,
                "backup_verify_url": backup_verify,
                "expires_in": _CLIENT_SSO_TTL,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/agency/remote/api/client-sso/poll/{auth_id}")
    @app.get("/RDP/api/client-sso/poll/{auth_id}")
    def remote_client_sso_poll(auth_id: str, poll_token: str = ""):
        flow = _HUB.get_client_sso(auth_id)
        if not flow:
            return JSONResponse({"status": "expired"}, status_code=404, headers={"Cache-Control": "no-store"})
        if not hmac.compare_digest(str(flow.get("poll_token", "")), str(poll_token or "")):
            raise HTTPException(403, "Ungültiges Poll-Token.")
        if flow["status"] == "approved" and flow.get("result"):
            result = dict(flow["result"])
            _HUB.client_sso_flows.pop(auth_id, None)
            return JSONResponse({"status": "approved", **result}, headers={"Cache-Control": "no-store"})
        return JSONResponse({"status": flow["status"]}, headers={"Cache-Control": "no-store"})

    @app.get("/RDP/client-auth", response_class=HTMLResponse)
    @app.get("/agency/remote/client-auth", response_class=HTMLResponse)
    def remote_client_sso_page(request: Request, code: str = "", db=Depends(get_db)):
        user = _optional_user(request, db)
        if not user:
            return _sso_redirect_for(request, "/RDP/client-auth")
        flow = _HUB.get_client_sso_by_code(code) if code else None
        supporter_name = _user_display_name(user)
        if not flow:
            inner = """
            <h1>❌ Code ungültig oder abgelaufen</h1>
            <p class="muted">Bitte starte die SSO-Anmeldung im SAL Remote Client erneut.</p>
            <p><a class="btn" href="/RDP/">Zur SAL Remote Web-Konsole</a></p>
            """
        else:
            default_name = f"{flow['hostname']} ({flow['client_user']})" if flow.get("client_user") else flow["hostname"]
            inner = f"""
            <h1>🔐 SAL Remote Client per SSO verbinden</h1>
            <p class="muted">Angemeldet als <strong>{e(supporter_name)}</strong></p>
            <div class="box">
              <div><strong>Bestätigungscode:</strong> <code style="font-size:1.1rem">{e(flow['user_code'])}</code></div>
              <div><strong>Gerät:</strong> {e(flow['hostname'])}</div>
              <div><strong>System:</strong> {e(flow['os'] or 'Unbekannt')}</div>
              <div><strong>Benutzer am PC:</strong> {e(flow['client_user'] or '—')}</div>
            </div>
            <form method="post" action="{e(request.url.path)}">
              <input type="hidden" name="code" value="{e(flow['user_code'])}">
              <label>Gerätename in SAL Remote:
                <input name="device_name" value="{e(default_name)}" maxlength="100" required>
              </label>
              <label class="chk">
                <input type="checkbox" name="allow_shell" value="1" checked>
                Remote-Konsole (CMD/PowerShell/Bash) für dieses Gerät erlauben
              </label>
              <button type="submit" class="btn">✓ Client mit meinem SAL-Konto verbinden</button>
            </form>
            """
        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SAL Remote · Client-SSO</title>
<style>
  body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:#0b1120;color:#f8fafc;font-family:system-ui,-apple-system,Segoe UI,sans-serif}}
  .card{{max-width:480px;width:100%;background:#0f172a;border:1px solid #334155;border-radius:16px;padding:26px;box-shadow:0 20px 50px rgba(0,0,0,.45)}}
  h1{{margin:0 0 8px;font-size:1.3rem}}
  .muted{{color:#94a3b8;font-size:14px}}
  .box{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px 14px;margin:14px 0;font-size:13.5px;display:grid;gap:6px}}
  form{{display:grid;gap:12px;margin-top:14px}}
  label{{display:grid;gap:6px;font-size:13.5px;color:#cbd5e1}}
  label.chk{{display:flex;align-items:center;gap:8px}}
  input[type="text"],input:not([type]){{padding:10px 12px;border-radius:8px;border:1px solid #475569;background:#020617;color:#fff;font:inherit}}
  .btn{{display:inline-flex;justify-content:center;align-items:center;padding:11px 16px;border:0;border-radius:10px;background:#2563eb;color:#fff;font-weight:700;cursor:pointer;text-decoration:none;font:inherit}}
  .btn:hover{{background:#1d4ed8}}
</style></head><body><div class="card">{inner}</div></body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.post("/RDP/client-auth", response_class=HTMLResponse)
    @app.post("/agency/remote/client-auth", response_class=HTMLResponse)
    def remote_client_sso_approve(
        request: Request,
        code: str = Form(...),
        device_name: str = Form(""),
        allow_shell: str = Form(""),
        db=Depends(get_db),
    ):
        user = _optional_user(request, db)
        if not user:
            return _sso_redirect_for(request, "/RDP/client-auth")
        flow = _HUB.get_client_sso_by_code(code)
        if not flow:
            raise HTTPException(404, "SSO-Anmeldecode abgelaufen oder ungültig.")
        owner_name = _user_display_name(user)
        clean_name = (device_name or flow.get("hostname") or "Fernwartungs-PC").strip()[:100]
        raw_key, rec = _create_device(user.id, clean_name, owner_name=owner_name)
        flow["status"] = "approved"
        flow["result"] = {
            "device_key": raw_key,
            "device_id": rec["id"],
            "device_name": rec["name"],
            "user_name": owner_name,
            "username": getattr(user, "username", "") or owner_name,
            "allow_shell": bool(allow_shell),
        }
        page = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SAL Remote · Verbunden</title>
<style>
  body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:#0b1120;color:#f8fafc;font-family:system-ui,-apple-system,Segoe UI,sans-serif}}
  .card{{max-width:460px;width:100%;background:#0f172a;border:1px solid #16a34a;border-radius:16px;padding:26px;text-align:center}}
  a.btn{{display:inline-block;margin-top:14px;padding:10px 16px;border-radius:10px;background:#2563eb;color:#fff;text-decoration:none;font-weight:700}}
</style></head><body><div class="card">
  <h1>✅ Erfolgreich verbunden!</h1>
  <p>Das Gerät <strong>{e(rec['name'])}</strong> wurde per SAL SSO mit deinem Konto (<strong>{e(owner_name)}</strong>) verknüpft.</p>
  <p style="color:#94a3b8;font-size:13.5px">Du kannst dieses Browserfenster jetzt schließen und zum SAL Remote Client zurückkehren.</p>
  <a class="btn" href="/RDP/">Zur SAL Remote Web-Konsole</a>
</div></body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------
    # REST API: Public Support-ID Request (ohne Login), Contacts & Chat,
    # Own vs Foreign Devices (/agency/remote & /RDP)
    # ------------------------------------------------------------------

    _PUBLIC_SUPPORT_REQUESTS: list[dict[str, Any]] = []
    _REMOTE_TEAM_CHAT: list[dict[str, Any]] = []

    @app.post("/agency/remote/api/public/support-request")
    @app.post("/RDP/api/public/support-request")
    async def remote_public_support_request(request: Request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        name = str((data or {}).get("name") or "Gast").strip()[:80] or "Gast"
        msg = str((data or {}).get("message") or "").strip()[:500]
        raw_code = f"{secrets.randbelow(900000000) + 100000000}"
        formatted = f"{raw_code[:3]} {raw_code[3:6]} {raw_code[6:]}"
        rec = {
            "code": raw_code,
            "code_formatted": formatted,
            "name": name,
            "message": msg,
            "remote_ip": request.client.host if request.client else "",
            "created_at": datetime.now().strftime("%H:%M:%S"),
        }
        _PUBLIC_SUPPORT_REQUESTS.insert(0, rec)
        del _PUBLIC_SUPPORT_REQUESTS[50:]
        return JSONResponse({"ok": True, **rec}, headers={"Cache-Control": "no-store"})

    @app.get("/agency/remote/api/contacts-chat")
    @app.get("/RDP/api/contacts-chat")
    def remote_contacts_chat_list(user=Depends(account)):
        return JSONResponse({"messages": _REMOTE_TEAM_CHAT[-80:]}, headers={"Cache-Control": "private, no-store"})

    @app.post("/agency/remote/api/contacts-chat")
    @app.post("/RDP/api/contacts-chat")
    async def remote_contacts_chat_send(request: Request, user=Depends(account)):
        data = await request.json()
        text_msg = str((data or {}).get("text") or "").strip()[:1000]
        to_user = str((data or {}).get("to") or "Alle").strip()[:80]
        if not text_msg:
            raise HTTPException(422, "Leere Nachricht.")
        rec = {
            "id": secrets.token_hex(6),
            "from_id": int(user.id),
            "from_name": _user_display_name(user),
            "to": to_user,
            "text": text_msg,
            "time": datetime.now().strftime("%H:%M"),
        }
        _REMOTE_TEAM_CHAT.append(rec)
        del _REMOTE_TEAM_CHAT[:-120]
        return JSONResponse({"ok": True, "message": rec})

    @app.get("/agency/remote/api/overview")
    @app.get("/RDP/api/overview")
    def remote_overview(db=Depends(get_db), user=Depends(account)):
        devices = _load_devices(user.id)
        is_admin = getattr(user, "role", "") == "admin"
        online_by_device: dict[str, RemoteSession] = {}
        foreign_online: list[dict[str, Any]] = []
        attended_sessions: list[dict[str, Any]] = []
        own_ids = {d["id"] for d in devices}

        for sess in _HUB.sessions.values():
            if sess.unattended and sess.device_id:
                if sess.owner_id == user.id:
                    online_by_device[sess.device_id] = sess
                elif is_admin or sess.device_id not in own_ids:
                    foreign_online.append(
                        {
                            "id": sess.device_id,
                            "name": sess.device_name or sess.hostname or "Fremdgerät",
                            "owner_name": sess.sso_user or "Externer Nutzer",
                            "last_hostname": sess.hostname,
                            "last_os": sess.os_name,
                            "remote_ip": sess.remote_ip,
                            "sso_user": sess.sso_user,
                            "online": True,
                            "session_code": sess.code,
                            "is_foreign": True,
                        }
                    )
            else:
                attended_sessions.append(sess.public_summary())

        own_dev_list = []
        for d in devices:
            online = online_by_device.get(d["id"])
            own_dev_list.append(
                {
                    "id": d["id"],
                    "name": d["name"],
                    "owner_name": d.get("owner_name", ""),
                    "created_at": d.get("created_at", ""),
                    "last_hostname": online.hostname if online else d.get("last_hostname", ""),
                    "last_os": online.os_name if online else d.get("last_os", ""),
                    "last_seen": d.get("last_seen", ""),
                    "remote_ip": online.remote_ip if online else "",
                    "sso_user": online.sso_user if online else d.get("owner_name", ""),
                    "shell_allowed": online.shell_allowed if online else False,
                    "online": bool(online),
                    "session_code": online.code if online else "",
                    "viewers_count": len(online.viewers) if online else 0,
                    "is_foreign": False,
                }
            )

        # Contacts (SAL SSO Users)
        contacts_list = []
        try:
            for u in db.query(User).order_by(User.username).limit(100).all():
                if int(u.id) == int(user.id):
                    continue
                contacts_list.append(
                    {
                        "id": int(u.id),
                        "username": str(u.username or ""),
                        "display_name": str(getattr(u, "display_name", None) or u.username or ""),
                        "email": str(getattr(u, "email", None) or ""),
                        "role": str(getattr(u, "role", None) or "user"),
                    }
                )
        except Exception:
            pass

        return JSONResponse(
            {
                "devices": own_dev_list,
                "own_devices": own_dev_list,
                "foreign_devices": foreign_online,
                "attended_sessions": attended_sessions,
                "support_requests": _PUBLIC_SUPPORT_REQUESTS[:20],
                "contacts": contacts_list,
                "primary_url": rdp_origin(),
                "backup_url": rdp_backup_url(),
            },
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/agency/remote/api/devices")
    @app.post("/RDP/api/devices")
    def remote_create_device(name: str = Form(...), user=Depends(account)):
        clean = (name or "").strip()[:100]
        if not clean:
            raise HTTPException(422, "Bitte einen Gerätenamen eingeben.")
        raw_key, rec = _create_device(user.id, clean, owner_name=_user_display_name(user))
        return JSONResponse(
            {
                "ok": True,
                "device_key": raw_key,
                "device": {"id": rec["id"], "name": rec["name"], "created_at": rec["created_at"]},
            },
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.delete("/agency/remote/api/devices/{device_id}")
    @app.delete("/RDP/api/devices/{device_id}")
    def remote_delete_device(device_id: str, user=Depends(account)):
        devices = [d for d in _load_devices(user.id) if d.get("id") != device_id]
        _save_devices(user.id, devices)
        return JSONResponse({"ok": True})

    @app.get("/agency/remote/download/{platform}")
    @app.get("/RDP/download/{platform}")
    def remote_download_client(
        platform: str,
        request: Request,
        device_key: str = "",
        user=Depends(account),
    ):
        plat = platform.lower().strip()
        if plat == "android":
            apk_path = _find_android_apk()
            if apk_path is None:
                raise HTTPException(404, "Android-App (SAL-Remote.apk) nicht gefunden.")
            return FileResponse(
                apk_path,
                media_type="application/vnd.android.package-archive",
                filename="SAL-Remote.apk",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        if plat == "windows" and not device_key.strip():
            exe_path = _find_windows_exe()
            if exe_path is not None:
                return FileResponse(
                    exe_path,
                    media_type="application/vnd.microsoft.portable-executable",
                    filename="SAL-Remote.exe",
                    headers={"Cache-Control": "private, no-store"},
                )
        content, dl_name = _build_client_zip(platform, request, device_key=device_key)
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{dl_name}"',
                "Cache-Control": "private, no-store",
            },
        )

    @app.get("/RDP/download-public/{platform}")
    @app.get("/agency/remote/download-public/{platform}")
    def remote_download_public_client(platform: str, request: Request):
        """Öffentlicher Download für Kunden (ohne eingebetteten Geräte-Schlüssel)."""
        plat = platform.lower().strip()
        if plat == "android":
            apk_path = _find_android_apk()
            if apk_path is None:
                raise HTTPException(404, "Android-App (SAL-Remote.apk) nicht gefunden.")
            return FileResponse(
                apk_path,
                media_type="application/vnd.android.package-archive",
                filename="SAL-Remote.apk",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        if plat == "windows":
            exe_path = _find_windows_exe()
            if exe_path is not None:
                return FileResponse(
                    exe_path,
                    media_type="application/vnd.microsoft.portable-executable",
                    filename="SAL-Remote.exe",
                    headers={"Cache-Control": "no-store"},
                )
        content, dl_name = _build_client_zip(platform, request, device_key="")
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{dl_name}"',
                "Cache-Control": "no-store",
            },
        )

    # ------------------------------------------------------------------
    # WebSocket Relay: Remote Agent <-> Browser Supporter
    # ------------------------------------------------------------------

    async def _handle_agent_ws(websocket: WebSocket):
        await websocket.accept()
        sess: RemoteSession | None = None
        try:
            raw_hello = await asyncio.wait_for(websocket.receive_text(), timeout=20)
            hello = json.loads(raw_hello)
            if not isinstance(hello, dict) or hello.get("type") != "hello":
                await websocket.close(code=4400)
                return

            device_key = str(hello.get("device_key") or "").strip()
            device_info = _verify_device_key(device_key) if device_key else None
            remote_ip = (
                websocket.headers.get("x-forwarded-for", "").split(",")[0].strip()
                or websocket.headers.get("x-real-ip")
                or (websocket.client.host if websocket.client else "")
            )
            sess = await _HUB.register_agent(websocket, hello, remote_ip, device_info)

            if device_info:
                _update_device_meta(device_info["owner_id"], device_info["id"], sess.hostname, sess.os_name)

            await websocket.send_json(
                {
                    "type": "registered",
                    "session_code": sess.code,
                    "code_formatted": f"{sess.code[:3]} {sess.code[3:6]} {sess.code[6:]}",
                    "mode": "unattended" if sess.unattended else "attended",
                    "device_name": sess.device_name or sess.hostname,
                    "sso_user": sess.sso_user,
                    "key_valid": bool(device_info) if device_key else True,
                }
            )

            while True:
                msg = await websocket.receive()
                sess.last_seen = time.time()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    if sess.viewers:
                        await _HUB.broadcast_to_viewers_bytes(sess, msg["bytes"])
                elif msg.get("text") is not None:
                    try:
                        data = json.loads(msg["text"])
                    except ValueError:
                        continue
                    mtype = data.get("type")
                    if mtype == "ping":
                        await websocket.send_json({"type": "pong"})
                    elif mtype == "chat":
                        text = str(data.get("text") or "").strip()[:2000]
                        if not text:
                            continue
                        entry = {
                            "sender": "client",
                            "name": str(data.get("name") or sess.sso_user or sess.client_user or sess.hostname)[:80],
                            "text": text,
                            "time": datetime.now(timezone.utc).strftime("%H:%M"),
                        }
                        sess.chat_history = (sess.chat_history + [entry])[-150:]
                        await _HUB.broadcast_to_viewers_json(sess, {"type": "chat", "message": entry})
                    elif mtype == "monitors":
                        if isinstance(data.get("monitors"), list):
                            sess.monitors = data["monitors"]
                            await _HUB.broadcast_to_viewers_json(sess, {"type": "monitors", "monitors": sess.monitors})
                    elif mtype == "control_state":
                        sess.control_allowed = bool(data.get("allowed", True))
                        await _HUB.broadcast_to_viewers_json(sess, {"type": "control_state", "allowed": sess.control_allowed})
                    elif mtype == "clipboard":
                        await _HUB.broadcast_to_viewers_json(sess, {"type": "clipboard", "text": str(data.get("text") or "")[:50000]})
                    elif mtype in ("shell_output", "file_ack", "system_info", "access_denied", "capture_error"):
                        if mtype == "system_info" and isinstance(data.get("info"), dict):
                            sess.system_info = data["info"]
                        await _HUB.broadcast_to_viewers_json(sess, data)
        except (WebSocketDisconnect, asyncio.TimeoutError, Exception):
            pass
        finally:
            if sess:
                await _HUB.unregister_agent(sess.code)

    async def _handle_viewer_ws(websocket: WebSocket, session_code: str):
        db_gen = get_db()
        db = next(db_gen)
        try:
            user = _ws_user(websocket, db)
            if not user:
                await websocket.close(code=4401)
                return
            sess = _HUB.get(session_code)
            if not sess:
                await websocket.accept()
                await websocket.send_json({"type": "error", "message": "Keine aktive Fernwartungs-Sitzung mit dieser ID gefunden."})
                await websocket.close(code=4404)
                return
            is_admin = getattr(user, "role", "") == "admin"
            if sess.unattended and sess.owner_id and sess.owner_id != user.id and not is_admin:
                await websocket.close(code=4403)
                return
            supporter_name = _user_display_name(user)
        finally:
            try:
                next(db_gen)
            except StopIteration:
                pass

        await websocket.accept()
        viewer = {"ws": websocket, "user_id": user.id, "name": supporter_name}
        sess.viewers.append(viewer)

        try:
            await websocket.send_json(
                {
                    "type": "session_info",
                    "session": sess.public_summary(),
                    "chat_history": sess.chat_history,
                }
            )
            await sess.agent_ws.send_json(
                {
                    "type": "viewer_joined",
                    "supporter": supporter_name,
                    "viewers_count": len(sess.viewers),
                }
            )

            while True:
                raw = await websocket.receive_text()
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                mtype = data.get("type")
                if mtype == "ping":
                    await websocket.send_json({"type": "pong"})
                elif mtype == "chat":
                    text = str(data.get("text") or "").strip()[:2000]
                    if not text:
                        continue
                    entry = {
                        "sender": "supporter",
                        "name": supporter_name,
                        "text": text,
                        "time": datetime.now(timezone.utc).strftime("%H:%M"),
                    }
                    sess.chat_history = (sess.chat_history + [entry])[-150:]
                    await sess.agent_ws.send_json({"type": "chat", "message": entry})
                    await _HUB.broadcast_to_viewers_json(sess, {"type": "chat", "message": entry})
                elif mtype in (
                    "mouse_move",
                    "mouse_down",
                    "mouse_up",
                    "mouse_wheel",
                    "key_down",
                    "key_up",
                    "text_input",
                    "hotkey",
                    "clipboard",
                    "set_quality",
                    "select_monitor",
                    "request_clipboard",
                    "shell_exec",
                    "file_upload",
                    "request_frame",
                ):
                    await sess.agent_ws.send_json(data)
        except (WebSocketDisconnect, Exception):
            pass
        finally:
            if viewer in sess.viewers:
                sess.viewers.remove(viewer)
            try:
                await sess.agent_ws.send_json(
                    {
                        "type": "viewer_left",
                        "supporter": supporter_name,
                        "viewers_count": len(sess.viewers),
                    }
                )
            except Exception:
                pass

    @app.websocket("/agency/remote/ws/agent")
    @app.websocket("/RDP/ws/agent")
    async def remote_agent_ws(websocket: WebSocket):
        await _handle_agent_ws(websocket)

    @app.websocket("/agency/remote/ws/viewer/{session_code}")
    @app.websocket("/RDP/ws/viewer/{session_code}")
    async def remote_viewer_ws(websocket: WebSocket, session_code: str):
        await _handle_viewer_ws(websocket, session_code)
