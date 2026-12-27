"""Zentrale Rechteprofile für Navigation und Zugriff in der SAL Agency.

Vorrangregel:
1. Individuelle Benutzerrechte haben immer Vorrang vor Gruppenrechten.
2. Ist kein individuelles Benutzer-Rechteprofil festgelegt, werden die Rechte aller
   zugeordneten Gruppen zusammengeführt (Gruppenrechte).
"""

import json
from html import escape

from fastapi import HTTPException

from modules.suite_admin_ui import render_access_tabs


SERVICES = (
    ("cloud", "/agency/my-services/cloud", "☁️ Meine Cloud"),
    ("calendar", "/agency/my-services/calendar", "📅 Meine Kalender"),
    ("contacts", "/agency/my-services/contacts", "📇 Mein Adressbuch"),
    ("passwords", "/agency/my-services/passwords", "🔐 Passwortmanager"),
    ("bookmarks", "/agency/bookmarks", "🔖 Lesezeichen"),
    ("notes", "/agency/notes", "📝 Meine Notizen"),
    ("tasks", "/agency/tasks", "📋 Meine Aufgaben"),
    ("remote", "/agency/remote", "🖥️ Fernwartung"),
)

SERVICE_PATHS = {
    "cloud": ("/agency/private-cloud", "/cloud"),
    "calendar": ("/agency/calendar",),
    "contacts": ("/agency/contacts",),
    "passwords": ("/agency/passwords",),
    "bookmarks": ("/agency/bookmarks",),
    "notes": ("/agency/notes",),
    "tasks": ("/agency/tasks", "/tasks", "/api/tasks", "/api/live/tasks"),
    "remote": ("/agency/remote", "/RDP", "/rdp"),
}

PLATFORM_SUBKEYS = ("sal-videos", "sal-music", "sal-social")

APP_PATHS = {
    "news": ("/agency/posts",),
    "artists": ("/agency/artists", "/agency/artist"),
    "cameras": ("/agency/cameras", "/api/cameras", "/camera", "/cameras"),
    "platforms": ("/agency/platforms", "/agency/plattformen"),
    "sal-videos": ("/agency/video-login",),
    "sal-music": ("/agency/music-login",),
    "sal-social": ("/agency/social-login",),
    "sal-mail": ("/agency/sal-mail", "/SALMail"),
    "front-pages": ("/agency/front-pages", "/agency/front-page", "/agency/admin/website"),
}

DIMENSIONS = ("apps", "services", "chats")


def profile_key(kind, subject_id):
    return f"agency.rights.{kind}.{subject_id}"


def read_profile(db, Setting, kind, subject_id):
    row = db.get(Setting, profile_key(kind, subject_id))
    return json.loads(row.value) if row else None


def remove_group(db, Setting, group_id):
    db.query(Setting).filter_by(key=profile_key("group", group_id)).delete()
    for row in db.query(Setting).filter(Setting.key.like("agency.rights.%")):
        profile = json.loads(row.value)
        if group_id in profile.get("chats", []):
            profile["chats"].remove(group_id)
            row.value = json.dumps(profile)


def resolve_group_rights(db, Setting, member_ids):
    if not member_ids:
        return None
    keys = [profile_key("group", group_id) for group_id in member_ids]
    profiles = [json.loads(row.value) for row in db.query(Setting).filter(Setting.key.in_(keys))]
    if not profiles:
        return None
    return {dimension: set().union(*(profile.get(dimension, ()) for profile in profiles)) for dimension in DIMENSIONS}


def resolve_rights(db, Setting, user_id, member_ids):
    """Individuelle Benutzerrechte haben Vorrang; sonst greifen die zusammengeführten Gruppenrechte."""
    individual = read_profile(db, Setting, "user", user_id)
    if individual is not None:
        return {dimension: set(individual.get(dimension, ())) for dimension in DIMENSIONS}
    return resolve_group_rights(db, Setting, member_ids)


def check_path(path, rights, applications):
    for service, href, _ in SERVICES:
        if path == href or any(path == prefix or path.startswith(prefix + "/") for prefix in SERVICE_PATHS[service]):
            if service == "cloud" and path.startswith("/agency/private-cloud/markdown/") and "notes" in rights["services"]:
                return
            if service not in rights["services"]:
                raise HTTPException(403, "Kein Zugriff auf diesen persönlichen Dienst.")
            return

    allowed_apps = set(rights["apps"])
    if "platforms" in allowed_apps:
        allowed_apps.update(PLATFORM_SUBKEYS)
    elif allowed_apps.intersection(PLATFORM_SUBKEYS):
        allowed_apps.add("platforms")

    for app, _ in applications:
        prefixes = ("/agency/" + app, *APP_PATHS.get(app, ()))
        if any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes):
            if app not in allowed_apps:
                raise HTTPException(403, "Kein Zugriff auf dieses Modul.")
            return


