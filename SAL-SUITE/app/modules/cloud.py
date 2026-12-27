import html
import os
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import Request
from sqlalchemy.orm import Session
from docx import Document
from openpyxl import Workbook
from pptx import Presentation

CLOUD_DIR = "/app/cloud_files"
CLOUD_UI_SCRIPT = Path(__file__).with_name("cloud_ui.js")
JWT_SECRET = os.getenv("JWT_SECRET", "EoJwt#SecretKey2026!InternalUseOnly")
ALLOWED_CLOUD_DOCS = {"docx", "xlsx", "pptx", "txt", "pdf", "odt", "ods", "odp", "csv"}
OFFICE_EDIT_EXT = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "csv", "txt"}
MEDIA_TYPES = {
    ".aac": "audio/aac", ".flac": "audio/flac", ".m4a": "audio/mp4", ".mp3": "audio/mpeg",
    ".oga": "audio/ogg", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav",
    ".m4v": "video/mp4", ".mp4": "video/mp4", ".ogv": "video/ogg", ".webm": "video/webm",
}

CLOUD_DIALOG_STYLE = """<style>
.cloud-dialog { width: min(540px, calc(100% - 28px)); box-sizing: border-box;
    border: 1px solid #cbd5e1; border-radius: 12px; padding: 24px; color: #17233a; box-shadow: 0 18px 56px #0f172a45; }
.cloud-dialog::backdrop { background: #0f172a99; }
.cloud-dialog h2 { margin: 0 0 16px; }
.cloud-dialog form { display: grid; gap: 14px; }
.cloud-dialog label { display: grid; gap: 6px; }
.cloud-dialog label:has(input[type="checkbox"]) { display: flex; align-items: center; }
.cloud-dialog input[type="checkbox"] { width: auto; }
.cloud-drop { padding: 18px; border: 2px dashed #94a3b8; border-radius: 8px; background: #f8fafc; text-align: center; }
.cloud-drop[data-dragging] { border-color: #2563eb; background: #eff6ff; }
.cloud-files { margin: 0; padding-left: 22px; overflow-wrap: anywhere; }
.cloud-dialog-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.cloud-share-links { display: grid; gap: 8px; overflow-wrap: anywhere; }
.cloud-share-links > div { display: grid; grid-template-columns: minmax(0,1fr) auto; align-items: center; gap: 8px; }
.cloud-dialog progress { width: 100%; }
#cloud-preview-dialog { width: min(960px, calc(100% - 28px)); }
#cloud-preview-dialog h2 { overflow-wrap: anywhere; }
#cloud-preview-dialog audio, #cloud-preview-dialog video, #cloud-preview-dialog iframe { display:block;width:100%;margin-bottom:14px; }
#cloud-preview-dialog video { max-height:65vh; }
#cloud-preview-dialog iframe { height:65vh;border:0; }
.cloud-file-link { font-weight:600;color:#1d4ed8;text-decoration:none; }
.cloud-file-link:hover { text-decoration:underline; }
</style>"""

SHARE_PLAYER_STYLE = """<style>
* { box-sizing: border-box; }
body { margin: 0; padding: 24px; background: #f1f5f9; color: #17233a;
    font: 15px/1.5 system-ui, sans-serif; }
main { max-width: 820px; margin: 22px auto; }
.sal-share-header { padding: 20px 24px; background: linear-gradient(135deg,#0f172a,#1e3a8a);
    color: white; border-radius: 12px 12px 0 0; font-weight: 700; letter-spacing: .04em; }
.sal-share-card { background: white; padding: clamp(16px,4vw,30px); border-radius: 0 0 12px 12px;
    border: 1px solid #d6deea; }
h1 { line-height: 1.2; margin: 0 0 10px; overflow-wrap: anywhere; }
.sal-share-meta { color: #475569; margin: 0 0 18px; }
.sal-share-list { padding: 0; list-style: none; }
.sal-share-list li { margin-bottom: 10px; padding: 12px; border: 1px solid #d6deea; border-radius: 8px; }
.sal-share-list span { overflow-wrap: anywhere; }
.sal-share-links,.sal-player-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.sal-player { background: #111c30; border: 1px solid #23385d; border-radius: 10px;
    color: #e2e8f0; margin: 18px 0; overflow: hidden; }
.sal-player-controls { padding: 12px; }
.sal-player video { display: block; width: 100%; max-height: 70vh; background: #090f1c; }
.sal-player input { accent-color: #60a5fa; min-width: 0; }
.sal-player [data-cloud-seek] { flex: 1; min-width: 72px; }
.sal-player [data-cloud-volume] { width: 82px; }
.sal-player-status { padding: 0 12px 12px; margin: 0; }
.sal-share-button,.sal-player button { display: inline-block; border: 0; border-radius: 6px;
    background: #1d4ed8; color: white; font: inherit; padding: 8px 12px; text-decoration: none; cursor: pointer; }
.sal-share-button:hover,.sal-player button:hover { background: #1e40af; }
</style>"""


