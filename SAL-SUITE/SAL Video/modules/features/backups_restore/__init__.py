"""Backups & Restore Plugin für SAL Videos (Admin-Integration + Server-Sync)."""
import asyncio
import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile


from pathlib import Path

from . import backups_restore_support as backup_support

BackupError = backup_support.BackupError
CHUNK_SIZE = backup_support.CHUNK_SIZE
DIGEST = backup_support.DIGEST
IDENTIFIER = backup_support.IDENTIFIER
MAX_BACKUP_BYTES = backup_support.MAX_BACKUP_BYTES
RECEIVE_PATH = backup_support.RECEIVE_PATH
backup_endpoint = backup_support.backup_endpoint
backups = backup_support.backups
tls_context = backup_support.tls_context

FEATURE_META = {
    "id": "backups_restore",
    "name": "Backups & Restore",
    "version": "1.3.0",
    "description": "Sichert Datenbank (PostgreSQL/SQLite) und die SAL-Video-Dateiordner unter /data. Unterstützt Wiederherstellung und geplante Server-Synchronisation.",
    "route_prefixes": ("/admin/backups", RECEIVE_PATH),
}

ADMIN_PATH = "/admin/backups"
CATEGORIES = {
    "manual": "Manuell",
    "upload": "Upload",
    "received": "Empfangen",
    "before-restore": "Vor Wiederherstellung",
}
logger = logging.getLogger(__name__)

_ADMIN_SECTIONS = [
    ("general", "Allgemeine Einstellungen"),
    ("mail", "Mail Server"),
    ("users", "👥 Benutzer & Mitgliedschaften"),
    ("youtube", "YouTube-Schnittstelle"),
    ("channels", "Channel Verwaltung"),
    ("channel_list", "Kanalliste"),
    ("videos", "Videoliste"),
    ("movies", "🎬 SAL Movies"),
    ("statistics", "Video-Statistiken"),
    ("storage", "💾 Speicher & Komprimierung"),
    ("ads", "Werbekampagnen"),
    ("monetization", "🪙 SAL Coins & Nachweise"),
    ("modules", "🧩 Module & Plugins"),
]

_ADMIN_LAYOUT_CSS = (
    "<style>"
    ".layout main{min-width:0}"
    ".admin-layout{display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}"
    ".admin-nav{background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:10px;position:sticky;top:80px}"
    ".admin-nav a{display:block;padding:11px 14px;border-radius:8px;color:#334155;font-weight:600;text-decoration:none}"
    ".admin-nav a.active,.admin-nav a:hover{background:#ffe8ee;color:#be123c}"
    ".admin-content{min-width:0;margin:0}"
    ".admin-content table{width:100%;border-collapse:collapse}"
    ".admin-content th,.admin-content td{text-align:left;padding:10px;border-bottom:1px solid #8884;vertical-align:top}"
    "@media(max-width:820px){.admin-layout{grid-template-columns:150px minmax(0,1fr);gap:14px}.admin-nav{padding:6px}.admin-nav a{padding:9px 8px;font-size:14px}}"
    "</style>"
)



