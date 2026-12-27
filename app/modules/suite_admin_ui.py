"""Aufgeräumte, tabellarische Admin-, Benutzer- und Gruppen-Oberflächen mit Inline-AJAX & Dialog-Popups."""
import html
from typing import List, Tuple


ADMIN_UI_STYLE = """
<style>
.admin-head-bar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
    margin-bottom: 14px;
}
.admin-head-bar h2, .admin-head-bar h3 { margin: 0; }
.admin-head-sub { font-size: 12.5px; color: #64748b; margin-top: 3px; }
.admin-toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-bottom: 12px;
}
.admin-toolbar input[type="search"],
.admin-toolbar select {
    padding: 7px 10px;
    border: 1px solid #cbd5e1;
    border-radius: 7px;
    background: #fff;
    font-size: 13px;
}
.admin-toolbar input[type="search"] { min-width: 220px; flex: 1; max-width: 360px; }
.admin-table-wrap { overflow-x: auto; border: 1px solid #e2e8f0; border-radius: 10px; background: #fff; }
.admin-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
}
.admin-table th {
    background: #f8fafc;
    color: #334155;
    font-size: 11.5px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 10px 10px;
    border-bottom: 1px solid #e2e8f0;
    text-align: left;
    white-space: nowrap;
}
.admin-table td {
    padding: 9px 10px;
    border-bottom: 1px solid #f1f5f9;
    vertical-align: top;
}
.admin-table tbody tr:hover { background: #f8fafc; }
.admin-table tbody tr.row-dirty { background: #fefce8; }
.admin-table input[type="text"],
.admin-table input[type="password"],
.admin-table select {
    width: 100%;
    min-width: 115px;
    padding: 6px 8px;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    font-size: 12.5px;
    background: #fff;
    box-sizing: border-box;
}
.admin-inline-details {
    border: 1px solid #e2e8f0;
    border-radius: 7px;
    background: #f8fafc;
    padding: 4px 8px;
    min-width: 165px;
}
.admin-inline-details summary {
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
    color: #1e293b;
    user-select: none;
    list-style: none;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
}
.admin-inline-details summary::-webkit-details-marker { display: none; }
.admin-inline-details[open] summary { margin-bottom: 6px; padding-bottom: 4px; border-bottom: 1px solid #e2e8f0; }
.admin-chip-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    max-width: 340px;
}
.admin-chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    padding: 5px 10px;
    border-radius: 7px;
    font-size: 12.5px;
    font-weight: 500;
    color: #1e293b;
    cursor: pointer;
    white-space: nowrap;
    user-select: none;
    transition: background 0.15s, border-color 0.15s;
}
.admin-chip:hover {
    background: #eff6ff;
    border-color: #93c5fd;
}
.admin-chip:has(input:checked) {
    background: #eff6ff;
    border-color: #2563eb;
    color: #1e3a8a;
}
.admin-chip input,
.admin-chip input[type="checkbox"],
.admin-chip input[type="radio"] {
    width: 15px !important;
    height: 15px !important;
    min-width: 15px !important;
    padding: 0 !important;
    margin: 0 !important;
    border: 0 !important;
    border-radius: 4px !important;
    flex: 0 0 auto;
    accent-color: #2563eb;
    cursor: pointer;
}
.admin-row-actions {
    display: flex;
    gap: 6px;
    align-items: center;
    flex-wrap: nowrap;
}
.admin-status-out {
    display: block;
    font-size: 11px;
    margin-top: 4px;
    min-height: 15px;
    color: #15803d;
    font-weight: 600;
}
.admin-status-out[data-failed="true"] { color: #dc2626; }
dialog.sal-modal {
    width: min(680px, 94vw);
    max-height: 90vh;
    border: 1px solid #cbd5e1;
    border-radius: 14px;
    padding: 0;
    background: #fff;
    color: #0f172a;
    box-shadow: 0 20px 50px rgba(15, 23, 42, 0.35);
    overflow: hidden;
}
dialog.sal-modal::backdrop {
    background: rgba(15, 23, 42, 0.55);
    backdrop-filter: blur(2px);
}
.sal-modal-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 14px 20px;
    background: #0f172a;
    color: #fff;
}
.sal-modal-head h3 { margin: 0; font-size: 16px; color: #fff; }
.sal-modal-close {
    background: transparent;
    border: 0;
    color: #cbd5e1;
    font-size: 20px;
    cursor: pointer;
    padding: 2px 8px;
    border-radius: 6px;
}
.sal-modal-close:hover { background: rgba(255,255,255,0.12); color: #fff; }
.sal-modal-body {
    padding: 18px 20px;
    max-height: calc(90vh - 60px);
    overflow-y: auto;
}
.sal-modal-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 12px;
    margin-bottom: 12px;
}
.sal-modal-field > label {
    display: block;
    font-size: 12px;
    font-weight: 700;
    color: #334155;
    margin-bottom: 6px;
}
.sal-modal-field input:not([type="checkbox"]):not([type="radio"]),
.sal-modal-field select {
    width: 100%;
    padding: 8px 10px;
    border: 1px solid #cbd5e1;
    border-radius: 7px;
    font-size: 13px;
    box-sizing: border-box;
}
.sal-modal-field label.admin-chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    margin-bottom: 0;
    font-weight: 500;
}
.sal-modal-footer {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: 8px;
    margin-top: 16px;
    padding-top: 12px;
    border-top: 1px solid #e2e8f0;
}
#sal-admin-toast {
    position: fixed;
    right: 20px;
    bottom: 20px;
    z-index: 9999;
    padding: 10px 16px;
    border-radius: 10px;
    background: #0f172a;
    color: #fff;
    font-size: 13px;
    font-weight: 600;
    box-shadow: 0 10px 26px rgba(15, 23, 42, 0.35);
    opacity: 0;
    transform: translateY(10px);
    pointer-events: none;
    transition: opacity 0.2s, transform 0.2s;
}
#sal-admin-toast.visible { opacity: 1; transform: translateY(0); }
#sal-admin-toast[data-state="ok"] { background: #15803d; }
#sal-admin-toast[data-state="error"] { background: #dc2626; }
</style>
"""