def media_content_type(name: str) -> str:
    return MEDIA_TYPES.get(Path(name).suffix.lower(), "")


def valid_cloud_filename(name: str) -> bool:
    return (name not in {"", ".", ".."} and len(name.encode()) <= 240
            and all(ord(char) >= 32 and char not in "/\\" for char in name))

def create_valid_office_file(filepath: str, ext: str):
    if ext == "docx":
        doc = Document()
        doc.add_paragraph("")
        doc.save(filepath)
    elif ext == "xlsx":
        wb = Workbook()
        wb.save(filepath)
    elif ext == "pptx":
        prs = Presentation()
        prs.slides.add_slide(prs.slide_layouts[6])
        prs.save(filepath)
    else:
        with open(filepath, "w", encoding="utf-8") as f:
            f.write("")

def user_has_cloud_access(item, user) -> bool:
    if not user:
        return False
    if user.role == "admin" or item.perm_type == "public" or item.owner == user.username:
        return True
    if item.perm_type == "group":
        u_groups = getattr(user, 'permission_group_names', None)
        if u_groups is None:
            u_groups = [g.strip() for g in (user.allowed_groups or user.department or "").split(",") if g.strip()]
        return item.allowed_group in u_groups
    if item.perm_type == "user":
        u_users = [u.strip() for u in (item.allowed_users or "").split(",") if u.strip()]
        return user.username in u_users
    return False