def render_rights_editor(
    kind,
    subjects,
    subject_id,
    profile,
    applications,
    groups,
    notice,
    inherited_profile=None,
    inherited_group_names=None,
):
    url = f"/admin/rights/{kind}"
    is_user = kind == "user"
    title = "🔐 Benutzerrechte (Individuell)" if is_user else "👥 Gruppenrechte"
    tabs = render_access_tabs(kind)
    if not subjects:
        return f'{tabs}<div class="card"><h2>{title}</h2><p>Keine Einträge vorhanden.</p></div>'

    options = "".join(
        f'<option value="{item.id}"{" selected" if item.id == subject_id else ""}>'
        f'{escape(item.username if is_user else item.name)}</option>'
        for item in subjects
    )
    action = ("↩ Individuelle Rechte entfernen (Gruppenrechte übernehmen)" if is_user else "Rechteprofil entfernen") if profile is not None else ""
    hint = (
        "Individuelle Benutzerrechte haben immer Vorrang vor Gruppenrechten. "
        "Wenn kein individuelles Profil gespeichert ist, gelten automatisch die Rechte der zugewiesenen Gruppen."
        if is_user
        else "Berechtigungen mehrerer Gruppen werden zusammengeführt. Individuelle Benutzerrechte haben immer Vorrang."
    )
    if is_user:
        if profile is not None:
            status = '<span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#dbeafe;color:#1d4ed8;font-weight:700;font-size:12.5px">🔐 Individuelle Benutzerrechte aktiv (überschreiben Gruppenrechte)</span>'
        else:
            grp_str = ", ".join(inherited_group_names or [])
            if inherited_profile is not None:
                status = f'<span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#dcfce7;color:#15803d;font-weight:700;font-size:12.5px">👥 Gruppenrechte aktiv (geerbt von: {escape(grp_str or "Gruppen")})</span>'
            else:
                status = '<span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#f1f5f9;color:#475569;font-weight:700;font-size:12.5px">Keine Gruppenrechte hinterlegt (Standardzugriff)</span>'
    else:
        status = (
            '<span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#dcfce7;color:#15803d;font-weight:700;font-size:12.5px">✓ Gruppen-Rechteprofil aktiv</span>'
            if profile is not None
            else '<span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#f1f5f9;color:#475569;font-weight:700;font-size:12.5px">Noch kein Gruppen-Rechteprofil gespeichert</span>'
        )

    message = f'<p class="alert" role="status">{escape(notice)}</p>' if notice else ""
    effective = profile if profile is not None else (inherited_profile or dict.fromkeys(DIMENSIONS, ()))

    def panel(ptitle, field, choices):
        fields = "".join(
            f'<label class="admin-chip"><input type="checkbox" name="{field}" value="{escape(str(key), quote=True)}"'
            f'{" checked" if key in effective.get(field, ()) else ""}> {escape(label)}</label>'
            for key, label in choices
        )
        return (
            f'<fieldset class="card" data-rgroup="{field}">'
            f'<legend>{ptitle} '
            f'<button type="button" class="rights-mini-btn" onclick="toggleRightsGroup(\'{field}\', true)">Alle</button> '
            f'<button type="button" class="rights-mini-btn" onclick="toggleRightsGroup(\'{field}\', false)">Keine</button>'
            f'</legend>'
            f'<div class="rights-options">{fields or "Keine Einträge vorhanden."}</div></fieldset>'
        )

    reset = f'<button name="reset" value="true" class="btn-secondary">{action}</button>' if action else ""
    return f"""
    {tabs}{message}
    <section class="card">
        <h2>{title}</h2><p style="color:#475569">{hint}</p>
        <form method="get" action="{url}" style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:10px 0">
            <label style="display:flex;gap:8px;align-items:center;margin:0">{'Benutzer' if is_user else 'Gruppe'} <select name="subject_id" onchange="this.form.submit()">{options}</select></label>
            <button type="submit">Anzeigen</button>
        </form>
        <p style="margin:8px 0 0">{status}</p>
    </section>
    <style>
      .rights-grid {{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}}
      .rights-grid fieldset {{min-width:0;margin:0}}
      .rights-grid fieldset:first-child {{grid-column:1/-1}}
      .rights-grid legend {{font-weight:700;display:flex;align-items:center;gap:6px}}
      .rights-mini-btn {{padding:2px 7px;font-size:11px;border-radius:6px;border:1px solid #cbd5e1;background:#f8fafc;color:#334155;cursor:pointer}}
      .rights-mini-btn:hover {{background:#e2e8f0}}
      .rights-options {{display:flex;flex-wrap:wrap;gap:8px}}
      .rights-options input {{width:auto;margin:0}}
      .rights-actions {{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}}
      @media(max-width:720px){{.rights-grid {{grid-template-columns:1fr}}}}
    </style>
    <form method="post" action="{url}">
        <input type="hidden" name="subject_id" value="{subject_id}">
        <div class="rights-grid">
            {panel("📦 Hauptmodule (Top-Menü: Kamera System, Künstler, Plattformen, SAL Mail, Front Pages …)", "apps", applications)}
            {panel("🧭 Service-Menü links (Meine Dienste)", "services", ((key, label) for key, _, label in SERVICES))}
            {panel("💬 Chat-Gruppen rechts", "chats", ((group.id, group.name) for group in groups))}
        </div>
        <div class="rights-actions"><button class="btn-success">💾 Rechte speichern</button>{reset}</div>
    </form>
    <script>
      function toggleRightsGroup(field, checked) {{
        document.querySelectorAll('fieldset[data-rgroup="' + field + '"] input[type="checkbox"]').forEach(cb => cb.checked = checked);
      }}
    </script>"""