def render_access_tabs(active):
    tabs = (
        ("users", "/?tab=admin&amp;sec=users", "👥 Benutzerverwaltung"),
        ("groups", "/admin/groups", "🗂️ Gruppenverwaltung"),
        ("user", "/admin/rights/user", "🔐 Benutzerrechte"),
        ("group", "/admin/rights/group", "🔐 Gruppenrechte"),
    )
    links = "".join(
        f'<a href="{href}"' + (' class="active" aria-current="page"' if key == active else '') + f'>{label}</a>'
        for key, href, label in tabs
    )
    return f'<nav class="agency-section-menu" aria-label="Benutzer und Rechte">{links}</nav>'


def render_admin_users_section(
    db,
    User,
    PermissionGroup,
    PermissionGroupMember,
    header_menu_tabs: List[Tuple[str, str]],
    chat_channels: List[str],
    agency_mode: bool,
    artist_table=None,
    artist_managers=None,
) -> str:
    """Rendert die aufgeräumte Benutzerverwaltung als Inline-AJAX-Tabelle + Erstellen-Popup."""
    users = db.query(User).order_by(User.id).all()
    permission_groups = (
        db.query(PermissionGroup).order_by(PermissionGroup.name).all() if agency_mode else []
    )
    members_by_user = {}
    if agency_mode:
        for row in db.query(PermissionGroupMember).all():
            members_by_user.setdefault(row.user_id, set()).add(row.group_id)

    artists = []
    artists_by_user = {}
    if agency_mode and artist_table is not None and artist_managers is not None:
        artists = db.execute(artist_table.select().order_by(artist_table.c.name, artist_table.c.id)).all()
        for row in db.execute(artist_managers.select()):
            artists_by_user.setdefault(row.user_id, set()).add(row.artist_id)

    def artist_fields(selected, form_id=""):
        if not artists:
            return "<small>Noch keine Künstlerprofile vorhanden.</small>"
        form_attr = f' form="{form_id}"' if form_id else ""
        fields = "".join(
            f'<label class="admin-chip"><input type="checkbox" name="artist_ids" value="{artist.id}"{form_attr}'
            f'{" checked" if artist.id in selected else ""}> {html.escape(artist.name)}</label>'
            for artist in artists
        )
        return f'<input type="hidden" name="artist_ids" value="0"{form_attr}><div class="admin-chip-grid">{fields}</div>'

    rows_html = ""
    for u in users:
        fid = f"user-row-form-{u.id}"
        u_views = {v.strip() for v in (u.allowed_views or "").split(",") if v.strip()}
        u_grps = {g.strip() for g in (u.allowed_groups or "").split(",") if g.strip()}
        u_perm_ids = members_by_user.get(u.id, set())

        active_views_count = sum(1 for tid, _ in header_menu_tabs if tid in u_views)
        view_chips = "".join(
            f'<label class="admin-chip">'
            f'<input form="{fid}" type="checkbox" name="views_list" value="{html.escape(tid)}" {"checked" if tid in u_views else ""}>'
            f' {tlbl}</label>'
            for tid, tlbl in header_menu_tabs
        )
        views_cell = (
            f'<details class="admin-inline-details">'
            f'<summary><span>📑 Menüs</span><span class="badge bg-blue">{active_views_count}/{len(header_menu_tabs)}</span></summary>'
            f'<div class="admin-chip-grid">{view_chips}</div>'
            f'</details>'
        )

        if agency_mode:
            grp_chips = "".join(
                f'<label class="admin-chip">'
                f'<input form="{fid}" type="checkbox" name="permission_groups" value="{g.id}" {"checked" if g.id in u_perm_ids else ""}>'
                f' {html.escape(g.name)}</label>'
                for g in permission_groups
            )
            groups_cell = (
                f'<details class="admin-inline-details">'
                f'<summary><span>👥 Gruppen</span><span class="badge bg-purple">{len(u_perm_ids)}</span></summary>'
                f'<div class="admin-chip-grid">{grp_chips or "<small>Keine Gruppen angelegt</small>"}</div>'
                f'</details>'
            )
        else:
            grp_chips = "".join(
                f'<label class="admin-chip">'
                f'<input form="{fid}" type="checkbox" name="groups_list" value="{html.escape(ch)}" {"checked" if ch in u_grps else ""}>'
                f' {html.escape(ch)}</label>'
                for ch in chat_channels
            )
            groups_cell = (
                f'<input form="{fid}" type="text" name="department" value="{html.escape(u.department or "Technik01")}" placeholder="Abteilung" style="margin-bottom:5px;">'
                f'<details class="admin-inline-details">'
                f'<summary><span>💬 Chat-Gruppen</span><span class="badge bg-blue">{len(u_grps)}</span></summary>'
                f'<div class="admin-chip-grid">{grp_chips}</div>'
                f'</details>'
            )

        del_form = (
            f'<form method="post" action="/admin/delete_user" data-admin-ajax '
            f'data-confirm="Benutzer {html.escape(u.username, quote=True)} wirklich endgültig löschen?" '
            f'data-success-msg="Benutzer gelöscht" style="margin:0;">'
            f'<input type="hidden" name="user_id" value="{u.id}">'
            f'<button type="submit" class="btn-danger" style="padding:6px 9px;font-size:12px;" title="Benutzer löschen">✖</button>'
            f'</form>'
            if u.role != "admin"
            else '<span class="badge bg-slate" title="Admin-Konten sind geschützt">🔒</span>'
        )

        role_badge = "👑 Admin" if u.role == "admin" else ("✏️ Bearbeiter" if u.role == "edit" else "👁️ Lesen")
        display_sub = (
            f'<div style="font-size:11px;color:#64748b;margin-top:2px;">{html.escape(u.display_name)}</div>'
            if getattr(u, "display_name", None) and u.display_name != u.username
            else ""
        )

        artist_cell = ""
        if agency_mode:
            selected = artists_by_user.get(u.id, set())
            assigned = ", ".join(artist.name for artist in artists if artist.id in selected)
            artist_cell = (f'<td><details><summary>{html.escape(assigned or "Profile zuordnen")}</summary>'
                           f'{artist_fields(selected, fid)}</details></td>')
        rows_html += f"""
        <tr data-filter-row data-role="{html.escape(u.role or 'edit')}">
            <td style="white-space:nowrap;">
                <b>#{u.id}</b>
                <form id="{fid}" method="post" action="/admin/update_user" data-admin-ajax data-success-msg="Benutzer gespeichert" style="display:none;">
                    <input type="hidden" name="user_id" value="{u.id}">
                </form>
            </td>
            <td style="min-width:155px;">
                <input form="{fid}" type="text" name="username" value="{html.escape(u.username)}" required style="font-weight:700;" aria-label="Benutzername">
                {display_sub}
            </td>
            <td style="min-width:130px;">
                <select form="{fid}" name="role" aria-label="Rolle für {html.escape(u.username)}">
                    <option value="edit" {'selected' if u.role == 'edit' else ''}>✏️ Bearbeiter (edit)</option>
                    <option value="view" {'selected' if u.role == 'view' else ''}>👁️ Nur Lesen (view)</option>
                    <option value="admin" {'selected' if u.role == 'admin' else ''}>👑 Admin</option>
                </select>
                <div style="font-size:11px;color:#64748b;margin-top:2px;">{role_badge}</div>
            </td>
            <td>{groups_cell}</td>
            <td>{views_cell}</td>
            {artist_cell}
            <td style="min-width:140px;">
                <input form="{fid}" type="password" name="new_password" placeholder="Leer = unverändert" autocomplete="new-password" aria-label="Neues Passwort">
            </td>
            <td style="white-space:nowrap;">
                <div class="admin-row-actions">
                    <button form="{fid}" type="submit" class="btn-success" style="padding:6px 11px;font-size:12px;">💾 Speichern</button>
                    {del_form}
                </div>
                <output class="admin-status-out" data-admin-status data-admin-status-for="{fid}"></output>
            </td>
        </tr>
        """

    new_view_chips = "".join(
        f'<label class="admin-chip">'
        f'<input type="checkbox" name="views_list" value="{html.escape(tid)}" {"" if tid == "shop" else "checked"}>'
        f' {tlbl}</label>'
        for tid, tlbl in header_menu_tabs
    )
    if agency_mode:
        new_grp_html = (
            '<div class="admin-chip-grid">'
            + "".join(
                f'<label class="admin-chip"><input type="checkbox" name="permission_groups" value="{g.id}"> {html.escape(g.name)}</label>'
                for g in permission_groups
            )
            + "</div>"
            if permission_groups
            else '<small style="color:#64748b;">Noch keine Gruppen vorhanden.</small>'
        )
    else:
        new_grp_html = (
            '<div class="admin-chip-grid">'
            + "".join(
                f'<label class="admin-chip"><input type="checkbox" name="groups_list" value="{html.escape(ch)}" {"checked" if ch == "Technik01" else ""}> {html.escape(ch)}</label>'
                for ch in chat_channels
            )
            + "</div>"
        )

    dept_field = (
        ""
        if agency_mode
        else """
        <div class="sal-modal-field">
            <label>Abteilung</label>
            <select name="department">
                <option value="Technik01">Technik01</option>
                <option value="Technik02">Technik02</option>
                <option value="Support GPC (PC Billiger)">Support GPC (PC Billiger)</option>
                <option value="Support FBS (Softwarebilliger)">Support FBS (Softwarebilliger)</option>
                <option value="Lager / Versand">Lager / Versand</option>
                <option value="Personalabteilung">Personalabteilung</option>
                <option value="IT / Admin">IT / Admin</option>
            </select>
        </div>"""
    )

    section_tabs = render_access_tabs("users") if agency_mode else ""

    artist_header = "<th>Künstlerprofile</th>" if agency_mode else ""
    new_artist_field = (f'<div class="sal-modal-field"><label>Künstlerprofile</label>{artist_fields(set())}</div>'
                        if agency_mode else "")
    empty_row = f'<tr><td colspan="{8 if agency_mode else 7}" style="text-align:center;color:#64748b;padding:24px;">Keine Benutzer vorhanden.</td></tr>'
    return f"""
    {section_tabs}
    <div id="admin-users-panel" data-admin-refresh>
        <div class="card">
            <div class="admin-head-bar">
                <div>
                    <h3 style="margin:0;">👥 Benutzerverwaltung (<span data-filter-count="users-tbody">{len(users)}</span>/{len(users)})</h3>
                    <div class="admin-head-sub">Direkt in der Tabelle bearbeiten und per AJAX ohne Seiten-Reload speichern.</div>
                </div>
                <button type="button" class="btn-success" data-dialog-open="dlg-create-user" style="padding:9px 15px;font-size:13px;">＋ Neuer Benutzer</button>
            </div>

            <div class="admin-toolbar">
                <input id="users-search-inp" type="search" data-admin-search="users-tbody" placeholder="🔍 Benutzer suchen …" aria-label="Benutzer suchen">
                <select id="users-role-sel" data-admin-role-filter="users-tbody" aria-label="Nach Rolle filtern">
                    <option value="">Alle Rollen</option>
                    <option value="admin">👑 Admin</option>
                    <option value="edit">✏️ Bearbeiter</option>
                    <option value="view">👁️ Nur Lesen</option>
                </select>
            </div>

            <div class="admin-table-wrap">
                <table class="admin-table">
                    <thead>
                        <tr>
                            <th style="width:54px;">ID</th>
                            <th>Benutzername</th>
                            <th>Rolle</th>
                            <th>{"Gruppen" if agency_mode else "Abteilung & Chat"}</th>
                            <th>{"Bisherige Menüs" if agency_mode else "Erlaubte Menüs"}</th>
                            {artist_header}
                            <th>Passwort ändern</th>
                            <th>Aktionen</th>
                        </tr>
                    </thead>
                    <tbody id="users-tbody">
                        {rows_html or empty_row}
                    </tbody>
                </table>
            </div>
        </div>

        <dialog id="dlg-create-user" class="sal-modal" aria-labelledby="dlg-create-user-title">
            <div class="sal-modal-head">
                <h3 id="dlg-create-user-title">➕ Neuen Benutzer anlegen</h3>
                <button type="button" class="sal-modal-close" data-dialog-close aria-label="Schließen">×</button>
            </div>
            <div class="sal-modal-body">
                <form method="post" action="/admin/add_user" data-admin-ajax data-admin-reset data-refresh-target="admin-users-panel" data-success-msg="Neuer Benutzer angelegt">
                    <div class="sal-modal-grid">
                        <div class="sal-modal-field">
                            <label>Benutzername *</label>
                            <input name="username" placeholder="z. B. max.muster" required autocomplete="off">
                        </div>
                        <div class="sal-modal-field">
                            <label>Start-Passwort *</label>
                            <input type="password" name="password" placeholder="Mindestens 8 Zeichen …" required autocomplete="new-password">
                        </div>
                        <div class="sal-modal-field">
                            <label>Rolle</label>
                            <select name="role">
                                <option value="edit">✏️ Bearbeiter (edit)</option>
                                <option value="view">👁️ Nur Lesen (view)</option>
                                <option value="admin">👑 Admin</option>
                            </select>
                        </div>
                        {dept_field}
                    </div>

                    <div class="sal-modal-field" style="margin-bottom:12px;">
                        <label>📑 Sichtbare Menüs</label>
                        <div class="admin-chip-grid" style="max-width:none;">{new_view_chips}</div>
                    </div>

                    <div class="sal-modal-field">
                        <label>{"👥 Gruppen" if agency_mode else "💬 Chat-Gruppen"}</label>
                        {new_grp_html}
                    </div>
                    {new_artist_field}

                    <div class="sal-modal-footer">
                        <output class="admin-status-out" data-admin-status style="margin-right:auto;"></output>
                        <button type="button" class="btn-secondary" data-dialog-close>Abbrechen</button>
                        <button type="submit" class="btn-success">＋ Benutzer erstellen</button>
                    </div>
                </form>
            </div>
        </dialog>
    </div>
    """