def render_cloud_listing(user, db: Session, CloudItem, folder_id: Optional[int], agency=False) -> str:
    items_query = db.query(CloudItem).filter(CloudItem.parent_id == folder_id).order_by(CloudItem.is_folder.desc(), CloudItem.name.asc()).all()

    rows = ""
    visible_count = 0
    for itm in items_query:
        if not user_has_cloud_access(itm, user):
            continue
        visible_count += 1
        size_str = f"{round((itm.file_size or 0) / 1024, 1)} KB" if not itm.is_folder else "Ordner"

        if itm.perm_type == "public":
            perm_badge = '<span class="badge bg-green">🌐 Öffentlich (Alle)</span>'
        elif itm.perm_type == "group":
            perm_badge = f'<span class="badge bg-purple">👥 Gruppe: {html.escape(itm.allowed_group or "")}</span>'
        elif itm.perm_type == "user":
            perm_badge = f'<span class="badge bg-blue">👤 Benutzer: {html.escape(itm.allowed_users or "")}</span>'
        else:
            perm_badge = f'<span class="badge bg-slate">🔒 Privat ({html.escape(itm.owner or "")})</span>'

        if itm.is_folder:
            name_html = f'<a href="/?tab=cloud&folder_id={itm.id}" style="font-weight:700;color:#0f172a;text-decoration:none;font-size:14px;">📁 {html.escape(itm.name)}</a>'
            primary_btn = f'<a href="/?tab=cloud&folder_id={itm.id}" class="btn btn-secondary" style="padding:4px 9px;font-size:11px;">📂 Öffnen</a>'
            dl_btn = ""
        else:
            ext = itm.name.rsplit(".", 1)[-1].lower() if "." in itm.name else ""
            media = media_content_type(itm.name)
            preview = "pdf" if ext == "pdf" else media.partition("/")[0]
            attributes = f' data-cloud-preview="{preview}" data-cloud-name="{html.escape(itm.name)}"' if agency and preview else ""
            if ext in OFFICE_EDIT_EXT:
                target = f"/cloud/edit/{itm.id}"
                primary_btn = f'<a href="{target}" class="btn" style="padding:4px 10px;font-size:11px;">✏️ In Euro-Office bearbeiten</a>'
            else:
                target = f"/cloud/preview/{itm.id}" if preview else f"/cloud/download/{itm.id}"
                primary_btn = (f'<a href="{target}"{attributes} class="btn btn-cyan" '
                               'style="padding:4px 10px;font-size:11px;">👁️ Ansehen</a>')
            name_html = f'<a href="{target}"{attributes} class="cloud-file-link">📄 {html.escape(itm.name)}</a>'
            dl_btn = f'<a href="/cloud/download/{itm.id}" class="btn btn-secondary" style="padding:4px 8px;font-size:11px;" title="Herunterladen">⬇</a>'

        if agency:
            share_btn = (f'<button type="button" class="btn-secondary" style="padding:4px 9px;font-size:11px;" '
                         f'data-cloud-share-id="{itm.id}" data-cloud-share-name="{html.escape(itm.name)}" '
                         f'data-cloud-can-view="{int(itm.is_folder or bool(media_content_type(itm.name)))}">🔗 Teilen</button>')
        elif itm.share_token:
            share_url = f"/cloud/share/{itm.share_token}"
            share_btn = f'''<button type="button" class="btn-emerald" style="padding:4px 9px;font-size:11px;" onclick="copyShareLink('{share_url}')">🔗 Link kopieren</button>'''
        else:
            share_btn = f'''
            <form method="post" action="/cloud/create_share" style="margin:0;display:inline;">
                <input type="hidden" name="item_id" value="{itm.id}">
                <button type="submit" class="btn-secondary" style="padding:4px 9px;font-size:11px;">🔗 Externer Link</button>
            </form>'''

        perm_edit = ""
        del_btn = ""
        if user.role == "admin" or itm.owner == user.username:
            del_btn = f'''
            <form method="post" action="/cloud/delete_item" onsubmit="return confirm('Wirklich löschen?');" style="margin:0;display:inline;">
                <input type="hidden" name="item_id" value="{itm.id}">
                <button type="submit" class="btn-danger" style="padding:4px 7px;font-size:11px;" title="Löschen">✖</button>
            </form>'''
            perm_edit = f'''
            <details style="margin-top:4px;font-size:11px;">
                <summary style="cursor:pointer;color:#2563eb;font-weight:600;">⚙️ Rechte ändern</summary>
                <form method="post" action="/cloud/update_perm" style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;background:#f8fafc;padding:6px;border-radius:4px;border:1px solid #cbd5e1;">
                    <input type="hidden" name="item_id" value="{itm.id}">
                    <select name="perm_type" style="font-size:11px;padding:3px;">
                        <option value="public" {'selected' if itm.perm_type=='public' else ''}>🌐 Öffentlich</option>
                        <option value="group" {'selected' if itm.perm_type=='group' else ''}>👥 Gruppe</option>
                        <option value="user" {'selected' if itm.perm_type=='user' else ''}>👤 Bestimmte User</option>
                        <option value="private" {'selected' if itm.perm_type=='private' else ''}>🔒 Privat</option>
                    </select>
                    <select name="allowed_group" style="font-size:11px;padding:3px;">
                        <option value="Technik01" {'selected' if itm.allowed_group=='Technik01' else ''}>Technik01</option>
                        <option value="Technik02" {'selected' if itm.allowed_group=='Technik02' else ''}>Technik02</option>
                        <option value="Support GPC (PC Billiger)" {'selected' if itm.allowed_group=='Support GPC (PC Billiger)' else ''}>Support GPC</option>
                        <option value="Support FBS (Softwarebilliger)" {'selected' if itm.allowed_group=='Support FBS (Softwarebilliger)' else ''}>Support FBS</option>
                    </select>
                    <input name="allowed_users" value="{html.escape(itm.allowed_users or '')}" placeholder="User (z.B. technik1,support)" style="font-size:11px;padding:3px;width:140px;">
                    <button type="submit" style="font-size:11px;padding:3px 7px;">OK</button>
                </form>
            </details>'''

        rows += f'''
        <tr>
            <td>{name_html}</td>
            <td>{size_str}</td>
            <td>{perm_badge}{perm_edit}</td>
            <td><b>👤 {html.escape(itm.owner or '-')}</b><br><small style="color:#64748b;">{itm.created_at.strftime('%d.%m.%Y %H:%M')}</small></td>
            <td>
                <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap;">
                    {primary_btn}
                    {dl_btn}
                    {share_btn}
                    {del_btn}
                </div>
            </td>
        </tr>'''

    return f'''
    <div class="card" id="cloud-listing">
        <h4 style="margin-bottom:8px;">📂 Ordnerinhalt ({visible_count} Einträge sichtbar)</h4>
        <table>
            <thead><tr><th>Name</th><th>Größe / Typ</th><th>Sichtbarkeit & Berechtigung</th><th>Erstellt von</th><th>Aktionen</th></tr></thead>
            <tbody>{rows or '<tr><td colspan="5" style="color:#64748b;text-align:center;padding:20px;">Dieser Ordner ist noch leer.</td></tr>'}</tbody>
        </table>
    </div>'''