def _fmt_bytes(num: int) -> str:
    size = float(max(0, int(num)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}".replace(".", ",")
        size /= 1024.0
    return "0 B"


def _collect_backup_stats(database) -> dict:
    data_dir = backup_support.DATA_DIR
    vdir = data_dir / "videos"
    excluded = getattr(backup_support, "EXCLUDED_TOP_DIRS", {"backups"})

    other_bytes = 0
    if data_dir.is_dir():
        for entry in data_dir.iterdir():
            if entry.name in excluded or entry.name == "videos" or entry.name.startswith("videos.sqlite3"):
                continue
            if entry.is_file() and not entry.is_symlink():
                try:
                    other_bytes += entry.stat().st_size
                except OSError:
                    pass
            elif entry.is_dir():
                for fp in entry.rglob("*"):
                    if fp.is_file() and not fp.is_symlink():
                        try:
                            other_bytes += fp.stat().st_size
                        except OSError:
                            pass

    by_chan = {}
    total_videos = 0
    total_video_bytes = 0
    try:
        with database() as db:
            try:
                crows = db.execute("SELECT id, name FROM channels ORDER BY name ASC").fetchall()
            except Exception:
                crows = []
            for c in crows:
                cid = int(c["id"])
                by_chan[cid] = {"id": cid, "name": str(c["name"] or f"Kanal #{cid}"), "count": 0, "bytes": 0}
            try:
                vrows = db.execute("SELECT channel_id, filename FROM videos").fetchall()
            except Exception:
                vrows = []
            for v in vrows:
                cid = int(v["channel_id"] or 0)
                fname = str(v["filename"] or "").strip()
                fsize = 0
                if fname and vdir.is_dir():
                    fpath = (vdir / fname).resolve()
                    if vdir.resolve() in fpath.parents and fpath.is_file():
                        try:
                            fsize = fpath.stat().st_size
                        except OSError:
                            fsize = 0
                total_videos += 1
                total_video_bytes += fsize
                if cid not in by_chan:
                    by_chan[cid] = {"id": cid, "name": f"Kanal #{cid}", "count": 0, "bytes": 0}
                by_chan[cid]["count"] += 1
                by_chan[cid]["bytes"] += fsize
    except Exception:
        pass

    channels = sorted(by_chan.values(), key=lambda x: x["name"].lower())
    return {
        "channels": channels,
        "total_videos": total_videos,
        "total_video_bytes": total_video_bytes,
        "other_bytes": other_bytes,
    }


def _render_admin_shell(database, prefix: str, active_plugin_path: str, content_html: str) -> str:
    disabled_secs = set()
    disabled_mods = set()
    try:
        from module_manager import get_disabled_admin_sections, get_disabled_modules
        with database() as db:
            disabled_secs = get_disabled_admin_sections(db)
            disabled_mods = get_disabled_modules(db)
    except Exception:
        pass
    links = [
        f'<a href="{html.escape(prefix, quote=True)}/admin?section={key}">{html.escape(label)}</a>'
        for key, label in _ADMIN_SECTIONS
        if key not in disabled_secs
    ]
    # Aktive Plugin-Admin-Links ebenfalls links anzeigen
    plugin_links = [
        ("backups_restore", f"{prefix}/admin/backups", "💾 Backups & Restore"),
        ("roadmap", f"{prefix}/admin/roadmap-pro", "🗺️ Roadmap & Planung"),
    ]
    try:
        from module_manager import VIDEO_PLUGINS
        loaded_ids = set(VIDEO_PLUGINS.keys())
    except Exception:
        loaded_ids = {"backups_restore", "roadmap"}
    for pid, href, lbl in plugin_links:
        if (pid in loaded_ids or href == active_plugin_path) and pid not in disabled_mods:
            cls = ' class="active"' if href == active_plugin_path else ""
            links.append(f'<a href="{html.escape(href, quote=True)}"{cls}>{html.escape(lbl)}</a>')
    return (
        _ADMIN_LAYOUT_CSS
        + '<div class="admin-layout">'
        + '<nav class="admin-nav" aria-label="Admin-Menü">'
        + "".join(links)
        + '</nav>'
        + '<div class="card admin-content" id="admin-content">'
        + content_html
        + '</div></div>'
    )



def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _require_admin(request: Request, current):
    user = current(request)
    if not user or request.session.get("impersonator_id"):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    is_admin = bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time())
    if not is_admin:
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    return user


def _csrf_token(request: Request, state) -> str:
    cookie = request.cookies.get("sal_video_session", "")
    return hmac.new(state["receive_token"].encode(), cookie.encode(), hashlib.sha256).hexdigest()


