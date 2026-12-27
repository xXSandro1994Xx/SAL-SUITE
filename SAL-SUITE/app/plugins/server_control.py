from modules.roles import ADMIN_ROLES
import html, urllib.parse
from fastapi import APIRouter, Request, Form
from fastapi.responses import RedirectResponse
from sqlalchemy import text

try:
    import paramiko
    PARAMIKO_AVAILABLE = True
except ImportError:
    PARAMIKO_AVAILABLE = False

# Kein Eintrag in der oberen Hauptleiste (None), nur im linken Admin-Menü!
PLUGIN_NAME = "SSH Server Steuerung"
PLUGIN_VERSION = "1.2"
PLUGIN_DESCRIPTION = "SSH-Fernsteuerung (Start, Stop, Restart) für Proxmox-Nodes, LXC-Container & Server"
PLUGIN_NAV = None
PLUGIN_ADMIN = ("servers", "🖥️ Server Steuerung")
PLUGIN_META = {
    "id": "server_control",
    "name": "SSH Server Steuerung",
    "version": "1.2",
    "author": "SAL Suite Maintainer",
    "description": "SSH-Fernsteuerung (Start, Stop, Restart) für Proxmox-Nodes, LXC-Container & Server",
    "nav_tab": None,
    "admin_sec": ("servers", "🖥️ Server Steuerung"),
    "route_prefixes": ("/admin/servers",),
}

router = APIRouter()