def render_cloud_header(heading: str, breadcrumb_html: str, description: str = "", actions: str = "") -> str:
    subtitle = f'<div style="font-size:13px;color:#cbd5e1;">{html.escape(description)}</div>' if description else ""
    return f'''
    <header class="card" style="background:linear-gradient(135deg,#0f172a,#1e3a8a);color:#fff;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
            <div><h2 style="color:#fff;margin:0 0 4px;">📁 {html.escape(heading)}</h2>{subtitle}</div>
            {actions}
        </div>
        <nav aria-label="Ordnerpfad" style="background:#fff;color:#0f172a;padding:8px 14px;border-radius:6px;margin-top:12px;font-size:13px;overflow-wrap:anywhere;">
            📍 Pfad: {breadcrumb_html}
        </nav>
    </header>'''


def render_cloud_tab(request: Request, user, db: Session, CloudItem, User, folder_id: Optional[int], alert_html: str,
                     agency=False, group_names=None) -> str:
    os.makedirs(CLOUD_DIR, exist_ok=True)
    current_folder = db.query(CloudItem).filter_by(id=folder_id, is_folder=True).first() if folder_id else None

    crumbs = []
    curr = current_folder
    seen = set()
    while curr and curr.id not in seen and (not agency or user_has_cloud_access(curr, user)):
        crumbs.append((curr.id, curr.name))
        seen.add(curr.id)
        curr = db.query(CloudItem).filter_by(id=curr.parent_id, is_folder=True).first() if curr.parent_id else None
    crumbs.reverse()
    breadcrumb_html = '<a href="/?tab=cloud" style="text-decoration:none;color:#2563eb;font-weight:700;">🏠 Hauptverzeichnis (Root)</a>'
    for c_id, c_name in crumbs:
        breadcrumb_html += f' <span style="color:#94a3b8;">/</span> <a href="/?tab=cloud&folder_id={c_id}" style="text-decoration:none;color:#1e40af;font-weight:700;">📁 {html.escape(c_name)}</a>'

    back_btn = ""
    if current_folder:
        p_url = f"/?tab=cloud&folder_id={current_folder.parent_id}" if current_folder.parent_id else "/?tab=cloud"
        back_btn = f'<a href="{p_url}" class="btn btn-secondary" style="padding:6px 12px;font-size:12px;">⬅ Eine Ebene nach oben</a>'

    heading = "SAL Cloud" if agency else "GPC Mini-Cloud & Euro-Office Live-Editor"
    upload_form = (
        '<button type="button" class="btn-success" id="cloud-upload-open">⬆️ Dateien hochladen</button>'
        if agency else f'''
        <form method="post" action="/cloud/upload_file" enctype="multipart/form-data" style="display:flex;gap:8px;align-items:center;">
            <input type="hidden" name="parent_id" value="{folder_id or ''}">
            <input type="file" name="files" multiple required style="flex:1;background:#f8fafc;">
            <button type="submit" class="btn-success">⬆️ Datei(en) hochladen</button>
        </form>'''
    )

    return f'''
    {alert_html}
    {render_cloud_header(heading, breadcrumb_html, "Gemeinsame Dokumente (.docx, .xlsx, .pptx) in Echtzeit bearbeiten, Ordner verwalten & externe Links teilen", back_btn)}

    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:18px;">
        <div class="card" style="margin-bottom:0;">
            <h4 style="margin-bottom:10px;">📁 Neuen Ordner im aktuellen Pfad anlegen</h4>
            <form method="post" action="/cloud/create_folder" style="display:flex;flex-direction:column;gap:8px;">
                <input type="hidden" name="parent_id" value="{folder_id or ''}">
                <input name="name" placeholder="Ordnername (z.B. Reparatur-Anleitungen, Vorlagen)..." required>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
                    <select name="perm_type">
                        <option value="public">🌐 Öffentlich (Alle Mitarbeiter)</option>
                        <option value="group">👥 Nur bestimmte Gruppe</option>
                        <option value="user">👤 Nur bestimmte Benutzer</option>
                        <option value="private">🔒 Privat (Nur ich & Admin)</option>
                    </select>
                    <select name="allowed_group">
                        <option value="Technik01">Gruppe: Technik01</option>
                        <option value="Technik02">Gruppe: Technik02</option>
                        <option value="Support GPC (PC Billiger)">Gruppe: Support GPC</option>
                        <option value="Support FBS (Softwarebilliger)">Gruppe: Support FBS</option>
                    </select>
                </div>
                <input name="allowed_users" placeholder="Falls 'Bestimmte Benutzer': Namen mit Komma trennen (z.B. technik1, support)">
                <button type="submit" class="btn-cyan" style="justify-content:center;">+ Ordner anlegen</button>
            </form>
        </div>

        <div class="card" style="margin-bottom:0;">
            <h4 style="margin-bottom:10px;">📄 Neues Euro-Office Dokument erstellen oder Datei hochladen</h4>
            <form method="post" action="/cloud/create_file" style="display:flex;flex-direction:column;gap:8px;margin-bottom:12px;padding-bottom:12px;border-bottom:1px solid #e2e8f0;">
                <input type="hidden" name="parent_id" value="{folder_id or ''}">
                <div style="display:grid;grid-template-columns:1fr 150px auto;gap:8px;">
                    <input name="filename" placeholder="Dokumentname (z.B. Schichtplan_2026)..." required>
                    <select name="ext" style="font-weight:700;">
                        <option value="docx">📘 Word (.docx)</option>
                        <option value="xlsx">📗 Excel (.xlsx)</option>
                        <option value="pptx">📙 PowerPoint (.pptx)</option>
                    </select>
                    <button type="submit">+ Erstellen</button>
                </div>
            </form>
            {upload_form}
        </div>
    </div>

    {render_cloud_listing(user, db, CloudItem, folder_id, agency)}
    {render_cloud_dialogs(folder_id) if agency else ''}
    '''