def _inject_admin_nav_link(html_text: str, prefix: str) -> str:
    target_href = f'{prefix}{ADMIN_PATH}'
    if target_href in html_text:
        return html_text
    link = f'<a href="{html.escape(target_href, quote=True)}">💾 Backups &amp; Restore</a>'
    return re.sub(
        r'(<nav\s+class="admin-nav"[^>]*>.*?)(</nav>)',
        lambda m: m.group(1) + link + m.group(2),
        html_text,
        count=1,
        flags=re.DOTALL,
    )


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()


    def db_url() -> str:
        return os.environ.get("DATABASE_URL", "").strip()

    def return_to_page(message: str):
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": message}), status_code=303)

    def authorize_admin(request: Request, csrf=None):
        if not _is_plugin_enabled(database):
            raise HTTPException(404, "Backup-Plugin deaktiviert.")
        user = _require_admin(request, current)
        if csrf is not None and (
            not DIGEST.fullmatch(csrf) or not hmac.compare_digest(csrf, _csrf_token(request, backups.state()))
        ):
            raise HTTPException(403, "Ungültiges Formular. Bitte die Seite neu laden.")
        return user

    def run_transfer(force: bool = False) -> str:
        if not _is_plugin_enabled(database):
            return "Backup-Plugin deaktiviert."
        try:
            with backups.operation():
                state = backups.state()
                if state["mode"] != "send" or (not force and state.get("next_run", 0) > time.time()):
                    return "Kein Versand fällig."
                started = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M:%S UTC")
                backups.state(
                    next_run=time.time() + state["interval"] * 60,
                    last_run=started,
                    status="Backup wird gesendet …",
                )
                try:
                    backups.send(db_url(), state)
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
            except Exception:
                logger.warning("SAL Videos Backup-Scheduler Fehler", exc_info=False)
            await asyncio.sleep(15)

    @router.get(ADMIN_PATH)
    def backups_admin_page(request: Request, msg: str = ""):
        user = authorize_admin(request)
        state = backups.state()
        csrf = f'<input type="hidden" name="csrf" value="{_csrf_token(request, state)}">'
        receiver_url = html.escape(str(request.base_url).rstrip("/") + prefix + RECEIVE_PATH, quote=True)
        rows = []
        for archive in backups.archives():
            name = archive.name
            category, timestamp, _ = name.rsplit("-", 2)
            created = datetime.strptime(timestamp, "%Y%m%dT%H%M%S%fZ")
            size_str = _fmt_bytes(archive.stat().st_size)
            contents = "Datenbank und Dateiordner" if archive.suffix == ".zip" else "Datenbank"
            rows.append(
                f"""<tr>
                <td>{created:%d.%m.%Y %H:%M:%S} UTC</td>
                <td>{CATEGORIES.get(category, category)}</td>
                <td>{html.escape(size_str)}</td>
                <td><code>{html.escape(name)}</code></td>
                <td>
                  <a class="button secondary" href="{prefix}{ADMIN_PATH}/download/{html.escape(name, quote=True)}" style="padding:5px 10px;font-size:12px">⬇ Herunterladen</a>
                  <form method="post" action="{prefix}{ADMIN_PATH}/restore" style="margin-top:6px"
                        onsubmit="return confirm('Dieses Backup ersetzt: {contents}. Fortfahren?');">
                    {csrf}<input type="hidden" name="name" value="{html.escape(name, quote=True)}">
                    <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px"><input type="checkbox" name="confirm" value="yes" required> {contents} ersetzen</label>
                    <button type="submit" style="padding:5px 10px;font-size:12px;background:#b45309;color:#fff">Wiederherstellen</button>
                  </form>
                </td></tr>"""
            )
        archive_rows = "".join(rows) or '<tr><td colspan="5">Noch keine Backups vorhanden.</td></tr>'
        mode_options = "".join(
            f'<option value="{v}" {"selected" if state["mode"] == v else ""}>{lbl}</option>'
            for v, lbl in (
                ("local", "Nur lokale Backups"),
                ("send", "Quelle · automatisch senden"),
                ("receive", "Ziel · empfangen und einspielen"),
            )
        )
        interval_options = "".join(
            f'<option value="{m}" {"selected" if state["interval"] == m else ""}>{lbl}</option>'
            for m, lbl in ((5, "Alle 5 Minuten"), (60, "Stündlich"))
        )
        send_now = (
            f'<form method="post" action="{prefix}{ADMIN_PATH}/send" style="margin-top:10px">{csrf}'
            '<button type="submit">🚀 Jetzt senden</button></form>'
            if state["mode"] == "send" else ""
        )
        next_run = state.get("next_run", 0)
        schedule = (
            f"<p>Nächster Versand: {datetime.fromtimestamp(next_run, timezone.utc):%d.%m.%Y %H:%M:%S} UTC</p>"
            if state["mode"] == "send" and next_run else ""
        )
        msg_banner = (
            f'<div style="background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(msg)}</div>'
            if msg else ""
        )
        db_mode_label = "PostgreSQL (psycopg2 / pg_dump)" if backup_support._is_postgres_url(db_url()) else "SQLite (/data/videos.sqlite3)"
        bstats = _collect_backup_stats(database)
        chan_checks = "".join(
            f'''<label style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:7px 10px;border:1px solid rgba(148,163,184,.35);border-radius:8px;cursor:pointer"><span style="display:flex;align-items:center;gap:8px"><input type="checkbox" name="channel_ids" value="{c['id']}" data-sal-bk-ch-bytes="{c['bytes']}" style="width:auto;margin:0"><strong>{html.escape(c['name'])}</strong><small style="opacity:.75">({c['count']} Video(s))</small></span><span style="font-weight:700;font-size:12.5px">{html.escape(_fmt_bytes(c['bytes']))}</span></label>'''
            for c in bstats["channels"]
        ) or '<div style="opacity:.75;font-size:13px">Keine Kanäle gefunden.</div>'

        content = f"""
        <div>
          {msg_banner}
          <section class="card" style="margin-bottom:16px">
            <h2 style="margin-top:0">💾 Backups &amp; Restore (SAL Videos)</h2>
            <p>Sichert die Datenbank (<strong>{html.escape(db_mode_label)}</strong>) sowie die SAL-Video-Dateiordner unter <code>/data</code> (Medien, Thumbnails, Bilder, Podcasts, SIP-Wartemusik, Info-Dateien).</p>
            <form method="post" action="{prefix}{ADMIN_PATH}/create" id="sal-br-create-form" style="display:grid;gap:10px;max-width:680px;margin:12px 0 14px;padding:14px;border:1px solid rgba(148,163,184,.35);border-radius:12px">
              {csrf}
              <strong>Video-Auswahl für das neue Backup</strong>

              <label style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border:1px solid rgba(148,163,184,.3);border-radius:8px;cursor:pointer">
                <span style="display:flex;align-items:center;gap:8px">
                  <input type="radio" name="video_mode" value="none" checked style="width:auto;margin:0">
                  <span><strong>Keine Videos sichern</strong> (nur Datenbank &amp; sonstige /data-Dateien)</span>
                </span>
                <span style="font-weight:700;font-size:12.5px">{html.escape(_fmt_bytes(bstats['other_bytes']))}</span>
              </label>

              <label style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border:1px solid rgba(148,163,184,.3);border-radius:8px;cursor:pointer">
                <span style="display:flex;align-items:center;gap:8px">
                  <input type="radio" name="video_mode" value="all" data-sal-bk-all-bytes="{bstats['total_video_bytes']}" style="width:auto;margin:0">
                  <span><strong>Alle Videos sichern</strong> ({bstats['total_videos']} Video(s))</span>
                </span>
                <span style="font-weight:700;font-size:12.5px">{html.escape(_fmt_bytes(bstats['total_video_bytes']))}</span>
              </label>

              <label style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border:1px solid rgba(148,163,184,.3);border-radius:8px;cursor:pointer">
                <span style="display:flex;align-items:center;gap:8px">
                  <input type="radio" name="video_mode" value="channels" style="width:auto;margin:0">
                  <span><strong>Nur bestimmte Kanäle sichern</strong></span>
                </span>
                <span id="sal-br-ch-sum" style="font-weight:700;font-size:12.5px">0 B</span>
              </label>

              <div id="sal-br-channels-box" style="display:none;flex-direction:column;gap:6px;padding-left:14px">
                {chan_checks}
              </div>

              <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding-top:4px">
                <span style="font-size:13px">Geschätzte Dateigröße (ohne DB): <strong id="sal-br-total-est" data-other-bytes="{bstats['other_bytes']}">{html.escape(_fmt_bytes(bstats['other_bytes']))}</strong></span>
                <button type="submit">📦 Aktuelles Backup erstellen</button>
              </div>
            </form>

            <script>
            (() => {{
              const form = document.getElementById('sal-br-create-form');
              if (!form) return;
              const chBox = document.getElementById('sal-br-channels-box');
              const chSumEl = document.getElementById('sal-br-ch-sum');
              const estEl = document.getElementById('sal-br-total-est');
              const otherBytes = Number(estEl?.dataset.otherBytes || 0);
              const allBytes = Number(form.querySelector('input[name="video_mode"][value="all"]')?.dataset.salBkAllBytes || 0);

              function fmt(b) {{
                const u = ['B', 'KB', 'MB', 'GB', 'TB'];
                let v = Math.max(0, Number(b || 0)), i = 0;
                while (v >= 1024 && i < u.length - 1) {{ v /= 1024; i++; }}
                return i === 0 ? `${{Math.round(v)}} B` : `${{v.toFixed(2).replace('.', ',')}} ${{u[i]}}`;
              }}

              function update() {{
                const mode = form.querySelector('input[name="video_mode"]:checked')?.value || 'none';
                chBox.style.display = mode === 'channels' ? 'flex' : 'none';
                let chBytes = 0;
                form.querySelectorAll('input[name="channel_ids"]:checked').forEach(cb => {{
                  chBytes += Number(cb.dataset.salBkChBytes || 0);
                }});
                chSumEl.textContent = fmt(chBytes);
                const total = otherBytes + (mode === 'all' ? allBytes : (mode === 'channels' ? chBytes : 0));
                estEl.textContent = fmt(total);
              }}

              form.addEventListener('change', update);
              update();
            }})();
            </script>

            <form method="post" action="{prefix}{ADMIN_PATH}/upload" enctype="multipart/form-data" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0">
              {csrf}<input type="file" name="archive" accept=".zip,.dump,.pgjson,.sqlite3" required style="width:auto">
              <button type="submit" class="secondary">📤 Backup hochladen</button>
            </form>
          </section>

          <section class="card" style="margin-bottom:16px;overflow-x:auto">
            <h3 style="margin-top:0">Gespeicherte Backups</h3>
            <table style="width:100%;border-collapse:collapse">
              <thead><tr><th>Gespeichert</th><th>Herkunft</th><th>Größe</th><th>Datei</th><th>Aktionen</th></tr></thead>
              <tbody>{archive_rows}</tbody>
            </table>
          </section>

          <section class="card">
            <h3 style="margin-top:0">🔄 Server-Synchronisation</h3>
            <p>Die Quelle sendet Datenbank und Dateiordner (bis 1 GiB) per HTTPS. Das Ziel erstellt vor dem Einspielen automatisch eine Sicherung.</p>
            <p><label>Empfangsadresse<br><input readonly type="url" value="{receiver_url}" style="width:min(100%,540px)"></label></p>
            <p><label>Empfangsschlüssel<br><input readonly type="password" id="backup-receive-token" value="{html.escape(state['receive_token'], quote=True)}" autocomplete="off" style="width:min(100%,420px)"></label>
              <button type="button" class="secondary" onclick="const f=document.getElementById('backup-receive-token');f.type=f.type==='password'?'text':'password';">Ein-/ausblenden</button></p>
            <form method="post" action="{prefix}{ADMIN_PATH}/settings" style="display:grid;gap:10px;max-width:660px">
              {csrf}
              <label>Betriebsart<select name="mode">{mode_options}</select></label>
              <label>Zieladresse<input name="target" type="url" value="{html.escape(state.get('target', ''), quote=True)}" placeholder="https://zielserver{prefix}{RECEIVE_PATH}"></label>
              <label>Empfangsschlüssel des Ziels<input name="send_token" type="password" autocomplete="new-password" placeholder="Leer lassen, um gespeicherten Schlüssel zu behalten"></label>
              <label>Intervall<select name="interval">{interval_options}</select></label>
              <label>Zielzertifikat (PEM, optional bei selbstsigniertem HTTPS)<textarea name="target_ca" rows="3">{html.escape(state.get('target_ca', ''))}</textarea></label>
              <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="allow_receive" value="yes" {"checked" if state["mode"] == "receive" else ""} style="width:auto"> Diese Instanz darf beim Empfang automatisch überschrieben werden</label>
              <div><button type="submit">💾 Synchronisation speichern</button></div>
            </form>
            {send_now}{schedule}
            <p>Letzter Lauf: {html.escape(state.get('last_run', 'Noch kein Lauf'))} · <strong>Status:</strong> {html.escape(state.get('status', 'Bereit'))}</p>
            <form method="post" action="{prefix}{ADMIN_PATH}/rotate" onsubmit="return confirm('Empfangsschlüssel wirklich erneuern?');">
              {csrf}<button type="submit" class="secondary">🔑 Empfangsschlüssel erneuern</button>
            </form>
          </section>
        </div>
        """
        resp = page("Admin CP · Backups & Restore", _render_admin_shell(database, prefix, f"{prefix}{ADMIN_PATH}", content), user["username"])
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @router.post(ADMIN_PATH + "/create")
    async def create_backup(request: Request):
        form = await request.form()
        csrf = str(form.get("csrf") or "")
        authorize_admin(request, csrf)
        video_mode = str(form.get("video_mode") or "none").strip()
        if video_mode not in ("none", "all", "channels"):
            video_mode = "none"
        selected_cids = {int(x) for x in form.getlist("channel_ids") if str(x).isdigit()}

        allowed_video_files = set()
        if video_mode == "channels" and selected_cids:
            with database() as db:
                placeholders = ",".join("?" for _ in selected_cids)
                try:
                    rows = db.execute(
                        f"SELECT filename FROM videos WHERE channel_id IN ({placeholders}) AND filename IS NOT NULL AND filename != ''",
                        tuple(selected_cids),
                    ).fetchall()
                    allowed_video_files = {str(r["filename"]) for r in rows}
                except Exception:
                    allowed_video_files = set()

        try:
            with backups.operation(), backups.staging_file(".zip") as path:
                backups.create(
                    db_url(),
                    path,
                    video_mode=video_mode,
                    allowed_video_files=allowed_video_files,
                )
                saved = backups.publish(path, "manual", suffix=".zip")
                size_label = _fmt_bytes(saved.stat().st_size)
            return return_to_page(f"Backup erfolgreich erstellt ({size_label}).")
        except BackupError as error:
            return return_to_page(str(error))
        except OSError:
            return return_to_page("Backup konnte nicht geschrieben werden.")

    @router.get(ADMIN_PATH + "/download/{name}")
    def download_backup(name: str, request: Request):
        authorize_admin(request)
        archive = backups.archive(name)
        if not archive:
            raise HTTPException(404, "Backup nicht gefunden.")
        return FileResponse(
            archive,
            filename=archive.name,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )

    @router.post(ADMIN_PATH + "/upload")
    async def upload_backup(request: Request):
        await run_in_threadpool(authorize_admin, request)
        async with request.form(max_files=1, max_fields=3) as fields:
            await run_in_threadpool(authorize_admin, request, str(fields.get("csrf", "")))
            upload = fields.get("archive")
            if not isinstance(upload, UploadFile):
                return return_to_page("Bitte eine Backup-Datei auswählen.")
            try:
                with backups.operation(), backups.staging_file(".tmp") as path:
                    if upload.size and upload.size > MAX_BACKUP_BYTES:
                        return return_to_page("Die Backup-Datei darf höchstens 1 GiB groß sein.")
                    await run_in_threadpool(backups.ensure_space, upload.size or 0)
                    with path.open("wb") as f:
                        total = 0
                        while chunk := await upload.read(CHUNK_SIZE):
                            total += len(chunk)
                            if total > MAX_BACKUP_BYTES:
                                return return_to_page("Die Backup-Datei darf höchstens 1 GiB groß sein.")
                            await run_in_threadpool(f.write, chunk)
                    ext = await run_in_threadpool(backups.inspect, path)
                    backups.publish(path, "upload", suffix=ext)
                return return_to_page("Backup hochgeladen.")
            except BackupError as error:
                return return_to_page(str(error))
            except OSError:
                return return_to_page("Backup-Datei konnte nicht verarbeitet werden.")

    @router.post(ADMIN_PATH + "/restore")
    def restore_backup(request: Request, name: str = Form(""), confirm: str = Form(""), csrf: str = Form("")):
        authorize_admin(request, csrf)
        if confirm != "yes":
            return return_to_page("Bitte die Wiederherstellung bestätigen.")
        archive = backups.archive(name)
        if not archive:
            raise HTTPException(404, "Backup nicht gefunden.")
        try:
            with backups.operation():
                backups.restore(db_url(), archive)
                backups.state(last_digest="", status="Backup manuell wiederhergestellt.")
            return return_to_page("Backup erfolgreich wiederhergestellt.")
        except BackupError as error:
            return return_to_page(str(error))
        except OSError:
            return return_to_page("Wiederherstellung fehlgeschlagen.")

    @router.post(ADMIN_PATH + "/settings")
    def save_settings(
        request: Request,
        mode: str = Form("local"),
        target: str = Form(""),
        send_token: str = Form(""),
        interval: int = Form(60),
        target_ca: str = Form(""),
        allow_receive: str = Form(""),
        csrf: str = Form(""),
    ):
        authorize_admin(request, csrf)
        if mode not in ("local", "send", "receive") or interval not in (5, 60):
            return return_to_page("Ungültige Betriebsart oder ungültiges Intervall.")
        if mode == "receive" and allow_receive != "yes":
            return return_to_page("Bitte das automatische Einspielen auf dem Ziel bestätigen.")
        try:
            with backups.operation():
                state = backups.state()
                clean_target = backup_endpoint(target) if target.strip() or mode == "send" else ""
                clean_token = send_token.strip() or state.get("send_token", "")
                if mode == "send" and not clean_token:
                    return return_to_page("Bitte den Empfangsschlüssel der Zielinstanz eintragen.")
                if len(clean_token) > 256 or any(
                    not ch.isascii() or not (ch.isalnum() or ch in "-_") for ch in clean_token
                ):
                    return return_to_page("Ungültiger Empfangsschlüssel.")
                clean_ca = target_ca.strip()
                tls_context(clean_ca)
                next_run = time.time() + interval * 60 if mode == "send" else 0
                backups.state(
                    mode=mode,
                    target=clean_target,
                    send_token=clean_token,
                    target_ca=clean_ca,
                    interval=interval,
                    next_run=next_run,
                    status="Einstellungen gespeichert.",
                )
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
        if not _is_plugin_enabled(database):
            raise HTTPException(404, "Backup-Plugin deaktiviert.")
        state = backups.state()
        auth = request.headers.get("authorization", "")
        expected = "Bearer " + state["receive_token"]
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        if proto != "https" or not hmac.compare_digest(auth.encode(), expected.encode()):
            raise HTTPException(403, "Empfang nicht autorisiert.")
        if state["mode"] != "receive":
            raise HTTPException(409, "Empfang nicht aktiviert.")
        source = request.headers.get("x-sal-backup-source", "")
        digest = request.headers.get("x-sal-backup-sha256", "")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            length = 0
        if (
            not IDENTIFIER.fullmatch(source)
            or source == state["instance"]
            or not DIGEST.fullmatch(digest)
            or length <= 0
            or request.headers.get("content-type") != "application/octet-stream"
        ):
            raise HTTPException(400, "Ungültige Backup-Metadaten.")
        if length > MAX_BACKUP_BYTES:
            raise HTTPException(413, "Backup überschreitet 1 GiB.")

        try:
            with backups.operation():
                state = backups.state()
                if state["mode"] != "receive" or state["receive_token"] != expected.removeprefix("Bearer "):
                    raise HTTPException(409, "Empfangskonfiguration geändert.")
                if state.get("source") and state["source"] != source:
                    raise HTTPException(409, "Empfangsschlüssel ist bereits einer anderen Quelle zugeordnet.")
                with backups.staging_file(".zip") as path:
                    await run_in_threadpool(backups.ensure_space, length)
                    hasher = hashlib.sha256()
                    total = 0
                    with path.open("wb") as f:
                        async for chunk in request.stream():
                            total += len(chunk)
                            if total > length:
                                raise HTTPException(413, "Backup überschreitet die angegebene Größe.")
                            hasher.update(chunk)
                            await run_in_threadpool(f.write, chunk)
                    if total != length or not hmac.compare_digest(hasher.hexdigest(), digest):
                        raise HTTPException(400, "Backup unvollständig oder Prüfsumme ungültig.")
                    if state.get("last_digest") == digest:
                        return JSONResponse({"status": "duplicate"})
                    started = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M:%S UTC")
                    backups.state(last_run=started, status="Empfangenes Backup wird eingespielt …")
                    try:
                        await run_in_threadpool(lambda: backups.restore(db_url(), path, preserve_network=True))
                    except (BackupError, OSError) as error:
                        msg = str(error) if isinstance(error, BackupError) else "Backup konnte nicht wiederhergestellt werden."
                        backups.state(status=msg)
                        raise HTTPException(422, msg) from None
                    backups.publish(path, "received", suffix=".zip")
                    backups.state(source=source, last_digest=digest, status="Empfangenes Backup erfolgreich eingespielt.")
                    return JSONResponse({"status": "restored"})
        except BackupError as error:
            raise HTTPException(409, str(error)) from None

    async def start_scheduler():
        if not getattr(app.state, "sal_video_backup_scheduler", None):
            app.state.sal_video_backup_scheduler = asyncio.create_task(scheduler())

    async def stop_scheduler():
        task = getattr(app.state, "sal_video_backup_scheduler", None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            app.state.sal_video_backup_scheduler = None

    app.router.add_event_handler("startup", start_scheduler)
    app.router.add_event_handler("shutdown", stop_scheduler)
    # Falls per ZIP-Upload im laufenden Betrieb geladen: Scheduler direkt starten
    try:
        loop = asyncio.get_running_loop()
        if not getattr(app.state, "sal_video_backup_scheduler", None):
            app.state.sal_video_backup_scheduler = loop.create_task(scheduler())
    except RuntimeError:
        pass

    app.include_router(router)