def ensure_servers_table(db):
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS managed_servers (
            id SERIAL PRIMARY KEY,
            name VARCHAR NOT NULL,
            host VARCHAR NOT NULL,
            port INTEGER DEFAULT 22,
            username VARCHAR DEFAULT 'root',
            password VARCHAR DEFAULT '',
            cmd_start VARCHAR DEFAULT 'pct start 100',
            cmd_stop VARCHAR DEFAULT 'poweroff',
            cmd_restart VARCHAR DEFAULT 'reboot',
            last_output TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.commit()

def run_ssh_command(host: str, port: int, user: str, pw: str, command: str) -> str:
    if not PARAMIKO_AVAILABLE:
        return "FEHLER: Python-Modul 'paramiko' fehlt. Bitte 'docker exec gpc_retouren_v8_app pip install paramiko' ausführen."
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(hostname=host, port=port, username=user, password=pw, timeout=6.0)
        stdin, stdout, stderr = client.exec_command(command, timeout=10.0)
        out = stdout.read().decode("utf-8", errors="ignore").strip()
        err = stderr.read().decode("utf-8", errors="ignore").strip()
        client.close()
        res = out if out else (err if err else "Befehl erfolgreich gesendet (keine Konsolenausgabe).")
        return f"OK: {res}"
    except Exception as e:
        return f"SSH-Fehler: {str(e)}"

def register_plugin(app, SessionLocal, get_current_user):
    @router.post("/admin/servers/add")
    def add_server(
        name: str = Form(...),
        host: str = Form(...),
        port: int = Form(22),
        username: str = Form("root"),
        password: str = Form(...),
        cmd_start: str = Form("echo 'Startbefehl hier anpassen'"),
        cmd_stop: str = Form("poweroff"),
        cmd_restart: str = Form("reboot"),
        request: Request = None
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if user and user.role in ADMIN_ROLES:
                ensure_servers_table(db)
                db.execute(
                    text("""
                        INSERT INTO managed_servers (name, host, port, username, password, cmd_start, cmd_stop, cmd_restart)
                        VALUES (:n, :h, :p, :u, :pw, :c_start, :c_stop, :c_rest)
                    """),
                    {
                        "n": name.strip(), "h": host.strip(), "p": int(port),
                        "u": username.strip(), "pw": password,
                        "c_start": cmd_start.strip(), "c_stop": cmd_stop.strip(), "c_rest": cmd_restart.strip()
                    }
                )
                db.commit()
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=servers&msg=Server+hinzugefuegt", status_code=302)

    @router.post("/admin/servers/update")
    def update_server(
        srv_id: int = Form(...),
        name: str = Form(...),
        host: str = Form(...),
        port: int = Form(22),
        username: str = Form("root"),
        password: str = Form(""),
        cmd_start: str = Form(""),
        cmd_stop: str = Form(""),
        cmd_restart: str = Form(""),
        request: Request = None
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if user and user.role in ADMIN_ROLES:
                ensure_servers_table(db)
                if password.strip():
                    db.execute(
                        text("""
                            UPDATE managed_servers
                            SET name=:n, host=:h, port=:p, username=:u, password=:pw,
                                cmd_start=:c_start, cmd_stop=:c_stop, cmd_restart=:c_rest
                            WHERE id=:id
                        """),
                        {"n": name.strip(), "h": host.strip(), "p": int(port), "u": username.strip(), "pw": password,
                         "c_start": cmd_start.strip(), "c_stop": cmd_stop.strip(), "c_rest": cmd_restart.strip(), "id": srv_id}
                    )
                else:
                    db.execute(
                        text("""
                            UPDATE managed_servers
                            SET name=:n, host=:h, port=:p, username=:u,
                                cmd_start=:c_start, cmd_stop=:c_stop, cmd_restart=:c_rest
                            WHERE id=:id
                        """),
                        {"n": name.strip(), "h": host.strip(), "p": int(port), "u": username.strip(),
                         "c_start": cmd_start.strip(), "c_stop": cmd_stop.strip(), "c_rest": cmd_restart.strip(), "id": srv_id}
                    )
                db.commit()
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=servers&msg=Server+aktualisiert", status_code=302)

    @router.post("/admin/servers/action")
    def execute_server_action(
        srv_id: int = Form(...),
        action: str = Form(...),
        request: Request = None
    ):
        db = SessionLocal()
        msg_txt = "Aktion+ausgefuehrt"
        try:
            user = get_current_user(request, db)
            if user and user.role in ADMIN_ROLES:
                ensure_servers_table(db)
                row = db.execute(text("SELECT id, name, host, port, username, password, cmd_start, cmd_stop, cmd_restart FROM managed_servers WHERE id=:id"), {"id": srv_id}).fetchone()
                if row:
                    cmd = row[6] if action == "start" else (row[7] if action == "stop" else row[8])
                    out = run_ssh_command(row[2], int(row[3] or 22), row[4], row[5], cmd)
                    stamp = f"[{action.upper()} -> {cmd}] {out}"
                    db.execute(text("UPDATE managed_servers SET last_output=:out WHERE id=:id"), {"out": stamp, "id": srv_id})
                    db.commit()
                    msg_txt = urllib.parse.quote(f"{row[1]} ({action.upper()}): {out[:80]}")
        finally:
            db.close()
        return RedirectResponse(f"/?tab=admin&sec=servers&msg={msg_txt}", status_code=302)

    @router.post("/admin/servers/delete")
    def delete_server(srv_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if user and user.role in ADMIN_ROLES:
                db.execute(text("DELETE FROM managed_servers WHERE id=:id"), {"id": srv_id})
                db.commit()
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=servers&msg=Server+geloescht", status_code=302)

    app.include_router(router)

def render_admin(request: Request, user, db, alert_html: str = "") -> str:
    ensure_servers_table(db)
    rows = db.execute(text("SELECT id, name, host, port, username, cmd_start, cmd_stop, cmd_restart, last_output FROM managed_servers ORDER BY id ASC")).fetchall()

    srv_cards = ""
    for r in rows:
        sid, sname, shost, sport, suser, c_start, c_stop, c_rest, last_out = r
        out_box = f'<div style="margin-top:8px;background:#0f172a;color:#38bdf8;padding:7px 10px;border-radius:6px;font-family:monospace;font-size:11.5px;">📡 Letzte Rückmeldung: {html.escape(last_out)}</div>' if last_out else ""

        srv_cards += f"""
        <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:14px;margin-bottom:14px;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;padding-bottom:10px;border-bottom:1px solid #e2e8f0;">
                <div>
                    <span style="font-size:15px;font-weight:800;color:#0f172a;">🖥️ {html.escape(sname)}</span>
                    <span class="badge bg-blue" style="margin-left:8px;">{html.escape(suser)}@{html.escape(shost)}:{sport}</span>
                </div>
                <div style="display:flex;gap:8px;align-items:center;">
                    <form method="post" action="/admin/servers/action" style="margin:0;display:inline;">
                        <input type="hidden" name="srv_id" value="{sid}">
                        <input type="hidden" name="action" value="start">
                        <button type="submit" class="btn-success" style="padding:7px 14px;font-size:12.5px;">▶️ Start</button>
                    </form>
                    <form method="post" action="/admin/servers/action" onsubmit="return confirm('Server {html.escape(sname)} wirklich neu starten (Restart)?');" style="margin:0;display:inline;">
                        <input type="hidden" name="srv_id" value="{sid}">
                        <input type="hidden" name="action" value="restart">
                        <button type="submit" class="btn-cyan" style="padding:7px 14px;font-size:12.5px;background:#d97706;">🔄 Restart</button>
                    </form>
                    <form method="post" action="/admin/servers/action" onsubmit="return confirm('ACHTUNG: Server {html.escape(sname)} wirklich herunterfahren / stoppen?');" style="margin:0;display:inline;">
                        <input type="hidden" name="srv_id" value="{sid}">
                        <input type="hidden" name="action" value="stop">
                        <button type="submit" class="btn-danger" style="padding:7px 14px;font-size:12.5px;">⏹️ Stop</button>
                    </form>
                    <form method="post" action="/admin/servers/delete" onsubmit="return confirm('Eintrag {html.escape(sname)} wirklich aus der Liste löschen?');" style="margin:0;display:inline;margin-left:8px;">
                        <input type="hidden" name="srv_id" value="{sid}">
                        <button type="submit" class="btn-secondary" style="padding:7px 10px;font-size:12px;" title="Server löschen">🗑️</button>
                    </form>
                </div>
            </div>
            {out_box}
            <details style="margin-top:10px;font-size:12px;">
                <summary style="cursor:pointer;color:#2563eb;font-weight:700;">⚙️ Zugangsdaten & SSH-Befehle für „{html.escape(sname)}“ anpassen</summary>
                <form method="post" action="/admin/servers/update" style="display:flex;flex-direction:column;gap:8px;margin-top:10px;background:#fff;padding:12px;border-radius:8px;border:1px solid #cbd5e1;">
                    <input type="hidden" name="srv_id" value="{sid}">
                    <div style="display:grid;grid-template-columns:1.2fr 1.2fr 90px 1fr 1fr;gap:8px;">
                        <div><label style="font-size:11px;"><b>Server-Name:</b></label><input name="name" value="{html.escape(sname)}" required style="width:100%;"></div>
                        <div><label style="font-size:11px;"><b>IP / Hostname:</b></label><input name="host" value="{html.escape(shost)}" required style="width:100%;"></div>
                        <div><label style="font-size:11px;"><b>SSH-Port:</b></label><input type="number" name="port" value="{sport}" required style="width:100%;"></div>
                        <div><label style="font-size:11px;"><b>SSH-Benutzer:</b></label><input name="username" value="{html.escape(suser)}" required style="width:100%;"></div>
                        <div><label style="font-size:11px;"><b>Neues SSH-Passwort:</b></label><input type="password" name="password" placeholder="Leer = unverändert" style="width:100%;"></div>
                    </div>
                    <div style="display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:8px;align-items:end;">
                        <div><label style="font-size:11px;"><b>▶️ Start-Befehl:</b></label><input name="cmd_start" value="{html.escape(c_start or '')}" style="width:100%;"></div>
                        <div><label style="font-size:11px;"><b>🔄 Restart-Befehl:</b></label><input name="cmd_restart" value="{html.escape(c_rest or '')}" style="width:100%;"></div>
                        <div><label style="font-size:11px;"><b>⏹️ Stop-Befehl:</b></label><input name="cmd_stop" value="{html.escape(c_stop or '')}" style="width:100%;"></div>
                        <button type="submit" style="padding:8px 14px;">💾 Änderungen speichern</button>
                    </div>
                </form>
            </details>
        </div>
        """

    return f"""
    <div class="card">
        <h3 style="margin-top:0;">🖥️ Server Steuerung via SSH (Nodes, LXC-Container & Dienste)</h3>
        <p style="font-size:12.5px;color:#64748b;margin-top:0;">
            Hinterlege hier deine Server oder Proxmox-Nodes. Tipp: Um einen bestimmten LXC-Container über den Proxmox-Host zu steuern, gib die IP des Proxmox-Hosts ein und nutze als Befehle z. B. <code>pct start 105</code>, <code>pct reboot 105</code> und <code>pct shutdown 105</code>.
        </p>

        <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:8px;padding:14px;margin-bottom:20px;">
            <h4 style="margin:0 0 10px 0;color:#166534;">➕ Neuen Server / Node eintragen</h4>
            <form method="post" action="/admin/servers/add" style="display:flex;flex-direction:column;gap:10px;margin:0;">
                <div style="display:grid;grid-template-columns:1.3fr 1.2fr 90px 1fr 1.2fr;gap:8px;">
                    <div>
                        <label style="font-size:11.5px;"><b>Server-Name / Bezeichnung:</b></label>
                        <input name="name" placeholder="z.B. LXC Treiber SSD / Technik01 Node" required style="width:100%;margin-top:3px;font-weight:700;">
                    </div>
                    <div>
                        <label style="font-size:11.5px;"><b>SSH IP-Adresse / Host:</b></label>
                        <input name="host" placeholder="z.B. 192.168.210.10" required style="width:100%;margin-top:3px;">
                    </div>
                    <div>
                        <label style="font-size:11.5px;"><b>Port:</b></label>
                        <input type="number" name="port" value="22" required style="width:100%;margin-top:3px;">
                    </div>
                    <div>
                        <label style="font-size:11.5px;"><b>SSH-Benutzer:</b></label>
                        <input name="username" value="root" required style="width:100%;margin-top:3px;">
                    </div>
                    <div>
                        <label style="font-size:11.5px;"><b>SSH-Passwort:</b></label>
                        <input type="password" name="password" placeholder="SSH-Passwort..." required style="width:100%;margin-top:3px;">
                    </div>
                </div>
                <div style="display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:8px;align-items:end;">
                    <div>
                        <label style="font-size:11.5px;"><b>▶️ SSH-Befehl bei Klick auf Start:</b></label>
                        <input name="cmd_start" value="pct start 100" style="width:100%;margin-top:3px;">
                    </div>
                    <div>
                        <label style="font-size:11.5px;"><b>🔄 SSH-Befehl bei Klick auf Restart:</b></label>
                        <input name="cmd_restart" value="reboot" style="width:100%;margin-top:3px;">
                    </div>
                    <div>
                        <label style="font-size:11.5px;"><b>⏹️ SSH-Befehl bei Klick auf Stop:</b></label>
                        <input name="cmd_stop" value="poweroff" style="width:100%;margin-top:3px;">
                    </div>
                    <button type="submit" class="btn-success" style="padding:9px 18px;">+ Server anlegen</button>
                </div>
            </form>
        </div>

        <h4>🖧 Eingetragene Server ({len(rows)})</h4>
        {srv_cards or '<div style="color:#64748b;text-align:center;padding:25px;background:#f8fafc;border-radius:8px;">Noch keine Server hinterlegt. Lege oben deinen ersten Server an.</div>'}
    </div>
    """