def render_cloud_dialogs(folder_id: Optional[int]) -> str:
    return f'''
    {CLOUD_DIALOG_STYLE}
    <dialog class="cloud-dialog" id="cloud-preview-dialog" aria-labelledby="cloud-preview-heading">
        <h2 id="cloud-preview-heading"></h2>
        <p data-cloud-preview-status role="status" hidden></p>
        <div data-cloud-preview-content></div>
        <button type="button" class="btn-secondary" data-cloud-close>Schließen</button>
    </dialog>
    <p id="cloud-status" role="status" hidden></p>
    <dialog class="cloud-dialog" id="cloud-upload-dialog" aria-labelledby="cloud-upload-heading">
        <h2 id="cloud-upload-heading">Dateien hochladen</h2>
        <form action="/cloud/upload_file" method="post" enctype="multipart/form-data">
            <input type="hidden" name="parent_id" value="{folder_id or ""}">
            <label class="cloud-drop">
                Dateien hier ablegen oder auswählen
                <input type="file" name="files" multiple>
            </label>
            <ul class="cloud-files" hidden></ul>
            <progress max="100" hidden aria-label="Upload-Fortschritt"></progress>
            <p role="status" hidden></p>
            <div class="cloud-dialog-actions">
                <button type="submit" class="btn-success" disabled>Hochladen</button>
                <button type="button" class="btn-secondary" data-cloud-close>Schließen</button>
            </div>
        </form>
    </dialog>
    <dialog class="cloud-dialog" id="cloud-share-dialog" aria-labelledby="cloud-share-heading">
        <h2 id="cloud-share-heading">Freigabelink erstellen</h2>
        <form action="/cloud/create_share" method="post">
            <input type="hidden" name="item_id">
            <label>Eigener Link-Code (optional)
                <input name="custom_code" pattern="[a-zA-Z0-9_\\-]{{3,64}}" maxlength="64" autocomplete="off">
            </label>
            <small>3 bis 64 Zeichen aus A–Z, 0–9, Bindestrich und Unterstrich. Leer lassen für einen zufälligen Code.</small>
            <label><input type="checkbox" name="view_only" value="true"> Nur ansehen oder abspielen</label>
            <small id="cloud-share-view-hint" hidden>Für diese Datei ist nur eine Freigabe mit Download verfügbar.</small>
            <p role="status" hidden></p>
            <div class="cloud-dialog-actions">
                <button type="submit">Link erstellen</button>
                <button type="button" class="btn-secondary" data-cloud-close>Schließen</button>
            </div>
            <div class="cloud-share-links"></div>
        </form>
    </dialog>
    <script defer src="/cloud/ui.js"></script>
    '''