def render_admin_groups_page(db, User, PermissionGroup, PermissionGroupMember) -> str:
    """Rendert die aufgeräumte Gruppenverwaltung als Inline-AJAX-Tabelle + Erstellen-Popup."""
    users = db.query(User).order_by(User.username).all()
    groups = db.query(PermissionGroup).order_by(PermissionGroup.name).all()
    members_by_group = {}
    for row in db.query(PermissionGroupMember).all():
        members_by_group.setdefault(row.group_id, set()).add(row.user_id)

    rows_html = ""
    for group in groups:
        fid = f"group-row-form-{group.id}"
        member_ids = members_by_group.get(group.id, set())
        member_chips = "".join(
            f'<label class="admin-chip">'
            f'<input form="{fid}" type="checkbox" name="members" value="{u.id}" {"checked" if u.id in member_ids else ""}>'
            f' {html.escape(u.username)}</label>'
            for u in users
        )
        rows_html += f"""
        <tr data-filter-row>
            <td style="white-space:nowrap;">
                <b>#{group.id}</b>
                <form id="{fid}" method="post" action="/admin/groups/save" data-admin-ajax data-success-msg="Gruppe gespeichert" style="display:none;">
                    <input type="hidden" name="group_id" value="{group.id}">
                </form>
            </td>
            <td style="min-width:200px;">
                <input form="{fid}" type="text" name="name" value="{html.escape(group.name, quote=True)}" maxlength="100" required style="font-weight:700;" aria-label="Gruppenname">
            </td>
            <td>
                <details class="admin-inline-details" open>
                    <summary><span>👤 Mitglieder</span><span class="badge bg-purple">{len(member_ids)}/{len(users)}</span></summary>
                    <div class="admin-chip-grid" style="max-width:none;">{member_chips or "<small>Keine Benutzer vorhanden</small>"}</div>
                </details>
            </td>
            <td style="white-space:nowrap;">
                <div class="admin-row-actions">
                    <button form="{fid}" type="submit" class="btn-success" style="padding:6px 11px;font-size:12px;">💾 Speichern</button>
                    <form method="post" action="/admin/groups/delete" data-admin-ajax
                          data-confirm="Gruppe {html.escape(group.name, quote=True)} wirklich löschen?"
                          data-success-msg="Gruppe gelöscht" style="margin:0;">
                        <input type="hidden" name="group_id" value="{group.id}">
                        <button type="submit" class="btn-danger" style="padding:6px 9px;font-size:12px;" title="Gruppe löschen">✖</button>
                    </form>
                </div>
                <output class="admin-status-out" data-admin-status data-admin-status-for="{fid}"></output>
            </td>
        </tr>
        """

    new_member_chips = "".join(
        f'<label class="admin-chip"><input type="checkbox" name="members" value="{u.id}"> {html.escape(u.username)}</label>'
        for u in users
    )

    return f"""
    {ADMIN_UI_STYLE}
    {render_access_tabs("groups")}
    <div id="admin-groups-panel" data-admin-refresh>
        <div class="card">
            <div class="admin-head-bar">
                <div>
                    <h2 style="margin:0;">🗂️ Gruppenverwaltung (<span data-filter-count="groups-tbody">{len(groups)}</span>/{len(groups)})</h2>
                    <div class="admin-head-sub">Gruppen steuern u. a. Cloud-Freigaben und Chat-Zugriffe. Änderungen direkt in der Tabelle per AJAX speichern.</div>
                </div>
                <button type="button" class="btn-success" data-dialog-open="dlg-create-group" style="padding:9px 15px;font-size:13px;">＋ Neue Gruppe</button>
            </div>

            <div class="admin-toolbar">
                <input id="groups-search-inp" type="search" data-admin-search="groups-tbody" placeholder="🔍 Gruppe oder Mitglied suchen …" aria-label="Gruppen suchen">
            </div>

            <div class="admin-table-wrap">
                <table class="admin-table">
                    <thead>
                        <tr>
                            <th style="width:54px;">ID</th>
                            <th>Gruppenname</th>
                            <th>Mitglieder</th>
                            <th style="width:160px;">Aktionen</th>
                        </tr>
                    </thead>
                    <tbody id="groups-tbody">
                        {rows_html or '<tr><td colspan="4" style="text-align:center;color:#64748b;padding:24px;">Noch keine Gruppen angelegt.</td></tr>'}
                    </tbody>
                </table>
            </div>
        </div>

        <dialog id="dlg-create-group" class="sal-modal" aria-labelledby="dlg-create-group-title">
            <div class="sal-modal-head">
                <h3 id="dlg-create-group-title">➕ Neue Gruppe erstellen</h3>
                <button type="button" class="sal-modal-close" data-dialog-close aria-label="Schließen">×</button>
            </div>
            <div class="sal-modal-body">
                <form method="post" action="/admin/groups/save" data-admin-ajax data-admin-reset data-refresh-target="admin-groups-panel" data-success-msg="Neue Gruppe erstellt">
                    <input type="hidden" name="group_id" value="0">
                    <div class="sal-modal-field" style="margin-bottom:12px;">
                        <label>Gruppenname *</label>
                        <input name="name" maxlength="100" placeholder="z. B. Redaktion" required>
                    </div>
                    <div class="sal-modal-field">
                        <label>👤 Mitglieder (optional)</label>
                        <div class="admin-chip-grid" style="max-width:none;">{new_member_chips or "<small>Keine Benutzer vorhanden</small>"}</div>
                    </div>
                    <div class="sal-modal-footer">
                        <output class="admin-status-out" data-admin-status style="margin-right:auto;"></output>
                        <button type="button" class="btn-secondary" data-dialog-close>Abbrechen</button>
                        <button type="submit" class="btn-success">＋ Gruppe erstellen</button>
                    </div>
                </form>
            </div>
        </dialog>
    </div>
    <script src="/admin/admin-ajax.js" defer></script>
    """