def render_media_player(name: str, media_url: str) -> str:
    tag = "video" if media_content_type(name).startswith("video/") else "audio"
    fullscreen = '<button type="button" data-cloud-fullscreen>Vollbild</button>' if tag == "video" else ""
    return f'''
    <div class="sal-player" data-cloud-player>
        <{tag} src="{html.escape(media_url)}" preload="metadata" playsinline></{tag}>
        <div class="sal-player-controls">
            <button type="button" data-cloud-play>Abspielen</button>
            <output data-cloud-time>0:00 / –</output>
            <input type="range" min="0" max="0" step="0.1" value="0" data-cloud-seek aria-label="Position" disabled>
            <input type="range" min="0" max="1" step="0.05" value="1" data-cloud-volume aria-label="Lautstärke">
            {fullscreen}
        </div>
        <p class="sal-player-status" role="status" hidden></p>
    </div>'''


def render_sal_share(item, token: str, view_only: bool, *, entries=None, target=None) -> str:
    token = quote(token, safe="")
    share_path = f"/cloud/share/{token}"
    title = html.escape(item.name)
    display = ""
    if entries is not None:
        rows = []
        for entry in entries:
            query = "?" + urlencode({"sub_id": entry.id})
            name = html.escape(entry.name)
            if media_content_type(entry.name):
                action = f'<a class="sal-share-button" href="{share_path}{query}">Abspielen</a>'
            elif view_only:
                action = '<span>Keine Vorschau verfügbar</span>'
            else:
                action = f'<a class="sal-share-button" href="/cloud/share_download/{token}{query}">Herunterladen</a>'
            rows.append(f'<li class="sal-share-links"><span>{name}</span>{action}</li>')
        display = '<ul class="sal-share-list">' + "".join(rows) + "</ul>" if rows else "<p>Dieser Ordner enthält keine Dateien.</p>"
    elif target is not None:
        title = html.escape(target.name)
        query = "?" + urlencode({"sub_id": target.id}) if item.is_folder else ""
        if item.is_folder:
            display += f'<p><a href="{share_path}">Zurück zum freigegebenen Ordner</a></p>'
        if media_content_type(target.name):
            display += render_media_player(target.name, f"/cloud/share_stream/{token}{query}")
        elif view_only:
            display += "<p>Für diese Datei ist keine Vorschau verfügbar. Bitte den Eigentümer um ein unterstütztes Format bitten.</p>"
        if not view_only:
            display += f'<a class="sal-share-button" href="/cloud/share_download/{token}{query}">Datei herunterladen</a>'

    label = "Ordnerfreigabe" if entries is not None else "Dateifreigabe"
    mode = " · Nur ansehen" if view_only else ""
    return f'''<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · SAL Cloud</title>{SHARE_PLAYER_STYLE}<script defer src="/cloud/ui.js"></script></head>
<body><main>
<header class="sal-share-header">SAL Cloud</header>
<section class="sal-share-card">
    <h1>{title}</h1>
    <p class="sal-share-meta">{label}{mode} · Freigegeben von {html.escape(item.owner or "SAL Agency")}</p>
    {display}
</section>
</main></body></html>'''
