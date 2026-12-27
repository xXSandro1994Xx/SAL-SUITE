import asyncio
import errno
import re
import secrets
import sqlite3
import time
import os
import logging
import base64
import hashlib
import uuid
from decimal import Decimal, InvalidOperation
from typing import Optional
from cryptography.fernet import Fernet, InvalidToken
from pathlib import Path
from html import escape
from urllib.parse import quote, urlencode, urlsplit

import httpx

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

logger = logging.getLogger(__name__)


def set_channel_boost(db, channel_id, subscribers):
    if not 0 <= subscribers <= 1_000_000_000:
        raise HTTPException(422, 'Zusätzliche Abos müssen zwischen 0 und 1000000000 liegen.')
    if not db.execute('UPDATE channels SET subscriber_boost=? WHERE id=?', (subscribers, channel_id)).rowcount:
        raise HTTPException(404, 'Kanal nicht gefunden.')


def set_video_boost(db, video_id, views, likes):
    if not 0 <= views <= 1_000_000_000 or not 0 <= likes <= 1_000_000_000:
        raise HTTPException(422, 'Zusätzliche Aufrufe und Likes müssen zwischen 0 und 1000000000 liegen.')
    if not db.execute('UPDATE videos SET view_boost=?,like_boost=? WHERE id=?', (views, likes, video_id)).rowcount:
        raise HTTPException(404, 'Video nicht gefunden.')


def statistics(db):
    channels = [dict(row) for row in db.execute('''SELECT c.id,c.title,c.name,c.subscriber_boost,
        (SELECT count(*) FROM channel_subscriptions s WHERE s.channel_id=c.id) +
        (SELECT count(*) FROM channel_profile_subscriptions s WHERE s.channel_id=c.id) AS subscribers
        FROM channels c ORDER BY c.title COLLATE NOCASE,c.id''')]
    videos = [dict(row) for row in db.execute('''SELECT v.id,v.title,v.visibility,v.view_boost,v.like_boost,c.title AS channel_title,
        (SELECT count(*) FROM video_views w WHERE w.video_id=v.id) AS views,
        (SELECT count(*) FROM video_reactions r WHERE r.video_id=v.id AND r.value=1) AS likes
        FROM videos v JOIN channels c ON c.id=v.channel_id ORDER BY c.title COLLATE NOCASE,v.created_at DESC''')]
    return {'channels': channels, 'videos': videos}


def install_admin(app, database, current, page, passwords, prefix, get_data_dir=None, save_image=None, generate_thumbnails=None):
    if get_data_dir is None:
        get_data_dir = lambda: Path('/data')
    planned_features = [('video_offline', 'Videos offline im App-Cache'), ('movies', 'Filme'),
                        ('ad_free', 'Werbefrei, mit ausgewählten Eigenwerbungen'),
                        ('music_offline', 'Musik offline im App-Cache'), ('early_access', 'Vorzeitiger Musikzugriff'),
                        ('comment_badge', 'Kennzeichnung in Kommentaren')]
    sections = {'karaoke': '🎤 Karaoke-Zentrale', 'api_keys': 'API & Schnittstellen', 'general': 'Allgemeine Einstellungen', 'seo': '🔍 SEO & Wachstum', 'mail': 'Mail Server', 'users': '👥 Benutzer & Mitgliedschaften',
                'youtube': 'YouTube-Schnittstelle', 'channels': 'Channel Verwaltung', 'channel_list': 'Kanalliste', 'videos': 'Videoliste', 'movies': '🎬 SAL Movies', 'statistics': 'Video-Statistiken', 'storage': '💾 Speicher & Komprimierung', 'ads': 'Werbekampagnen', 'monetization': '🪙 SAL Coins & Nachweise', 'modules': '🧩 Module & Plugins'}

    def _ensure_sal_movies_channel(db, actor_user_id: int) -> int:
        row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_channel_id'").fetchone()
        if row and str(row['value'] or '').isdigit():
            cid = int(row['value'])
            if db.execute('SELECT 1 FROM channels WHERE id=?', (cid,)).fetchone():
                return cid
        existing = db.execute("SELECT id FROM channels WHERE LOWER(name)='sal-movies' LIMIT 1").fetchone()
        if existing:
            cid = int(existing['id'])
        else:
            owner_row = db.execute('SELECT id FROM users WHERE id=?', (int(actor_user_id),)).fetchone()
            if not owner_row:
                owner_row = db.execute('SELECT id FROM users WHERE is_admin=1 ORDER BY id ASC LIMIT 1').fetchone() or db.execute('SELECT id FROM users ORDER BY id ASC LIMIT 1').fetchone()
            owner_id = int(owner_row['id']) if owner_row else int(actor_user_id)
            cur = db.execute(
                "INSERT INTO channels(user_id,name,title,description) VALUES (?,?,?,?)",
                (owner_id, 'sal-movies', 'SAL Movies', 'Offizieller SAL Movies Katalog (VIP-exklusiv).'),
            )
            cid = int(cur.lastrowid)
        db.execute(
            "INSERT INTO video_settings(key,value) VALUES ('sal_movies_channel_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(cid),),
        )
        return cid

    def require_admin(request):
        user = current(request)
        if not user or request.session.get('impersonator_id') or (not user['is_admin'] and request.session.get('admin_until', 0) <= time.time()):
            raise HTTPException(403, 'Administratoranmeldung erforderlich. Bitte erneut über SAL Suite anmelden.')
        return user

    from modules.karaoke_admin import install_karaoke_admin_routes, render_karaoke_admin_section
    install_karaoke_admin_routes(app, database, require_admin, get_data_dir, prefix)
    from modules.video_seo import install_video_seo
    video_seo_handle = install_video_seo(app, database, require_admin, prefix=prefix)
    from modules.movie_series import ensure_series_tables, install_series_routes, render_admin_series_panel
    install_series_routes(
        app,
        database,
        require_admin,
        get_data_dir,
        prefix,
        ensure_movies_channel=_ensure_sal_movies_channel,
        save_image=save_image,
        generate_thumbnails=generate_thumbnails,
    )

    @app.api_route('/admin/profile-api-keys', methods=['GET','POST'])
    async def profile_api_keys_admin(request: Request):
        require_admin(request)
        token = request.session.setdefault('profile_key_csrf',secrets.token_urlsafe(32))
        fresh = ''
        with database() as db:
            if request.method == 'POST':
                form = await request.form()
                if not secrets.compare_digest(str(form.get('csrf_token','')),token): raise HTTPException(403)
                name = str(form.get('name','')).strip()
                if not name or len(name)>80: raise HTTPException(422)
                key = 'profile_api_key:'+name
                if form.get('operation') == 'revoke': db.execute('DELETE FROM video_settings WHERE key=?',(key,))
                elif form.get('operation') == 'create':
                    fresh = secrets.token_urlsafe(48)
                    db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,hashlib.sha256(fresh.encode()).hexdigest()))
                else: raise HTTPException(422)
            rows = [r['key'][16:] for r in db.execute("SELECT key FROM video_settings WHERE key LIKE 'profile_api_key:%' ORDER BY key")]
        from fastapi.responses import HTMLResponse
        return HTMLResponse(profile_key_html(rows,token,'',fresh),headers={'Cache-Control':'no-store','Referrer-Policy':'same-origin'})

    def result(section):
        return RedirectResponse(prefix + '/admin?' + urlencode({'section': section}), status_code=303)

    def music_api(method: str, path: str, payload: dict | None = None):
        base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
        key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
        if not base or not key:
            raise RuntimeError('SAL-Music-Verbindung ist nicht konfiguriert.')
        response = httpx.request(method, base + path, json=payload,
                                 headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'}, timeout=6.0)
        if response.status_code >= 400:
            try:
                detail = response.json().get('detail', '')
            except ValueError:
                detail = ''
            raise RuntimeError(detail or f'SAL Music antwortet mit HTTP {response.status_code}.')
        return response.json()

    def ajax_form(action, body, attrs=''):
        return f'<form method="post" action="{prefix}{action}" data-admin-ajax{attrs}>{body}<output data-admin-status></output></form>'

    def create_dialog(dialog_id, title, action, fields, submit='Erstellen'):
        form = ajax_form(action, f'{fields}<div class="admin-dialog-actions"><button>{escape(submit)}</button><button type="button" class="secondary" data-dialog-close>Abbrechen</button></div>', ' data-admin-reset')
        return f'<button type="button" data-dialog-open="{dialog_id}">＋ {escape(title)}</button><dialog id="{dialog_id}"><h2>{escape(title)}</h2>{form}</dialog>'

    from module_manager import install_video_module_routes
    install_video_module_routes(app, database, require_admin, current, page, prefix)

    from modules.storage_compression import install_storage_compression_routes, render_storage_admin_section
    install_storage_compression_routes(app, database, require_admin, get_data_dir, prefix)

    from modules.social_login import install_social_login_routes, render_social_login_admin_tab
    install_social_login_routes(app, database, require_admin, current, passwords, prefix)

    from modules.mail_service import install_mail_routes, render_mail_admin_panel
    from modules.user_mail import install_user_mail_routes, render_user_mail_admin_panel
    install_mail_routes(app, database, require_admin, prefix)
    install_user_mail_routes(app, database, require_admin, prefix)

    @app.get('/admin-ajax.js')
    def admin_ajax_script():
        return FileResponse(Path(__file__).with_name('admin-ajax.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

    @app.get('/admin')
    def admin(request: Request, section: str = 'general', tab: str = '', q: str = '', status: str = '', kind: str = '', channel: str = '', account: str = '', sort: str = 'date', direction: str = 'desc'):
        actor = require_admin(request)
        if section == 'groups':
            section = 'users'
            tab = tab or 'packages'
        elif section == 'paypal':
            section = 'users'
            tab = tab or 'payments'
        if section not in sections:
            raise HTTPException(404)
        from module_manager import get_disabled_admin_sections, render_modules_admin_section
        from ads import render_ads_admin_section
        with database() as db:
            disabled_secs = get_disabled_admin_sections(db)
            menu = ''.join(
                f'<a href="{prefix}/admin?section={key}" class="{"active" if section == key else ""}">{escape(label)}</a>'
                for key, label in sections.items()
                if key not in disabled_secs
            )
            from module_manager import is_module_enabled
            if is_module_enabled(db, 'karaoke'):
                menu = (f'<a data-no-spa href="{prefix}/karaoke">🎤 Karaoke-Abend starten</a>' + menu)
            if section == 'karaoke':
                body = render_karaoke_admin_section(prefix)
            elif section == 'api_keys':
                body = f'<div class="admin-panel-box"><h2>API &amp; Schnittstellen</h2><iframe title="API-Schlüsselverwaltung" src="{prefix}/admin/profile-api-keys" style="width:100%;min-height:540px;border:0" referrerpolicy="same-origin"></iframe></div>'
            elif section == 'modules':
                body = render_modules_admin_section(db, prefix)
            elif section == 'ads':
                body = render_ads_admin_section(db, prefix)
            elif section == 'monetization':
                from modules.monetization import render_monetization_admin_section
                body = render_monetization_admin_section(db, prefix)
            elif section == 'storage':
                body = render_storage_admin_section(db, get_data_dir(), prefix, channel_filter=channel, source_filter=kind, q=q)
            elif section == 'seo':
                body = video_seo_handle['render_embedded_admin'](request)
            elif section == 'general':
                active_tab = tab if tab in {'site', 'legal', 'logo', 'social_login', 'mail', 'roadmap', 'changelog', 'music', 'social'} else 'site'
                settings = {row['key']: row['value'] for row in db.execute('SELECT key,value FROM video_settings')}
                info_dir = Path('/data/info')
                docs = {key: (info_dir / filename).read_text(encoding='utf-8') if (info_dir / filename).is_file() else '' for key, filename in [('roadmap','ROADMAP.md'), ('changelog','CHANGELOG.md')]}
                gen_tabs = ''.join(
                    f'<a href="{prefix}/admin?section=general&tab={k}" class="admin-subtab {"active" if active_tab == k else ""}">{lbl}</a>'
                    for k, lbl in [
                        ('site', '⚙️ Seite, SEO & Links'),
                        ('music', '♫ SAL Music'),
                        ('social', 'SAL Social'),
                        ('legal', '⚖️ Rechtliches (AGB, Datenschutz, Impressum)'),
                        ('logo', '🖼️ Logo & Branding'),
                        ('social_login', '🔐 Social Login'),
                        ('mail', '📧 Mailserver'),
                        ('roadmap', '🗺️ SAL Roadmap &amp; Planung'),
                        ('changelog', '📝 Changelog'),
                    ]
                )
                if active_tab == 'social':
                    default_social = (os.environ.get('SAL_SOCIAL_PUBLIC_URL') or ((os.environ.get('SAL_SUITE_URL', '').rstrip('/') + '/SALSocial') if os.environ.get('SAL_SUITE_URL') else '/SALSocial')).strip().rstrip('/')
                    raw_social = (settings.get('social_public_url') or '').strip()
                    public = escape(default_social if (not raw_social or raw_social == 'https://example.local') else raw_social, quote=True)
                    tab_panel = f'<div class="admin-panel-box"><h3>SAL Social – Schnittstelle</h3><form method="post" action="{prefix}/admin/social-connection"><label>Öffentliche URL<input type="url" name="public_url" required value="{public}"></label><button>Speichern</button></form><p><a href="{public}" target="_blank" rel="noopener">SAL Social öffnen</a></p></div>'
                elif active_tab == 'music':
                    default_music = (os.environ.get('SAL_MUSIC_PUBLIC_URL') or ((os.environ.get('SAL_SUITE_URL', '').rstrip('/') + '/SALMUSIC') if os.environ.get('SAL_SUITE_URL') else '/SALMUSIC')).strip().rstrip('/')
                    raw_music = (settings.get('music_public_url') or '').strip()
                    public = escape(default_music if (not raw_music or raw_music == 'https://example.local') else raw_music, quote=True)
                    internal = escape(os.environ.get('SAL_MUSIC_API_URL', ''), quote=True)
                    tab_panel = f'<div class="admin-panel-box"><h3>SAL Music – Schnittstelle</h3><p><a href="{prefix}/admin/profile-api-keys">API-Schlüssel verwalten (SAL Chat und weitere Dienste)</a></p><form method="post" action="{prefix}/admin/music-connection"><label>Öffentliche URL<input type="url" name="public_url" required value="{public}"></label><label>Interne API-Adresse (Docker-Umgebung)<input readonly value="{internal}"></label><p>API-Schlüssel: {"gesetzt" if os.environ.get("SAL_MUSIC_API_KEY") else "fehlt"}</p><button>Speichern</button></form><p><a class="button" href="{prefix}/admin/music-connection/check">Verbindung prüfen</a></p></div>'
                elif active_tab == 'legal':
                    from modules.site_formatting import LEGAL_PAGES
                    imprint_val = settings.get('legal_imprint', '') or LEGAL_PAGES['impressum']['default']
                    privacy_val = settings.get('legal_privacy', '') or LEGAL_PAGES['datenschutz']['default']
                    terms_val = settings.get('legal_terms', '') or LEGAL_PAGES['agb']['default']
                    tab_panel = ajax_form(
                        '/admin/legal',
                        '<div class="admin-panel-box">'
                        '<h3 style="margin-top:0">⚖️ Rechtliche Footer-Seiten (AJAX-Popup)</h3>'
                        '<p style="color:#64748b;margin-top:0">Diese Inhalte öffnen sich im Footer direkt als elegantes <strong>AJAX-Popup</strong> (und sind auch unter <code>/impressum</code>, <code>/datenschutz</code> und <code>/agb</code> erreichbar). Einfaches Markdown (<code>## Überschrift</code>, <code>**fett**</code>, <code>- Liste</code>) wird unterstützt.</p>'
                        f'<label><strong>Impressum</strong><textarea name="legal_imprint" rows="8" maxlength="40000">{escape(imprint_val)}</textarea></label>'
                        f'<label><strong>Datenschutzerklärung</strong><textarea name="legal_privacy" rows="10" maxlength="60000">{escape(privacy_val)}</textarea></label>'
                        f'<label><strong>AGB (Allgemeine Geschäftsbedingungen)</strong><textarea name="legal_terms" rows="10" maxlength="60000">{escape(terms_val)}</textarea></label>'
                        '<div style="margin-top:12px"><button type="submit">Rechtliche Texte speichern</button></div>'
                        '</div>'
                    )
                elif active_tab == 'social_login':
                    tab_panel = render_social_login_admin_tab(request, db, prefix)
                elif active_tab == 'mail':
                    tab_panel = (
                        render_mail_admin_panel(db, prefix, default_recipient=(actor['email'] or ''))
                        + render_user_mail_admin_panel(db, prefix)
                    )
                elif active_tab == 'logo':
                    has_logo = (get_data_dir() / 'site-logo.png').is_file()
                    logo_preview = (
                        f'<div style="margin:12px 0;padding:16px;background:#fff;border:1px solid #e2e8f0;border-radius:12px;display:inline-block">'
                        f'<img src="{prefix}/site-logo" alt="Aktuelles Logo" style="max-height:72px;max-width:260px;object-fit:contain;display:block"></div>'
                        if has_logo
                        else '<p style="color:#64748b">Aktuell ist kein eigenes Logo hochgeladen (es wird der Standard-Schriftzug angezeigt).</p>'
                    )
                    tab_panel = (
                        '<div class="admin-panel-box">'
                        '<h3>Aktuelles Logo</h3>'
                        + logo_preview
                        + '<div style="display:flex;gap:12px;flex-wrap:wrap;align-items:end;margin-top:12px">'
                        + ajax_form('/admin/logo', '<label style="margin:0">Neues Logo (PNG, JPG oder WebP)<input type="file" name="image" accept="image/png,image/jpeg,image/webp" required></label><div style="margin-top:10px"><button type="submit">Logo hochladen</button></div>', ' enctype="multipart/form-data"')
                        + ajax_form('/admin/logo/delete', '<button type="submit" class="danger">Logo entfernen</button>')
                        + '</div></div>'
                    )
                elif active_tab == 'roadmap':
                    from modules.features.sal_roadmap import render_settings_panel
                    from module_manager import is_module_enabled
                    tab_panel = render_settings_panel(db, prefix, request.query_params.get("msg", "")) if is_module_enabled(db, "sal_roadmap") else "<p>Roadmap ist deaktiviert.</p>"
                elif active_tab == 'changelog':
                    tab_panel = (
                        '<div class="admin-panel-box">'
                        '<h3>Changelog bearbeiten</h3><p style="color:#64748b;margin-top:0">Wird öffentlich unter <code>/SALVideos/changelog</code> angezeigt.</p>'
                        + ajax_form('/admin/changelog', f'<textarea name="changelog" rows="18" maxlength="30000">{escape(docs["changelog"])}</textarea><div style="margin-top:12px"><button>Changelog speichern</button></div>')
                        + '</div>'
                    )
                else:
                    def _inp(key, label, kind='text', placeholder=''):
                        ph = f' placeholder="{escape(placeholder, quote=True)}"' if placeholder else ''
                        return f'<label>{label}<input type="{kind}" name="{key}" maxlength="500" value="{escape(settings.get(key, ""), quote=True)}"{ph}></label>'
                    reg_enabled = True if settings.get('registration_enabled') is None else (str(settings.get('registration_enabled')).strip().lower() in ('1', 'true', 'yes', 'on'))
                    ver_required = str(settings.get('email_verification_required', '0')).strip().lower() in ('1', 'true', 'yes', 'on')
                    from modules.site_formatting import DATE_FORMAT_OPTIONS, normalize_date_format
                    cur_date_fmt = normalize_date_format(settings.get('date_format'))
                    date_fmt_opts = ''.join(
                        f'<option value="{escape(dk, quote=True)}" {"selected" if cur_date_fmt == dk else ""}>{escape(dlbl)}</option>'
                        for dk, dlbl in DATE_FORMAT_OPTIONS
                    )
                    tab_panel = ajax_form(
                        '/admin/settings',
                        '<div class="admin-panel-box"><h3>Plattform &amp; Darstellung</h3><div class="admin-form-grid">'
                        + _inp('site_title', 'Seitentitel')
                        + _inp('site_description', 'Seitenbeschreibung')
                        + f'<label>📅 Datumsformat (Videos, Kommentare &amp; Studio)<select name="date_format">{date_fmt_opts}</select></label>'
                        + '</div></div>'
                        + '<div class="admin-panel-box"><h3>🔐 Registrierung &amp; Konto-Aktivierung</h3>'
                        + '<div style="display:grid;gap:10px">'
                        + f'<label style="margin:0;display:flex;align-items:center;gap:8px;font-weight:700"><input type="checkbox" name="registration_enabled" value="1" {"checked" if reg_enabled else ""} style="width:auto;margin:0"> Öffentliche Registrierung aktivieren (neue Benutzer können ein Konto erstellen)</label>'
                        + f'<label style="margin:0;display:flex;align-items:center;gap:8px;font-weight:700"><input type="checkbox" name="email_verification_required" value="1" {"checked" if ver_required else ""} style="width:auto;margin:0"> E-Mail-Verifizierung / Konto-Aktivierung aktivieren (sendet Aktivierungslink über den konfigurierten Mailserver)</label>'
                        + f'<small style="color:#64748b">Hinweis: Für Aktivierungs- und Passwort-vergessen-Mails muss unter <a href="{prefix}/admin?section=general&tab=mail" style="font-weight:700;text-decoration:underline">📧 Mailserver</a> ein gültiger SMTP-Server eingetragen sein.</small>'
                        + '</div></div>'
                        + '<div class="admin-panel-box"><h3>SEO &amp; Social Media</h3><div class="admin-form-grid">'
                        + _inp('seo_title', 'SEO-Titel')
                        + _inp('seo_description', 'SEO-Beschreibung')
                        + _inp('social_title', 'Social-Media-Titel')
                        + _inp('social_description', 'Social-Media-Beschreibung')
                        + '</div></div>'
                        + '<div class="admin-panel-box"><h3>Footer-Links</h3><div class="admin-form-grid">'
                        + _inp('github_url', 'GitHub-Link', 'url', 'https://github.com/...')
                        + _inp('donation_url', 'Spende mir einen Kaffee – Link', 'url', 'https://...')
                        + '</div></div>'
                        + '<div style="margin-top:12px"><button type="submit">Alle Einstellungen speichern</button></div>'
                    )
                body = (
                    '<div class="admin-heading"><div><h2>Allgemeine Einstellungen</h2><p>Seitentitel, SEO, Logo, Social Login, Mailserver, Roadmap und Changelog sauber nach Bereichen getrennt.</p></div></div>'
                    f'<nav class="admin-subtabs" aria-label="Einstellungsbereiche">{gen_tabs}</nav>'
                    + tab_panel
                )
            elif section == 'youtube':
                from youtube_oauth import resolve_youtube_callback
                values = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key IN ('youtube_client_id','youtube_client_secret','youtube_redirect_uri')")}
                client_id = escape(values.get('youtube_client_id', ''), quote=True)
                custom_redirect = escape(values.get('youtube_redirect_uri', ''), quote=True)
                active_redirect = escape(resolve_youtube_callback(request, db, prefix))
                configured = 'Gespeichert' if values.get('youtube_client_secret') else 'Noch nicht gespeichert'
                body = (
                    f'<h2>YouTube-Schnittstelle</h2>'
                    f'<p>OAuth-Webanwendung in der Google Cloud Console konfigurieren und die <b>YouTube Data API v3</b> aktivieren.</p>'
                    f'<p>Aktive Weiterleitungs-URI (in Google Cloud unter <em>Autorisierte Weiterleitungs-URIs</em> eintragen):<br><code>{active_redirect}</code></p>'
                    + ajax_form(
                        '/admin/youtube',
                        f'<label>OAuth-Client-ID<input name="client_id" maxlength="500" value="{client_id}" required></label>'
                        f'<label>OAuth-Client-Secret<input name="client_secret" type="password" maxlength="1000" autocomplete="new-password" placeholder="Leer lassen, um das gespeicherte Secret zu behalten"></label>'
                        f'<label>Benutzerdefinierte Weiterleitungs-URI (optional – leer = automatisch aktive Hauptdomain)<input name="redirect_uri" type="url" maxlength="500" value="{custom_redirect}" placeholder="z. B. https://example.local/youtube/oauth/callback"></label>'
                        f'<p>Client-Secret: {configured}</p><button>Speichern</button>',
                    )
                )
            elif section == 'mail':
                body = (
                    '<div class="admin-heading"><div><h2>Mail Server</h2><p>SMTP-Zugangsdaten verwalten, Test-E-Mails versenden und Benutzer-E-Mail-Adressen steuern.</p></div></div>'
                    + render_mail_admin_panel(db, prefix, default_recipient=(actor['email'] or ''))
                    + render_user_mail_admin_panel(db, prefix)
                )
            elif section == 'users':
                from modules.packages import ensure_package_tables, list_creator_addons, render_packages_admin_section
                from modules.subscriptions import ensure_subscription_tables, format_eur
                ensure_package_tables(db)
                ensure_subscription_tables(db)

                # Haupt-Untertabs für Benutzer & Mitgliedschaften (inkl. Legacy-Filtertabs all/active/vip/admins/restricted)
                legacy_user_filters = {'all', 'active', 'vip', 'admins', 'restricted'}
                if tab in legacy_user_filters:
                    main_tab = 'list'
                    user_filter = tab
                elif tab in {'list', 'packages', 'orders', 'payments'}:
                    main_tab = tab
                    user_filter = kind if kind in legacy_user_filters else 'all'
                else:
                    main_tab = 'list'
                    user_filter = kind if kind in legacy_user_filters else 'all'

                pending_bank_cnt = int(db.execute("SELECT count(*) FROM bank_orders WHERE status='pending'").fetchone()[0] or 0)
                pending_pkg_cnt = int(db.execute("SELECT count(*) FROM user_package_orders WHERE status='pending'").fetchone()[0] or 0)
                pending_ch_cnt = int(db.execute("SELECT count(*) FROM channel_memberships WHERE status='pending'").fetchone()[0] or 0)
                total_pending_orders = pending_bank_cnt + pending_pkg_cnt + pending_ch_cnt
                orders_pill = f' ({total_pending_orders} offen)' if total_pending_orders else ''

                um_subtabs = ''.join(
                    f'<a href="{prefix}/admin?section=users&tab={k}" class="admin-subtab {"active" if main_tab == k else ""}">{lbl}</a>'
                    for k, lbl in [
                        ('list', '👥 Benutzerliste & Mitgliedschaften'),
                        ('packages', '📦 Paket- & Gruppenverwaltung'),
                        ('orders', f'🧾 Bestellungen (Abos & Kanal-Abos){orders_pill}'),
                        ('payments', '💳 PayPal & Zahlungseinstellungen'),
                    ]
                )

                if main_tab == 'list':
                    all_users_counts = db.execute(
                        '''SELECT
                            COUNT(*) AS total,
                            SUM(CASE WHEN status='active' THEN 1 ELSE 0 END) AS active_cnt,
                            SUM(CASE WHEN is_premium=1 OR is_vip=1 OR is_community_partner=1 THEN 1 ELSE 0 END) AS paid_cnt,
                            SUM(CASE WHEN is_admin=1 THEN 1 ELSE 0 END) AS admin_cnt,
                            SUM(CASE WHEN status IN ('inactive','blocked') THEN 1 ELSE 0 END) AS restricted_cnt
                           FROM users'''
                    ).fetchone()
                    query = '%' + q.strip().lower() + '%'
                    tab_clause = {
                        'all': '',
                        'active': "AND status='active'",
                        'vip': 'AND (is_premium=1 OR is_vip=1 OR is_community_partner=1)',
                        'admins': 'AND is_admin=1',
                        'restricted': "AND status IN ('inactive','blocked')",
                    }[user_filter]
                    addon_choices = list_creator_addons(db)
                    users = db.execute(f'''SELECT users.*,
                                          (SELECT count(*) FROM channels c WHERE c.user_id=users.id) AS channel_count,
                                          (SELECT count(*) FROM videos v JOIN channels c ON c.id=v.channel_id WHERE c.user_id=users.id) AS video_count,
                                          (SELECT count(*) FROM channel_memberships cm WHERE cm.user_id=users.id AND cm.status='active') AS ch_mem_count
                                          FROM users WHERE (lower(username) LIKE ? OR lower(email) LIKE ?) AND (?="" OR status=?) {tab_clause} ORDER BY username''', (query, query, status, status)).fetchall()
                    from modules.live_gifts import ensure_live_gifts_tables
                    from modules.monetization import format_sal_coins
                    ensure_live_gifts_tables(db)
                    wallet_map = {
                        int(r['user_id']): max(0, int(r['bal'] or 0))
                        for r in db.execute('SELECT user_id, COALESCE(SUM(coins_cents), 0) AS bal FROM sal_coin_wallet_ledger GROUP BY user_id').fetchall()
                    }
                    rows = ''
                    for u in users:
                        uid = u['id']
                        form_id = f'user-edit-{uid}'
                        options = ''.join(f'<option value="{value}" {"selected" if u["status"] == value else ""}>{label}</option>'
                                          for value, label in [('active', 'Aktiv'), ('inactive', 'Inaktiv'), ('blocked', 'Gebannt')])
                        imitate = (f'<form method="post" action="{prefix}/admin/users/{uid}/impersonate" data-no-spa><button type="submit" class="secondary">🎭 Nachahmen</button></form>'
                                   if u['status'] == 'active' and uid != actor['id'] else '<small style="color:#94a3b8">–</small>')
                        delete = (f'<form method="post" action="{prefix}/admin/users/{uid}/delete" data-admin-ajax onsubmit="return confirm(\'Benutzer samt SAL-Videos-Daten wirklich löschen?\')"><button class="danger" type="submit">Löschen</button><output data-admin-status></output></form>'
                                  if uid != actor['id'] else '')
                        badges = ''.join(f'<label class="role-chip"><input form="{form_id}" type="checkbox" name="{key}" value="1" {"checked" if u[key] else ""}> {label}</label>' for key, label in [('is_admin','Admin'), ('is_premium','Premium'), ('is_vip','VIP'), ('is_community_partner','Partner')])
                        cur_addon = str(u['creator_addon_slug'] or '')
                        addon_opts = '<option value="">Kein Creator-Zusatzpaket</option>' + ''.join(
                            f'<option value="{escape(a["slug"], quote=True)}" {"selected" if cur_addon == a["slug"] else ""}>⚡ {escape(a["name"])}</option>'
                            for a in addon_choices
                        )
                        ch_mem_pill = f' <span class="admin-pill" style="background:#fef3c7;color:#92400e">⭐ {u["ch_mem_count"]} Kanal-Abos</span>' if int(u["ch_mem_count"] or 0) > 0 else ''
                        u_bal_c = wallet_map.get(uid, 0)
                        wallet_box = (
                            f'<div style="margin-top:6px"><span class="admin-pill" style="background:#ecfdf5;color:#166534;font-weight:700">🪙 {escape(format_sal_coins(u_bal_c))}</span>'
                            f'<details style="margin-top:4px"><summary style="cursor:pointer;font-size:12px;font-weight:700;color:#0f172a">🪙 Coins +/- anpassen</summary>'
                            f'<form method="post" action="{prefix}/admin/users/{uid}/wallet-adjust" data-admin-ajax style="display:grid;gap:5px;margin-top:6px;padding:8px;border:1px solid #cbd5e1;border-radius:8px;background:#f8fafc;min-width:210px">'
                            f'<select name="mode" style="font-size:12px;padding:4px 6px">'
                            f'<option value="add">➕ Erhöhen (+)</option>'
                            f'<option value="sub">➖ Verringern (-)</option>'
                            f'<option value="set">🎯 Direkt setzen (=)</option>'
                            f'</select>'
                            f'<input name="amount" type="text" required placeholder="Betrag z. B. 10,00" style="font-size:12px;padding:4px 6px">'
                            f'<input name="note" type="text" maxlength="160" placeholder="Grund (optional)" style="font-size:12px;padding:4px 6px">'
                            f'<button type="submit" style="font-size:12px;padding:5px 8px">Coins buchen</button>'
                            f'<output data-admin-status style="font-size:11.5px"></output>'
                            f'</form></details></div>'
                        )
                        rows += f'''<tr>
                            <td><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap"><strong>{escape(u["username"])}</strong><small style="color:#64748b">#{uid}</small></div><div class="role-chips">{badges}</div><select form="{form_id}" name="creator_addon_slug" aria-label="Creator-Zusatzpaket für {escape(u["username"], quote=True)}" style="margin-top:6px;font-size:12px;padding:4px 8px">{addon_opts}</select></td>
                            <td><input form="{form_id}" name="email" type="email" value="{escape(u["email"], quote=True)}" placeholder="E-Mail" aria-label="E-Mail für {escape(u["username"], quote=True)}"><select form="{form_id}" name="status" aria-label="Status für {escape(u["username"], quote=True)}">{options}</select></td>
                            <td style="white-space:nowrap"><span class="admin-pill">{u["channel_count"]} Kanäle</span> <span class="admin-pill">{u["video_count"]} Videos</span>{ch_mem_pill}{wallet_box}</td>
                            <td><input form="{form_id}" name="password" type="password" placeholder="Neues Passwort (optional)" minlength="12" maxlength="200" autocomplete="new-password" aria-label="Neues Passwort für {escape(u["username"], quote=True)}"></td>
                            <td><div class="user-actions"><form id="{form_id}" method="post" action="{prefix}/admin/users/{uid}" data-admin-ajax><button>Speichern</button><output data-admin-status></output></form>{imitate}{delete}</div></td></tr>'''
                    status_options = ''.join(f'<option value="{value}" {"selected" if status == value else ""}>{label}</option>'
                                             for value, label in [('', 'Alle Status'), ('active', 'Aktiv'), ('inactive', 'Inaktiv'), ('blocked', 'Gebannt')])
                    filter_chips = ''.join(
                        f'<a href="{prefix}/admin?section=users&tab=list&kind={k}" class="admin-subtab {"active" if user_filter == k else ""}" style="font-size:12.5px;padding:6px 11px">{lbl}</a>'
                        for k, lbl in [
                            ('all', f'Alle ({int(all_users_counts["total"] or 0)})'),
                            ('active', f'Aktiv ({int(all_users_counts["active_cnt"] or 0)})'),
                            ('vip', f'💎 Premium / VIP / Partner ({int(all_users_counts["paid_cnt"] or 0)})'),
                            ('admins', f'🛡️ Admins ({int(all_users_counts["admin_cnt"] or 0)})'),
                            ('restricted', f'⛔ Inaktiv / Gebannt ({int(all_users_counts["restricted_cnt"] or 0)})'),
                        ]
                    )
                    tab_panel = (
                        f'<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">'
                        f'<div style="display:flex;gap:6px;flex-wrap:wrap">{filter_chips}</div>'
                        + create_dialog('user-create', 'Benutzer erstellen', '/admin/users', '<label>Benutzername<input name="username" required pattern="[A-Za-z0-9_-]{3,40}"></label><label>E-Mail<input type="email" name="email"></label><label>Passwort<input name="password" type="password" minlength="12" required></label>')
                        + '</div>'
                        + f'<form class="user-filter" method="get" action="{prefix}/admin" data-admin-filter="users-list"><input type="hidden" name="section" value="users"><input type="hidden" name="tab" value="list"><input type="hidden" name="kind" value="{escape(user_filter, quote=True)}"><input name="q" value="{escape(q, quote=True)}" placeholder="Benutzer oder E-Mail suchen …" aria-label="Benutzer oder E-Mail suchen"><select name="status" aria-label="Status filtern">{status_options}</select></form>'
                        + f'<div id="users-list"><div class="table-scroll"><table class="users-table"><thead><tr><th>Benutzer, Mitgliedschaft &amp; Creator-Paket</th><th>E-Mail &amp; Status</th><th>Inhalte &amp; Abos</th><th>Passwort</th><th>Aktionen</th></tr></thead><tbody>{rows or "<tr><td colspan=5>Keine Benutzer gefunden.</td></tr>"}</tbody></table></div></div>'
                    )
                elif main_tab == 'packages':
                    packages_html = render_packages_admin_section(db, prefix)
                    groups = db.execute('SELECT * FROM video_groups ORDER BY name').fetchall()
                    group_rows = ''.join(f'<tr><td><strong>{escape(g["name"])}</strong></td><td>{escape(g["description"])}</td></tr>' for g in groups) or '<tr><td colspan="2">Noch keine Gruppen angelegt.</td></tr>'
                    settings = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'planned_permission_%' OR key LIKE 'price_%'")}
                    matrix = ''.join(f'<tr><td>{label}</td>' + ''.join(f'<td><input type="checkbox" name="{group}_{key}" value="1" {"checked" if settings.get("planned_permission_" + group + "_" + key) == "1" else ""} aria-label="{group} {label}"></td>' for group in ('premium','vip')) + '</tr>' for key, label in planned_features)
                    prices = ''.join(f'<label>{label} pro Monat (€)<input type="number" name="price_{group}" min="0.01" max="10000" step="0.01" required value="{int(settings.get("price_" + group + "_cents", default))/100:.2f}"></label>' for group, label, default in [('premium','Premium',999),('vip','VIP',1999)])
                    tab_panel = (
                        packages_html
                        + '<details class="card" style="margin-top:16px"><summary style="cursor:pointer;font-weight:700">Erweiterte Legacy-Rechtematrix &amp; eigene Benutzergruppen</summary><div style="margin-top:12px">'
                        + ajax_form('/admin/groups/permissions', prices + '<div class="table-scroll"><table><thead><tr><th>Funktion</th><th>Premium</th><th>VIP</th></tr></thead><tbody>' + matrix + '</tbody></table></div><button>Auswahl speichern</button>')
                        + '<div class="admin-heading"><h3>Benutzergruppen</h3>'
                        + create_dialog('group-create', 'Gruppe erstellen', '/admin/groups', '<label>Name<input name="name" maxlength="80" required></label><label>Beschreibung<input name="description" maxlength="500"></label>')
                        + '</div>'
                        + '<div class="table-scroll"><table><thead><tr><th>Name</th><th>Beschreibung</th></tr></thead><tbody>' + group_rows + '</tbody></table></div></div></details>'
                    )
                elif main_tab == 'orders':
                    # 1. Vorkasse-Überweisungen (Plattform-Abos, VIP-Gruppenanteile, Kanal-Abos)
                    bank_orders_list = db.execute("SELECT o.*, u.username FROM bank_orders o JOIN users u ON u.id=o.user_id ORDER BY CASE WHEN o.status='pending' THEN 0 ELSE 1 END, o.created_at DESC LIMIT 80").fetchall()
                    kind_labels = {'plan': 'Plattform-Abo', 'vip_share': 'VIP-Gruppenanteil', 'channel_tier': 'Kanal-Mitgliedschaft'}
                    bank_rows = ''
                    for o in bank_orders_list:
                        o_st = o['status']
                        o_badge = '⏳ Ausstehend' if o_st == 'pending' else ('✅ Freigeschaltet' if o_st == 'approved' else escape(o_st))
                        o_act = (
                            f'<form method="post" action="{prefix}/admin/bank-orders/{o["id"]}/approve" data-admin-ajax onsubmit="return confirm(\'Zahlungseingang geprüft und freischalten?\')"><button>Freischalten</button><output data-admin-status></output></form>'
                            if o_st == 'pending' else '–'
                        )
                        bank_rows += f'<tr><td><code>{escape(o["id"])}</code></td><td><strong>{escape(o["username"])}</strong></td><td>{escape(kind_labels.get(o["order_kind"], "Abo"))} · {escape(str(o["plan"]).upper())}</td><td><strong>{format_eur(o["amount_cents"])}</strong></td><td>{o_badge}</td><td><small>{escape(str(o["created_at"])[:16])}</small></td><td>{o_act}</td></tr>'

                    # 2. Paket- & Creator-Kombi-Bestellungen
                    pkg_orders_list = db.execute("SELECT o.*, u.username FROM user_package_orders o JOIN users u ON u.id=o.user_id ORDER BY CASE WHEN o.status='pending' THEN 0 ELSE 1 END, o.created_at DESC LIMIT 80").fetchall()
                    pkg_rows = ''
                    for o in pkg_orders_list:
                        p_st = o['status']
                        p_badge = '⏳ Ausstehend' if p_st == 'pending' else ('✅ Aktiv' if p_st == 'approved' else 'Storniert')
                        p_act = (
                            f'<form method="post" action="{prefix}/admin/packages/orders/{escape(o["id"], quote=True)}/approve" data-admin-ajax><button>Freischalten</button><output data-admin-status></output></form>'
                            if p_st == 'pending' else '–'
                        )
                        pkg_rows += f'<tr><td><code>{escape(o["id"])}</code></td><td><strong>{escape(o["username"])}</strong></td><td>{escape(o["membership_slug"] or "Bereits aktiv")}</td><td>{escape(o["addon_slug"] or "Keine")}</td><td><strong>{format_eur(o["amount_cents"])} / Monat</strong></td><td>{p_badge}</td><td><small>{escape(str(o["created_at"])[:16])}</small></td><td>{p_act}</td></tr>'

                    # 3. PayPal-Buchungen & PayPal-Abonnements
                    pp_orders_list = db.execute("SELECT p.*, u.username FROM paypal_checkouts p JOIN users u ON u.id=p.user_id ORDER BY p.created_at DESC LIMIT 80").fetchall()
                    pp_kind_map = {
                        'premium': 'Premium-Abo',
                        'vip': 'VIP-Abo',
                        'creator_addon': 'Creator-Zusatzpaket',
                        'package_bundle': 'Paket-Kombination',
                        'vip_share': 'VIP-Gruppenanteil',
                        'channel_tier': 'Kanal-Mitgliedschaft',
                        'sal_coins_topup': '🪙 SAL Coins Aufladung',
                    }
                    pp_rows = ''
                    for p in pp_orders_list:
                        pp_ref_info = f' · <code>{escape(str(p["paypal_subscription_id"]))}</code>' if p['paypal_subscription_id'] else (f' · <code>{escape(str(p["paypal_order_id"]))}</code>' if p['paypal_order_id'] else '')
                        pp_st_map = {'completed': '✅ Bezahlt', 'approved': '✓ Genehmigt', 'created': '⏳ Gestartet', 'cancelled': '✕ Gekündigt / Abgebrochen', 'failed': '❌ Fehlgeschlagen'}
                        pp_rows += f'<tr><td><code>{escape(p["id"])}</code></td><td><strong>{escape(p["username"])}</strong></td><td>{escape(pp_kind_map.get(p["kind"], p["kind"]))}{pp_ref_info}</td><td><strong>{format_eur(p["amount_cents"])}</strong></td><td>{pp_st_map.get(p["status"], escape(p["status"]))}</td><td><small>{escape(str(p["created_at"])[:16])}</small></td></tr>'

                    # 4. Alle Kanal-Mitgliedschaften (Kanal-Abos)
                    ch_mems_list = db.execute(
                        '''SELECT m.*, u.username, c.title AS channel_title, c.name AS channel_name,
                                  t.title AS tier_title, t.badge_label
                           FROM channel_memberships m
                           JOIN users u ON u.id = m.user_id
                           JOIN channels c ON c.id = m.channel_id
                           JOIN channel_membership_tiers t ON t.id = m.tier_id
                           ORDER BY CASE WHEN m.status='pending' THEN 0 WHEN m.status='active' THEN 1 ELSE 2 END, m.id DESC LIMIT 120'''
                    ).fetchall()
                    ch_mem_rows = ''
                    for cm in ch_mems_list:
                        cm_st = cm['status']
                        cm_badge = '✅ Aktiv' if cm_st == 'active' else ('⏳ Ausstehend (Vorkasse)' if cm_st == 'pending' else '✕ Gekündigt')
                        cm_btns = []
                        if cm_st == 'pending':
                            cm_btns.append(f'<form method="post" action="{prefix}/admin/channel-memberships/{cm["id"]}/status" data-admin-ajax style="display:inline;margin:0"><input type="hidden" name="status" value="active"><button>Freischalten</button><output data-admin-status></output></form>')
                        if cm_st in ('active', 'pending'):
                            cm_btns.append(f'<form method="post" action="{prefix}/admin/channel-memberships/{cm["id"]}/status" data-admin-ajax style="display:inline;margin:0" onsubmit="return confirm(\'Kanal-Mitgliedschaft wirklich beenden?\')"><input type="hidden" name="status" value="cancelled"><button class="danger">Beenden</button><output data-admin-status></output></form>')
                        ch_mem_rows += (
                            f'<tr><td><strong>{escape(cm["username"])}</strong></td>'
                            f'<td><a href="{prefix}/@{quote(cm["channel_name"])}"><strong>{escape(cm["channel_title"])}</strong></a></td>'
                            f'<td>{escape(cm["tier_title"])} <small>({escape(cm["badge_label"])})</small></td>'
                            f'<td><strong>{format_eur(cm["amount_cents"])} / Monat</strong></td>'
                            f'<td>{escape(str(cm["payment_method"]).upper())}</td>'
                            f'<td>{cm_badge}</td>'
                            f'<td><small>{escape(str(cm["created_at"])[:16])}</small></td>'
                            f'<td><div style="display:flex;gap:6px;flex-wrap:wrap">{"".join(cm_btns) or "–"}</div></td></tr>'
                        )

                    tab_panel = (
                        '<div class="admin-panel-box" style="margin-bottom:18px">'
                        '<h3 style="margin-top:0">⭐ Kanal-Mitgliedschaften (Kanal-Abos)</h3>'
                        '<p style="color:#64748b;margin-top:0">Alle gebuchten, offenen und gekündigten Kanal-Abos plattformweit im Überblick.</p>'
                        f'<div class="table-scroll"><table><thead><tr><th>Benutzer</th><th>Kanal</th><th>Stufe</th><th>Betrag</th><th>Zahlungsart</th><th>Status</th><th>Datum</th><th>Aktion</th></tr></thead><tbody>{ch_mem_rows or "<tr><td colspan=8>Noch keine Kanal-Mitgliedschaften vorhanden.</td></tr>"}</tbody></table></div></div>'
                        '<div class="admin-panel-box" style="margin-bottom:18px">'
                        '<h3 style="margin-top:0">📦 Mitgliedschafts- &amp; Creator-Paket-Bestellungen (Vorkasse)</h3>'
                        f'<div class="table-scroll"><table><thead><tr><th>Bestell-Nr.</th><th>Benutzer</th><th>Mitgliedschaft</th><th>Creator-Paket</th><th>Summe</th><th>Status</th><th>Datum</th><th>Aktion</th></tr></thead><tbody>{pkg_rows or "<tr><td colspan=8>Noch keine Paket-Bestellungen vorhanden.</td></tr>"}</tbody></table></div></div>'
                        '<div class="admin-panel-box" style="margin-bottom:18px">'
                        '<h3 style="margin-top:0">🏦 Klassische Überweisungen (Abos &amp; VIP-Gruppenanteile)</h3>'
                        f'<div class="table-scroll"><table><thead><tr><th>Verwendungszweck</th><th>Benutzer</th><th>Leistung</th><th>Betrag</th><th>Status</th><th>Datum</th><th>Aktion</th></tr></thead><tbody>{bank_rows or "<tr><td colspan=7>Noch keine Überweisungsbestellungen vorhanden.</td></tr>"}</tbody></table></div></div>'
                        '<div class="admin-panel-box">'
                        '<h3 style="margin-top:0">💳 PayPal-Buchungen &amp; Abonnements</h3>'
                        f'<div class="table-scroll"><table><thead><tr><th>Checkout-ID</th><th>Benutzer</th><th>Typ &amp; PayPal-Referenz</th><th>Betrag</th><th>Status</th><th>Datum</th></tr></thead><tbody>{pp_rows or "<tr><td colspan=6>Noch keine PayPal-Vorgänge vorhanden.</td></tr>"}</tbody></table></div></div>'
                    )
                else:
                    # main_tab == 'payments' (PayPal & Bank-Konfiguration)
                    values = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'paypal_%'")}
                    price_values = {row['key']: int(row['value']) for row in db.execute("SELECT key,value FROM video_settings WHERE key IN ('price_premium_cents','price_vip_cents')")}
                    site_title_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
                    default_brand = (site_title_row['value'] if site_title_row else '') or 'SAL Videos'
                    brand_val = values.get('paypal_brand_name', '') or default_brand
                    checkout_mode = (values.get('paypal_checkout_mode', 'orders') or 'orders').strip().lower()
                    core_fields = (
                        f'<label>PayPal Client-ID<input name="client_id" maxlength="255" value="{escape(values.get("paypal_client_id", ""), quote=True)}" required></label>'
                        f'<label>Empfänger- / Shop-Name bei PayPal (wird Kunden im Checkout &amp; bei PayPal angezeigt)<input name="brand_name" maxlength="120" value="{escape(brand_val, quote=True)}" placeholder="z. B. SAL Videos der SAL Unternehmensgruppe"></label>'
                        f'<label>Abrechnungstext auf PayPal-Beleg / Kontoauszug (max. 22 Zeichen, optional)<input name="soft_descriptor" maxlength="22" value="{escape(values.get("paypal_soft_descriptor", ""), quote=True)}" placeholder="SAL Videos"></label>'
                        f'<label>PayPal-Empfänger-E-Mail (optional – leer lassen für Standard-Konto der App)<input name="payee_email" type="email" maxlength="200" value="{escape(values.get("paypal_payee_email", ""), quote=True)}" placeholder="zahlungen@beispiel.de"></label>'
                    )
                    opt_fields = ''.join(
                        f'<label>{label}<input name="{key}" maxlength="255" value="{escape(values.get("paypal_" + key, ""), quote=True)}" placeholder="Optional"></label>'
                        for key, label in [
                            ('premium_plan', 'Premium Plan-ID (optional – nur bei Modus „PayPal-Abopläne“)'),
                            ('vip_plan', 'VIP Plan-ID (optional – nur bei Modus „PayPal-Abopläne“)'),
                            ('webhook_id', 'Webhook-ID (optional)'),
                        ]
                    )
                    bank = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'bank_%'")}
                    bank_fields = ''.join(f'<label>{label}<input name="{key}" maxlength="255" value="{escape(bank.get("bank_" + key, ""), quote=True)}" placeholder="{placeholder}" required></label>' for key, label, placeholder in [('recipient','Kontoinhaber','Musterfirma GmbH'),('iban','IBAN','DE00 0000 0000 0000 0000 00'),('bic','BIC','MUSTERXX'),('name','Bank','Musterbank')])
                    secret_status = 'gespeichert' if values.get('paypal_client_secret') else 'nicht gespeichert'
                    mode_select = (
                        f'<label>PayPal Checkout-Modus<select name="checkout_mode">'
                        f'<option value="orders" {"selected" if checkout_mode != "subscriptions" else ""}>Direktzahlung wie WooCommerce (empfohlen – keine PayPal-Pläne nötig, Artikel &amp; Empfänger werden direkt übergeben)</option>'
                        f'<option value="subscriptions" {"selected" if checkout_mode == "subscriptions" else ""}>Wiederkehrende PayPal-Abopläne (erfordert Plan-IDs)</option>'
                        f'</select></label>'
                    )
                    from modules.mail_service import resolve_public_base_url
                    from modules.packages import list_membership_plans
                    pp_public_base = escape(resolve_public_base_url(request, db, prefix).rstrip('/'))
                    prem_c = price_values.get('price_premium_cents', 999)
                    vip_c = price_values.get('price_vip_cents', 1999)
                    all_m_plans = [p for p in list_membership_plans(db, active_only=True) if not p['invite_only'] and int(p['price_cents']) > 0]
                    all_a_plans = [a for a in list_creator_addons(db, active_only=True) if int(a['price_cents']) > 0]
                    pp_plan_overview_rows = []
                    for p in all_m_plans:
                        pid = str(p.get('paypal_plan_id') or values.get('paypal_' + p['slug'] + '_plan', '')).strip()
                        offer_info = []
                        if int(p.get('trial_days') or 0) > 0:
                            offer_info.append(f"🎁 {int(p['trial_days'])} Tage Test")
                        if int(p.get('promo_months') or 0) > 0 and 0 < int(p.get('promo_price_cents') or 0) < int(p['price_cents']):
                            offer_info.append(f"🔥 {int(p['promo_months'])} Mon. {format_eur(p['promo_price_cents'])}")
                        pp_plan_overview_rows.append(
                            f"<tr><td><strong>Mitgliedschaft · {escape(p['name'])}</strong></td><td>{format_eur(p['price_cents'])} / Mon.</td><td>{', '.join(offer_info) or '–'}</td><td><code>{escape(pid) if pid else 'Noch nicht erstellt'}</code></td></tr>"
                        )
                    for a in all_a_plans:
                        pid = str(a.get('paypal_plan_id') or '').strip()
                        offer_info = []
                        if int(a.get('trial_days') or 0) > 0:
                            offer_info.append(f"🎁 {int(a['trial_days'])} Tage Test")
                        if int(a.get('promo_months') or 0) > 0 and 0 < int(a.get('promo_price_cents') or 0) < int(a['price_cents']):
                            offer_info.append(f"🔥 {int(a['promo_months'])} Mon. {format_eur(a['promo_price_cents'])}")
                        pp_plan_overview_rows.append(
                            f"<tr><td><strong>Creator-Paket · {escape(a['name'])}</strong></td><td>{format_eur(a['price_cents'])} / Mon.</td><td>{', '.join(offer_info) or '–'}</td><td><code>{escape(pid) if pid else 'Noch nicht erstellt'}</code></td></tr>"
                        )
                    from modules.live_gifts import list_topup_packs
                    from modules.monetization import format_sal_coins
                    coin_packs = list_topup_packs(db, active_only=False)
                    coin_pack_rows = "".join(
                        f"<tr><td><strong>{escape(cp['name'])}</strong><br><small style='color:#64748b'>{escape(cp['bonus_label'] or cp['slug'])}</small></td>"
                        f"<td><strong>{escape(format_sal_coins(cp['coins_cents']))}</strong></td>"
                        f"<td>{format_eur(cp['price_cents'])}</td>"
                        f"<td><code>{escape(cp['paypal_product_id']) if cp.get('paypal_product_id') else 'Noch nicht erstellt'}</code></td>"
                        f"<td>{'✅ Bereit' if cp.get('paypal_product_id') else '⏳ Ausstehend'} · {'Aktiv' if cp['active'] else 'Inaktiv'}</td></tr>"
                        for cp in coin_packs
                    )
                    tab_panel = (
                        f'<div class="admin-panel-box" style="margin-bottom:18px">'
                        f'<h3 style="margin-top:0">💳 PayPal-Anbindung &amp; Checkout</h3>'
                        f'<p style="margin-top:0">Premium: <strong>{prem_c // 100},{prem_c % 100:02d} €</strong> monatlich · VIP: <strong>{vip_c // 100},{vip_c % 100:02d} €</strong> monatlich. Testzeiträume &amp; Aktionen (z. B. 3 Monate Rabatt) konfigurierst du direkt im Tab <a href="{prefix}/admin?section=users&tab=packages"><strong>📦 Paket- &amp; Gruppenverwaltung</strong></a>.</p>'
                        f'<form method="post" action="{prefix}/admin/paypal" data-admin-ajax style="display:grid;gap:12px">'
                        f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(280px,100%),1fr));gap:12px">{core_fields}'
                        f'<label>Client-Secret (Status: <strong>{secret_status}</strong>)<input name="client_secret" type="password" maxlength="1000" autocomplete="new-password" placeholder="Leer lassen, um gespeichertes Secret zu behalten"></label>'
                        f'<label>Umgebung<select name="environment"><option value="sandbox" {"selected" if values.get("paypal_environment", "sandbox") == "sandbox" else ""}>Sandbox (Testmodus)</option><option value="live" {"selected" if values.get("paypal_environment") == "live" else ""}>Live (Echtbetrieb)</option></select></label>'
                        f'{mode_select}</div>'
                        f'<details style="padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:#f8fafc"><summary style="cursor:pointer;font-weight:700">Optionale manuelle PayPal-Plan-IDs &amp; Webhook</summary><div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:10px;margin-top:10px">{opt_fields}</div></details>'
                        f'<div><button>Speichern</button><output data-admin-status></output></div></form>'
                        f'<div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:10px">'
                        f'<form method="post" action="{prefix}/admin/paypal/verify" style="margin:0"><button>🔌 PayPal-Verbindung testen</button></form>'
                        f'</div>'
                        f'<details style="margin-top:16px;padding:12px;border:1px solid #e2e8f0;border-radius:12px;background:#f8fafc" open><summary style="cursor:pointer;font-weight:700">📋 Wiederkehrende PayPal-Pläne (Mitgliedschaften &amp; Creator-Pakete)</summary>'
                        f'<p style="margin:8px 0;font-size:13.5px;color:#475569">Erstellt bzw. synchronisiert automatisch PayPal-Abopläne für <strong>alle Mitgliedschaften (Premium, VIP) UND alle Creator-Pakete</strong> – inklusive hinterlegter Testzeiträume (z. B. 14 Tage kostenlos) und Aktionsmonate (z. B. 3 Monate günstiger).</p>'
                        f'<div class="table-scroll" style="margin:10px 0"><table><thead><tr><th>Paket</th><th>Regulärpreis</th><th>Testzeitraum / Aktion</th><th>PayPal Plan-ID</th></tr></thead><tbody>{"".join(pp_plan_overview_rows)}</tbody></table></div>'
                        f'<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">'
                        f'<form method="post" action="{prefix}/admin/paypal/create-plans" data-admin-ajax style="margin:0"><button>＋ Fehlende PayPal-Pläne erstellen (Abos &amp; Creator-Pakete)</button><output data-admin-status></output></form>'
                        f'<form method="post" action="{prefix}/admin/paypal/create-plans" data-admin-ajax style="margin:0" onsubmit="return confirm(\'Alle PayPal-Pläne mit den aktuellen Preisen, Testzeiträumen und Aktionen bei PayPal neu anlegen?\')"><input type="hidden" name="force" value="1"><button class="secondary">🔄 Alle Pläne mit neuen Aktionen/Preisen neu erzeugen</button><output data-admin-status></output></form>'
                        f'</div></details>'
                        f'<details style="margin-top:16px;padding:12px;border:1px solid #bfdbfe;border-radius:12px;background:#eff6ff" open><summary style="cursor:pointer;font-weight:700">🪙 PayPal-Zahlungsseiten &amp; Produkte für SAL Coins Aufladungen</summary>'
                        f'<p style="margin:8px 0;font-size:13.5px;color:#1e3a8a">Erstellt automatisch alle benötigten digitalen Produkte &amp; Checkout-Konfigurationen bei PayPal für das <strong>SAL Coins Guthaben-System</strong> (Aufladen im Account-Profil unter <code>/account?tab=wallet</code> für Live-Geschenke &amp; SAL Coins).</p>'
                        f'<div class="table-scroll" style="margin:10px 0"><table><thead><tr><th>Aufladepaket</th><th>SAL Coins</th><th>Preis</th><th>PayPal Produkt-ID</th><th>Status</th></tr></thead><tbody>{coin_pack_rows}</tbody></table></div>'
                        f'<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:12px">'
                        f'<form method="post" action="{prefix}/admin/paypal/setup-coin-packs" data-admin-ajax style="margin:0"><button>⚡ PayPal-Zahlungsseiten &amp; Produkte für SAL Coins automatisch erstellen</button><output data-admin-status></output></form>'
                        f'<form method="post" action="{prefix}/admin/paypal/setup-coin-packs" data-admin-ajax style="margin:0" onsubmit="return confirm(\'Alle SAL-Coins-Produkte bei PayPal neu erstellen?\')"><input type="hidden" name="force" value="1"><button class="secondary">🔄 Alle neu erstellen</button><output data-admin-status></output></form>'
                        f'</div>'
                        f'<form method="post" action="{prefix}/admin/monetization/coin-packs" data-admin-ajax style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;align-items:end;padding-top:10px;border-top:1px solid #bfdbfe">'
                        f'<label style="margin:0">Neues Paket (Name)<input name="name" required maxlength="80" placeholder="z. B. 15,00 SAL Coins"></label>'
                        f'<label style="margin:0">SAL Coins<input name="coins_eur" required placeholder="15,00"></label>'
                        f'<label style="margin:0">Preis (€)<input name="price_eur" required placeholder="15,00"></label>'
                        f'<label style="margin:0">Hinweis / Label<input name="bonus_label" maxlength="50" placeholder="Optional"></label>'
                        f'<div><button type="submit">＋ Paket anlegen</button><output data-admin-status></output></div></form>'
                        f'</details>'
                        f'<p style="margin-top:14px;font-size:13.5px;color:#475569">Rückkehr-URL: <code>{pp_public_base}/paypal/return</code><br>Abbruch-URL: <code>{pp_public_base}/paypal/cancel</code></p>'
                        f'</div>'
                        f'<div class="admin-panel-box">'
                        f'<h3 style="margin-top:0">🏦 Bankverbindung für Vorkasse</h3>'
                        f'<form method="post" action="{prefix}/admin/bank" data-admin-ajax style="display:grid;gap:12px"><div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:12px">{bank_fields}</div><div><button>Bankdaten speichern</button><output data-admin-status></output></div></form>'
                        f'</div>'
                    )

                body = (
                    '<div class="admin-heading"><div><h2>👥 Benutzer &amp; Mitgliedschaften</h2><p>Benutzerkonten, individuelle Mitgliedschaften &amp; Creator-Pakete, Paketverwaltung, Bestellungen (inkl. Kanal-Abos) und PayPal zentral an einem Ort.</p></div></div>'
                    f'<nav class="admin-subtabs" aria-label="Benutzer- und Mitgliedschaftsbereiche">{um_subtabs}</nav>'
                    + tab_panel
                )
            elif section == 'channel_list':
                query = '%' + q.strip().lower() + '%'
                channels = db.execute('''SELECT c.*,u.username,(SELECT count(*) FROM videos v WHERE v.channel_id=c.id) AS video_count FROM channels c JOIN users u ON u.id=c.user_id WHERE lower(c.title) LIKE ? OR lower(c.name) LIKE ? OR lower(u.username) LIKE ? ORDER BY c.title COLLATE NOCASE LIMIT 200''', (query,query,query)).fetchall()
                from modules.live_gifts import ensure_live_gifts_tables
                from modules.monetization import format_sal_coins
                ensure_live_gifts_tables(db)
                ch_wallet_map = {
                    int(r['channel_id']): max(0, int(r['bal'] or 0))
                    for r in db.execute('SELECT channel_id, COALESCE(SUM(coins_cents), 0) AS bal FROM sal_coin_wallet_ledger WHERE channel_id>0 GROUP BY channel_id').fetchall()
                }
                rows = ''
                for c in channels:
                    form_id = f'channel-stats-{c["id"]}'
                    rows += (f'<tr><td><form id="{form_id}" method="post" action="{prefix}/admin/channels/{c["id"]}/statistics" data-admin-ajax></form><img src="{prefix}/channels/{c["id"]}/avatar" alt="" style="width:56px;height:56px;border-radius:50%;object-fit:cover"></td>'
                             f'<td><strong>{escape(c["title"])}</strong><br><small>@{escape(c["name"])}</small></td><td>{escape(c["username"])}</td><td>{c["video_count"]}</td>'
                             f'<td><label>Zusätzliche Abos<input form="{form_id}" type="number" name="subscribers" min="0" max="1000000000" value="{int(c["subscriber_boost"] or 0)}" required></label>'
                             f'<label>Zusätzliche Kanalaufrufe<input form="{form_id}" type="number" name="views" min="0" max="1000000000" value="{int(c["view_boost"] or 0)}" required></label></td>'
                             f'<td><div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center"><a class="button" href="{prefix}/@{escape(c["name"],quote=True)}">Ansehen</a> <form method="post" action="{prefix}/admin/channels/{c["id"]}/impersonate" data-no-spa style="margin:0"><button type="submit" class="secondary">🎭 Nachahmen</button></form> <a class="button" href="{prefix}/admin?section=channels">Verwalten</a> <button form="{form_id}">Speichern</button></div><output data-admin-status></output></td></tr>')
                body = ('<h2>Kanalliste</h2>'
                        + f'<form method="get" action="{prefix}/admin" data-admin-filter="channel-list"><input type="hidden" name="section" value="channel_list"><label>Suche nach Kanal oder Benutzer<input type="search" name="q" value="{escape(q,quote=True)}"></label></form>'
                        + f'<div id="channel-list"><p>{len(channels)} Kanäle angezeigt (maximal 200). Zusatzwerte werden zu den tatsächlichen Ereignissen addiert.</p>'
                        + f'<div class="table-scroll"><table style="min-width:950px"><thead><tr><th>Profilbild</th><th>Kanal</th><th>Benutzer</th><th>Videos</th><th>Zusatzwerte</th><th>Aktionen</th></tr></thead><tbody>{rows or "<tr><td colspan=6>Keine Kanäle gefunden.</td></tr>"}</tbody></table></div></div>')
            elif section == 'videos':
                if kind not in ('', 'video', 'short'):
                    raise HTTPException(422)
                query = '%' + q.strip().lower() + '%'
                cq = '%' + channel.strip().lower() + '%'
                aq = '%' + account.strip().lower() + '%'
                sort_columns = {'title':'v.title COLLATE NOCASE','status':'v.visibility','channel':'c.title COLLATE NOCASE','account':'u.username COLLATE NOCASE','date':'v.created_at'}
                if sort not in sort_columns or direction not in {'asc','desc'}:
                    raise HTTPException(422)
                sql = 'SELECT v.*,c.title AS channel_title,c.name AS channel_name,u.username FROM videos v JOIN channels c ON c.id=v.channel_id JOIN users u ON u.id=c.user_id WHERE (lower(v.title) LIKE ? OR lower(v.description) LIKE ? OR lower(c.title) LIKE ? OR lower(u.username) LIKE ?) AND (lower(c.title) LIKE ? OR lower(c.name) LIKE ?) AND lower(u.username) LIKE ? AND (?="" OR v.is_short=?) ORDER BY ' + sort_columns[sort] + ' ' + direction.upper() + ',v.id DESC LIMIT 200'
                rows = db.execute(sql, (query,query,query,query,cq,cq,aq,kind,1 if kind=='short' else 0)).fetchall()
                all_video_channels = db.execute('SELECT id, title, name FROM channels ORDER BY LOWER(title), id').fetchall()
                listing = ''
                for v in rows:
                    vid = v['id']
                    title = escape(v['title'], quote=True)
                    form_id = f'video-{vid}'
                    opts = ''.join(f'<option value="{x}" {"selected" if v["visibility"]==x else ""}>{label}</option>' for x,label in [('public','Öffentlich'),('private','Privat')])
                    v_ch_opts = ''.join(
                        f'<option value="{ch["id"]}" {"selected" if int(ch["id"]) == int(v["channel_id"]) else ""}>{escape(ch["title"])} (@{escape(ch["name"])})</option>'
                        for ch in all_video_channels
                    )
                    preview = f'<img src="{prefix}/api/videos/{vid}/thumbnail" alt="" loading="lazy" style="width:112px;aspect-ratio:16/9;object-fit:cover;border-radius:8px;background:#ddd">' if v['thumbnail'] else '<span>–</span>'
                    listing += (f'<tr><td><input type="checkbox" name="video_ids" value="{vid}" form="admin-video-bulk" aria-label="{title} auswählen"></td>'
                                f'<td>{preview}</td>'
                                f'<td><form id="{form_id}" method="post" action="{prefix}/admin/videos/{vid}" data-admin-ajax></form>'
                                f'<input form="{form_id}" name="title" maxlength="100" value="{title}" required aria-label="Titel">'
                                f'<small>{"Short" if v["is_short"] else "Video"}</small>'
                                f'<details><summary>Beschreibung</summary><textarea form="{form_id}" name="description" maxlength="5000" rows="3" aria-label="Beschreibung">{escape(v["description"])}</textarea></details></td>'
                                f'<td><select form="{form_id}" name="visibility" aria-label="Sichtbarkeit">{opts}</select>'
                                f'<label style="display:flex;align-items:center;gap:5px;margin-top:6px;font-size:12.5px"><input form="{form_id}" type="checkbox" name="is_movie" value="1" {"checked" if v["is_movie"] else ""} style="width:auto;margin:0"> 🎬 SAL Movie (VIP)</label>'
                                f'<input form="{form_id}" name="movie_genre" maxlength="60" value="{escape(v["movie_genre"] or "", quote=True)}" placeholder="Genre (optional)" style="font-size:12px">'
                                f'<input form="{form_id}" name="movie_year" maxlength="10" value="{escape(v["movie_year"] or "", quote=True)}" placeholder="Jahr (optional)" style="font-size:12px"></td>'
                                f'<td><select form="{form_id}" name="channel_id" aria-label="Kanal" style="max-width:190px">{v_ch_opts}</select></td>'
                                f'<td>{escape(v["username"])}</td>'
                                f'<td>{escape(v["created_at"][:10])}</td>'
                                f'<td><label>Aufrufe +<input form="{form_id}" type="number" name="views" min="0" max="1000000000" value="{v["view_boost"]}" required></label>'
                                f'<label>Likes +<input form="{form_id}" type="number" name="likes" min="0" max="1000000000" value="{v["like_boost"]}" required></label></td>'
                                f'<td><button form="{form_id}">Speichern</button><output data-admin-status></output></td></tr>')
                options = ''.join(f'<option value="{x}" {"selected" if kind==x else ""}>{label}</option>' for x,label in [('', 'Alle'),('video','Videos'),('short','Shorts')])
                sort_options = ''.join(f'<option value="{x}" {"selected" if sort==x else ""}>{label}</option>' for x,label in [('date','Datum'),('title','Titel'),('status','Status'),('channel','Kanal'),('account','Benutzer')])
                directions = ''.join(f'<option value="{x}" {"selected" if direction==x else ""}>{label}</option>' for x,label in [('asc','Aufsteigend'),('desc','Absteigend')])
                listing = listing or '<tr><td colspan="9">Keine Videos gefunden.</td></tr>'
                body = ('<div class="admin-heading"><div><h2>Videoliste</h2><p>Zusatzwerte werden zu den tatsächlichen Aufrufen und Likes addiert.</p></div></div>'
                        + f'<form id="admin-video-filter" method="get" action="{prefix}/admin" data-admin-filter="video-list" class="user-filter"><input type="hidden" name="section" value="videos"><input name="q" value="{escape(q,quote=True)}" placeholder="Titel, Beschreibung, Kanal oder Benutzer" aria-label="Suche"><select name="kind" aria-label="Kategorie">{options}</select><input name="channel" value="{escape(channel,quote=True)}" placeholder="Kanal" aria-label="Kanal"><input name="account" value="{escape(account,quote=True)}" placeholder="Benutzer" aria-label="Benutzer"><select name="sort" aria-label="Sortieren nach">{sort_options}</select><select name="direction" aria-label="Reihenfolge">{directions}</select></form>'
                        + f'<form id="admin-video-bulk" method="post" action="{prefix}/admin/videos/bulk" data-admin-ajax data-admin-bulk class="user-filter"><label>Aktion<select name="action"><option value="public">Öffentlich stellen</option><option value="private">Privat stellen</option><option value="delete">Löschen</option></select></label><button>Auf Auswahl anwenden</button><span data-admin-count>0 ausgewählt</span><output data-admin-status></output></form>'
                        + f'<div id="video-list"><p data-video-result-count>{len(rows)} Videos angezeigt (maximal 200).</p><div class="table-scroll"><table style="min-width:1100px"><thead><tr><th><input type="checkbox" data-admin-all aria-label="Alle angezeigten Videos auswählen"></th><th>Vorschau</th><th>Titel</th><th>Status</th><th>Kanal</th><th>Benutzer</th><th>Datum</th><th>Zusatz-Aufrufe / Likes</th><th>Aktion</th></tr></thead><tbody>{listing}</tbody></table></div></div>')
            elif section == 'movies' and tab == 'series':
                from modules.subscriptions import ensure_subscription_tables
                ensure_subscription_tables(db)
                show_priv_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone()
                show_priv_on = bool(show_priv_row and str(show_priv_row['value'] or '') == '1')
                priv_toggle_bar = (
                    f'<form method="post" action="{prefix}/admin/movies/settings" data-admin-ajax style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;padding:12px 16px;margin-bottom:16px">'
                    f'<label style="display:flex;align-items:center;gap:8px;margin:0;cursor:pointer;font-weight:600;color:#1e3a8a">'
                    f'<input type="checkbox" name="show_private" value="1" {"checked" if show_priv_on else ""} style="width:auto;margin:0">'
                    f'🔒 Auch private Videos &amp; Serienfolgen in SAL Movies anzeigen (für VIPs abspielbar)</label>'
                    f'<div style="display:flex;align-items:center;gap:8px"><button type="submit">Einstellung speichern</button><output data-admin-status></output></div></form>'
                )
                movies_subtabs = (
                    f'<div class="admin-subtabs" style="margin-bottom:16px">'
                    f'<a href="{prefix}/admin?section=movies&amp;tab=movies" class="admin-subtab">🎬 Filme</a>'
                    f'<a href="{prefix}/admin?section=movies&amp;tab=series" class="admin-subtab active">📺 Serien &amp; Staffeln</a>'
                    f'</div>'
                )
                body = (
                    f'<div class="admin-heading" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
                    f'<div><h2>📺 SAL Movies – Serien, Staffeln &amp; Folgen</h2>'
                    f'<p>Lege Serien &amp; Staffeln an, verknüpfe Kanäle und bearbeite Cover, Titel &amp; Beschreibung.</p></div>'
                    f'<a class="button" href="{prefix}/movies?tab=series" target="_blank">📺 Serien-Katalog öffnen</a></div>'
                    + movies_subtabs
                    + priv_toggle_bar
                    + render_admin_series_panel(db, prefix)
                )
            elif section == 'movies':
                from modules.subscriptions import ensure_subscription_tables
                ensure_subscription_tables(db)
                show_priv_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone()
                show_priv_on = bool(show_priv_row and str(show_priv_row['value'] or '') == '1')
                priv_toggle_bar = (
                    f'<form method="post" action="{prefix}/admin/movies/settings" data-admin-ajax style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;padding:12px 16px;margin-bottom:16px">'
                    f'<label style="display:flex;align-items:center;gap:8px;margin:0;cursor:pointer;font-weight:600;color:#1e3a8a">'
                    f'<input type="checkbox" name="show_private" value="1" {"checked" if show_priv_on else ""} style="width:auto;margin:0">'
                    f'🔒 Auch private Videos &amp; Serienfolgen in SAL Movies anzeigen (für VIPs abspielbar)</label>'
                    f'<div style="display:flex;align-items:center;gap:8px"><button type="submit">Einstellung speichern</button><output data-admin-status></output></div></form>'
                )
                movies_subtabs = (
                    f'<div class="admin-subtabs" style="margin-bottom:16px">'
                    f'<a href="{prefix}/admin?section=movies&amp;tab=movies" class="admin-subtab active">🎬 Filme</a>'
                    f'<a href="{prefix}/admin?section=movies&amp;tab=series" class="admin-subtab">📺 Serien &amp; Staffeln</a>'
                    f'</div>'
                )
                q_clean = q.strip().lower()
                g_filter = kind.strip()
                all_movies = db.execute(
                    '''SELECT v.*, c.title AS channel_title,
                              (SELECT count(*) FROM video_views w WHERE w.video_id=v.id) AS real_views,
                              (SELECT count(*) FROM video_reactions r WHERE r.video_id=v.id AND r.value=1) AS real_likes
                       FROM videos v
                       JOIN channels c ON c.id=v.channel_id
                       WHERE v.is_movie=1
                       ORDER BY v.created_at DESC, v.id DESC'''
                ).fetchall()
                genres_present = sorted({(m['movie_genre'] or '').strip() for m in all_movies if (m['movie_genre'] or '').strip()})
                filtered_movies = [
                    m for m in all_movies
                    if (not g_filter or (m['movie_genre'] or '').strip() == g_filter)
                    and (not q_clean or q_clean in (m['title'] or '').lower() or q_clean in (m['description'] or '').lower() or q_clean in (m['movie_genre'] or '').lower())
                ]
                all_channels_for_movies = db.execute(
                    "SELECT id, title, name FROM channels ORDER BY LOWER(title), id"
                ).fetchall()
                upload_ch_opts = '<option value="0">🎬 SAL Movies (Standardkanal)</option>' + ''.join(
                    f'<option value="{ch["id"]}">{escape(ch["title"])} (@{escape(ch["name"])})</option>'
                    for ch in all_channels_for_movies
                )
                movie_rows = ''
                for m in filtered_movies:
                    mid = m['id']
                    m_form = f'movie-edit-{mid}'
                    m_title = escape(m['title'] or '', quote=True)
                    m_genre = escape(m['movie_genre'] or '', quote=True)
                    m_year = escape(m['movie_year'] or '', quote=True)
                    vis_opts = ''.join(
                        f'<option value="{val}" {"selected" if m["visibility"] == val else ""}>{lbl}</option>'
                        for val, lbl in [('public', 'Öffentlich (SAL Movies)'), ('private', 'Privat / Entwurf')]
                    )
                    m_ch_opts = ''.join(
                        f'<option value="{ch["id"]}" {"selected" if int(ch["id"]) == int(m["channel_id"]) else ""}>{escape(ch["title"])} (@{escape(ch["name"])})</option>'
                        for ch in all_channels_for_movies
                    )
                    thumb_v = quote(str(m['thumbnail'] or '')[-12:], safe='')
                    preview = (
                        f'<img src="{prefix}/api/videos/{mid}/thumbnail?v={thumb_v}" alt="" loading="lazy" '
                        f'style="width:210px;max-width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:10px;background:#0f172a;display:block">'
                        if m['thumbnail']
                        else '<div style="width:210px;max-width:100%;aspect-ratio:16/9;border-radius:10px;background:#1e293b;color:#fff;display:grid;place-items:center;font-size:32px">🎬</div>'
                    )
                    vis_badge = (
                        '<span style="display:inline-block;padding:2px 8px;border-radius:999px;background:#dcfce7;color:#166534;font-size:11.5px;font-weight:700">🟢 Öffentlich</span>'
                        if m['visibility'] == 'public'
                        else '<span style="display:inline-block;padding:2px 8px;border-radius:999px;background:#fef3c7;color:#92400e;font-size:11.5px;font-weight:700">🔒 Privat</span>'
                    )
                    movie_rows += (
                        f'<article class="card" style="margin:0;padding:16px;border:1px solid #e2e8f0;border-radius:14px;background:#fff">'
                        f'<div style="display:flex;gap:18px;flex-wrap:wrap;align-items:flex-start">'
                        f'<div style="flex:none;width:210px;max-width:100%">{preview}'
                        f'<label style="font-size:12px;display:block;margin-top:8px;color:#334155"><strong>🖼 Cover ersetzen</strong>'
                        f'<input form="{m_form}" type="file" name="poster" accept="image/jpeg,image/png,image/webp" style="font-size:11.5px;margin-top:4px"></label></div>'
                        f'<div style="flex:1;min-width:260px;display:grid;gap:10px">'
                        f'<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">'
                        f'<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">{vis_badge}'
                        f'<span style="font-size:12.5px;color:#334155">📺 <strong>{escape(m["channel_title"])}</strong></span>'
                        f'<span style="font-size:12px;color:#64748b">👁 {m["real_views"]} · 👍 {m["real_likes"]} · {escape(str(m["created_at"] or "")[:10])}</span></div>'
                        f'<div style="display:flex;gap:6px;flex-wrap:wrap">'
                        f'<a class="button" href="{prefix}/watch/{mid}" target="_blank" style="padding:5px 10px;font-size:12.5px">▶ Abspielen</a>'
                        f'<button form="{m_form}" style="padding:5px 12px;font-size:12.5px;background:#1e40af;color:#fff">💾 Speichern</button>'
                        f'<form method="post" action="{prefix}/admin/movies/{mid}/delete" data-admin-ajax onsubmit="return confirm(\'Film endgültig aus SAL Movies und vom Server löschen?\')" style="margin:0">'
                        f'<button class="danger" style="padding:5px 10px;font-size:12.5px">Löschen</button></form></div></div>'
                        f'<form id="{m_form}" method="post" action="{prefix}/admin/movies/{mid}" enctype="multipart/form-data" data-admin-ajax style="display:none"></form>'
                        f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px">'
                        f'<label style="margin:0;font-size:12px">Filmtitel *<input form="{m_form}" name="title" maxlength="100" value="{m_title}" required style="font-weight:700"></label>'
                        f'<label style="margin:0;font-size:12px">Kanal<select form="{m_form}" name="channel_id">{m_ch_opts}</select></label>'
                        f'<label style="margin:0;font-size:12px">Genre<input form="{m_form}" name="movie_genre" list="sal-movie-genres" maxlength="60" value="{m_genre}" placeholder="Genre"></label>'
                        f'<label style="margin:0;font-size:12px">Jahr<input form="{m_form}" name="movie_year" maxlength="10" value="{m_year}" placeholder="2026"></label>'
                        f'<label style="margin:0;font-size:12px">Sichtbarkeit<select form="{m_form}" name="visibility">{vis_opts}</select></label>'
                        f'</div>'
                        f'<label style="margin:0;font-size:12px">Beschreibung<textarea form="{m_form}" name="description" maxlength="5000" rows="2" placeholder="Filmbeschreibung …">{escape(m["description"] or "")}</textarea></label>'
                        f'<div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center">'
                        f'<label style="margin:0;font-size:12px;display:flex;align-items:center;gap:6px">Aufrufe +<input form="{m_form}" type="number" name="views" min="0" max="1000000000" value="{m["view_boost"]}" style="width:95px" required></label>'
                        f'<label style="margin:0;font-size:12px;display:flex;align-items:center;gap:6px">Likes +<input form="{m_form}" type="number" name="likes" min="0" max="1000000000" value="{m["like_boost"]}" style="width:95px" required></label>'
                        f'<output data-admin-status style="font-size:12.5px;font-weight:600"></output></div>'
                        f'</div></div></article>'
                    )
                genre_filter_opts = '<option value="">Alle Genres</option>' + ''.join(
                    f'<option value="{escape(g, quote=True)}" {"selected" if g == g_filter else ""}>{escape(g)}</option>'
                    for g in genres_present
                )
                suggested_genres = sorted(set(genres_present) | {'Action', 'Abenteuer', 'Animation', 'Comedy', 'Dokumentation', 'Drama', 'Fantasy', 'Horror', 'Konzertfilm', 'Krimi', 'Musikfilm', 'Sci-Fi', 'Thriller'})
                genre_datalist = '<datalist id="sal-movie-genres">' + ''.join(f'<option value="{escape(g, quote=True)}"></option>' for g in suggested_genres) + '</datalist>'
                body = (
                    f'{genre_datalist}'
                    f'<div class="admin-heading" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
                    f'<div><h2>🎬 SAL Movies – Unabhängige Filmverwaltung</h2>'
                    f'<p>Lade Filme direkt und unabhängig von Benutzerkanälen in den exklusiven SAL Movies Katalog hoch.</p></div>'
                    f'<a class="button" href="{prefix}/movies" target="_blank">🎬 SAL Movies öffnen</a></div>'
                    + movies_subtabs
                    + priv_toggle_bar
                    + f'<details style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:16px 18px;margin-bottom:20px">'
                    f'<summary style="cursor:pointer;font-weight:800;font-size:15.5px;color:#0f172a">➕ Neuen Film für SAL Movies hochladen</summary>'
                    f'<form id="admin-movie-upload-form" method="post" action="{prefix}/admin/movies/upload" enctype="multipart/form-data" style="margin-top:14px">'
                    f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px">'
                    f'<label>Filmtitel *<input name="title" required maxlength="100" placeholder="z. B. SAL Dokumentation 2026"></label>'
                    f'<label>Genre<input name="movie_genre" list="sal-movie-genres" maxlength="60" placeholder="z. B. Dokumentation, Action, Drama"></label>'
                    f'<label>Erscheinungsjahr<input name="movie_year" maxlength="10" placeholder="z. B. 2026"></label>'
                    f'<label>Kanal<select name="channel_id">{upload_ch_opts}</select></label>'
                    f'<label>Sichtbarkeit<select name="visibility"><option value="public" selected>Öffentlich (sofort in SAL Movies)</option><option value="private">Privat (Entwurf)</option></select></label>'
                    f'</div>'
                    f'<label style="margin-top:10px">Filmbeschreibung<textarea name="description" rows="3" maxlength="5000" placeholder="Kurze Inhaltsangabe zum Film …"></textarea></label>'
                    f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:10px">'
                    f'<label>Videodatei (MP4 oder WebM, max. 20 GiB) *<input type="file" name="video" accept=".mp4,.webm,video/mp4,video/webm" required></label>'
                    f'<label>Poster / Vorschaubild (JPG, PNG, WebP – optional)<input type="file" name="poster" accept="image/jpeg,image/png,image/webp"><small style="display:block;color:#64748b">Wird kein Poster gewählt, wird automatisch ein Vorschaubild aus dem Film erzeugt.</small></label>'
                    f'</div>'
                    f'<div id="admin-movie-progress-wrap" hidden style="margin-top:14px">'
                    f'<div style="display:flex;justify-content:space-between;font-size:13px;font-weight:600;margin-bottom:4px">'
                    f'<span id="admin-movie-progress-label">Upload wird vorbereitet …</span>'
                    f'<span id="admin-movie-progress-pct">0%</span></div>'
                    f'<progress id="admin-movie-progress-bar" max="100" value="0" style="width:100%;height:14px"></progress>'
                    f'</div>'
                    f'<div style="display:flex;align-items:center;gap:12px;margin-top:14px;flex-wrap:wrap">'
                    f'<button type="submit" id="admin-movie-upload-btn">🎬 Film hochladen</button>'
                    f'<output id="admin-movie-upload-status" role="status" style="font-weight:600"></output>'
                    f'</div></form></details>'
                    f'<form method="get" action="{prefix}/admin" data-admin-filter="movie-list" class="user-filter">'
                    f'<input type="hidden" name="section" value="movies">'
                    f'<input type="search" name="q" value="{escape(q, quote=True)}" placeholder="Filme nach Titel, Beschreibung oder Genre durchsuchen …" aria-label="Suche">'
                    f'<select name="kind" aria-label="Genre">{genre_filter_opts}</select>'
                    f'<button type="submit">Filtern</button></form>'
                    f'<div id="movie-list" data-admin-refresh>'
                    f'<p><strong>{len(filtered_movies)}</strong> von {len(all_movies)} Filmen in SAL Movies angezeigt.</p>'
                    f'<div style="display:grid;gap:14px">{movie_rows or "<p>Noch keine Filme in SAL Movies vorhanden. Lade oben deinen ersten Film hoch.</p>"}</div></div>'
                    f'''<script>
                    (() => {{
                      const form = document.getElementById("admin-movie-upload-form");
                      if (!form || form.dataset.bound) return;
                      form.dataset.bound = "1";
                      const btn = document.getElementById("admin-movie-upload-btn");
                      const statusEl = document.getElementById("admin-movie-upload-status");
                      const wrap = document.getElementById("admin-movie-progress-wrap");
                      const bar = document.getElementById("admin-movie-progress-bar");
                      const pctEl = document.getElementById("admin-movie-progress-pct");
                      const lblEl = document.getElementById("admin-movie-progress-label");
                      const fmtMb = (b) => (b / (1024 * 1024)).toFixed(1) + " MB";
                      form.addEventListener("submit", (ev) => {{
                        ev.preventDefault();
                        const fd = new FormData(form);
                        btn.disabled = true;
                        wrap.hidden = false;
                        bar.value = 0;
                        pctEl.textContent = "0%";
                        lblEl.textContent = "Film wird hochgeladen …";
                        statusEl.textContent = "";
                        statusEl.style.color = "";
                        const xhr = new XMLHttpRequest();
                        xhr.open("POST", form.action, true);
                        xhr.withCredentials = true;
                        xhr.upload.onprogress = (e) => {{
                          if (e.lengthComputable && e.total > 0) {{
                            const pct = Math.min(99, Math.round((e.loaded / e.total) * 100));
                            bar.value = pct;
                            pctEl.textContent = pct + "%";
                            lblEl.textContent = "Hochladen: " + fmtMb(e.loaded) + " / " + fmtMb(e.total);
                          }}
                        }};
                        xhr.upload.onload = () => {{
                          bar.value = 100;
                          pctEl.textContent = "100%";
                          lblEl.textContent = "Film wird verarbeitet & Vorschaubild erzeugt …";
                        }};
                        xhr.onload = () => {{
                          btn.disabled = false;
                          let payload = null;
                          try {{ payload = JSON.parse(xhr.responseText || "{{}}"); }} catch (_) {{}}
                          if (xhr.status >= 200 && xhr.status < 300 && payload && payload.ok) {{
                            statusEl.style.color = "#166534";
                            statusEl.textContent = "✅ Film erfolgreich zu SAL Movies hochgeladen!" + (payload.warning ? " (" + payload.warning + ")" : "");
                            form.reset();
                            setTimeout(() => location.reload(), 650);
                          }} else {{
                            statusEl.style.color = "#991b1b";
                            statusEl.textContent = "⚠️ " + ((payload && payload.detail) || ("Upload fehlgeschlagen (HTTP " + xhr.status + ")"));
                          }}
                        }};
                        xhr.onerror = () => {{
                          btn.disabled = false;
                          statusEl.style.color = "#991b1b";
                          statusEl.textContent = "⚠️ Netzwerkfehler beim Film-Upload.";
                        }};
                        xhr.send(fd);
                      }});
                    }})();
                    </script>'''
                )
            elif section == 'statistics':
                data = statistics(db)
                channel_rows = ''.join(f'<tr><td><form id="stats-channel-{c["id"]}" method="post" action="{prefix}/admin/statistics/channels/{c["id"]}" data-admin-ajax></form><strong>{escape(c["title"])}</strong></td><td>{c["subscribers"]}</td>'
                                       f'<td><input form="stats-channel-{c["id"]}" type="number" name="subscribers" min="0" max="1000000000" value="{c["subscriber_boost"]}" required aria-label="Zusätzliche Abos"></td>'
                                       f'<td><button form="stats-channel-{c["id"]}">Speichern</button><output data-admin-status></output></td></tr>' for c in data['channels'])
                video_rows = ''.join(f'<tr><td><form id="stats-video-{v["id"]}" method="post" action="{prefix}/admin/statistics/videos/{v["id"]}" data-admin-ajax></form><strong>{escape(v["title"])}</strong><br><small>{escape(v["channel_title"])}</small></td><td>{v["views"]} · {v["likes"]}</td>'
                                     f'<td><input form="stats-video-{v["id"]}" type="number" name="views" min="0" max="1000000000" value="{v["view_boost"]}" required aria-label="Zusätzliche Aufrufe"> <input form="stats-video-{v["id"]}" type="number" name="likes" min="0" max="1000000000" value="{v["like_boost"]}" required aria-label="Zusätzliche Likes"></td>'
                                     f'<td><button form="stats-video-{v["id"]}">Speichern</button><output data-admin-status></output></td></tr>' for v in data['videos'])
                body = ('<p>Zusätzliche Werte werden zu den tatsächlichen Ereignissen addiert; diese bleiben unverändert.</p>'
                        + '<h2>Kanäle</h2><div class="table-scroll"><table><thead><tr><th>Kanal</th><th>Tatsächliche Abos</th><th>Zusätzliche Abos</th><th>Aktion</th></tr></thead><tbody>' + (channel_rows or '<tr><td colspan="4">Keine Kanäle vorhanden.</td></tr>') + '</tbody></table></div>'
                        + '<h2>Videos</h2><div class="table-scroll"><table><thead><tr><th>Video</th><th>Tatsächliche Aufrufe · Likes</th><th>Zusätzliche Aufrufe / Likes</th><th>Aktion</th></tr></thead><tbody>' + (video_rows or '<tr><td colspan="4">Keine Videos vorhanden.</td></tr>') + '</tbody></table></div>')
            else:
                ensure_series_tables(db)
                ch_tab = tab if tab in {'', 'all', 'memberships', 'paid_ads', 'movies', 'music'} else 'all'
                if not ch_tab:
                    ch_tab = 'all'
                all_channels = db.execute('''SELECT channels.*,users.username,
                                         music_artist_channels.artist_id AS music_artist_id
                                         FROM channels JOIN users ON users.id=channels.user_id
                                         LEFT JOIN music_artist_channels ON music_artist_channels.channel_id=channels.id
                                         ORDER BY channels.title COLLATE NOCASE''').fetchall()
                owners = db.execute('SELECT id,username FROM users WHERE status=? ORDER BY username', ('active',)).fetchall()
                music_artists, music_labels, music_error = [], [], ''
                try:
                    music_artists = music_api('GET', '/api/platform/video/admin/artists').get('artists', [])
                    music_labels = music_api('GET', '/api/platform/video/admin/labels').get('labels', [])
                except (RuntimeError, httpx.HTTPError) as exc:
                    music_error = str(exc)

                cnt_all = len(all_channels)
                cnt_mem = sum(1 for c in all_channels if c['memberships_enabled'])
                cnt_ads = sum(1 for c in all_channels if c['paid_ads_enabled'])
                cnt_mov = sum(1 for c in all_channels if ('sal_movies_enabled' in c.keys() and c['sal_movies_enabled']))
                cnt_mus = sum(1 for c in all_channels if c['music_artist_id'])

                channels = [
                    c for c in all_channels
                    if (ch_tab == 'all')
                    or (ch_tab == 'memberships' and c['memberships_enabled'])
                    or (ch_tab == 'paid_ads' and c['paid_ads_enabled'])
                    or (ch_tab == 'movies' and ('sal_movies_enabled' in c.keys() and c['sal_movies_enabled']))
                    or (ch_tab == 'music' and c['music_artist_id'])
                ]

                from modules.live_gifts import ensure_live_gifts_tables
                from modules.monetization import format_sal_coins
                ensure_live_gifts_tables(db)
                ch_wallet_map = {
                    int(r['channel_id']): max(0, int(r['bal'] or 0))
                    for r in db.execute('SELECT channel_id, COALESCE(SUM(coins_cents), 0) AS bal FROM sal_coin_wallet_ledger WHERE channel_id>0 GROUP BY channel_id').fetchall()
                }
                rows = ''
                for c in channels:
                    options = ''.join(f'<option value="{u["id"]}" {"selected" if u["id"] == c["user_id"] else ""}>{escape(u["username"])}</option>' for u in owners)
                    assigned = next((artist for artist in music_artists if artist.get('id') == c['music_artist_id']), None)
                    artist_options = '<option value="">Nicht mit SAL Music verknüpft</option>' + ''.join(
                        f'<option value="{int(artist["id"])}" {"selected" if c["music_artist_id"] == artist.get("id") else ""} '
                        f'{"disabled" if artist.get("video_channel_id") and artist.get("video_channel_id") != c["id"] else ""}>{escape(str(artist["name"]))}'
                        f'{" (bereits anderer Channel)" if artist.get("video_channel_id") and artist.get("video_channel_id") != c["id"] else ""}</option>'
                        for artist in music_artists)
                    music_form = (f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/music-artist" data-admin-ajax style="display:flex;gap:6px;flex-wrap:wrap;align-items:center"><select name="artist_id" style="max-width:210px">{artist_options}</select><button>Speichern</button><output data-admin-status></output></form>'
                                  if music_artists else f'<small style="color:#64748b">{escape(music_error or "SAL-Music-Artists werden geladen.")}</small>')
                    label_options = '<option value="0">Kein Label</option>' + ''.join(
                        f'<option value="{int(label["id"])}" {"selected" if label.get("video_channel_id") == c["id"] else ""} '
                        f'{"disabled" if label.get("video_channel_id") and label.get("video_channel_id") != c["id"] else ""}>'
                        f'{escape(str(label["name"]))}{" (bereits anderer Channel)" if label.get("video_channel_id") and label.get("video_channel_id") != c["id"] else ""}</option>' for label in music_labels)
                    if music_labels:
                        music_form += f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/music-label" data-admin-ajax style="display:flex;gap:6px;flex-wrap:wrap;align-items:center"><select name="label_id" style="max-width:210px" aria-label="SAL Music Label">{label_options}</select><button>Label speichern</button><output data-admin-status></output></form>'
                    link_state = f'<span class="admin-pill" style="background:#ede9fe;color:#5b21b6">♫ {escape(str(assigned["name"]))}</span>' if assigned else '<small style="color:#94a3b8">Nicht verknüpft</small>'
                    mem_enabled = bool(c['memberships_enabled'])
                    paid_ads_enabled = bool(c['paid_ads_enabled'])
                    movies_enabled = bool('sal_movies_enabled' in c.keys() and c['sal_movies_enabled'])
                    monetize_col = (
                        f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/memberships-toggle" data-admin-ajax style="margin:0 0 6px">'
                        f'<input type="hidden" name="enable" value="{"0" if mem_enabled else "1"}">'
                        f'<button type="submit" style="width:100%;text-align:left;background:{"#15803d" if mem_enabled else "#475569"}!important;color:#fff!important">'
                        f'{"★ Mitgliedschaften: Aktiv" if mem_enabled else "☆ Mitgliedschaften: Aus"}</button>'
                        f'<output data-admin-status></output></form>'
                        f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/paid-ads-toggle" data-admin-ajax style="margin:0 0 6px">'
                        f'<input type="hidden" name="enable" value="{"0" if paid_ads_enabled else "1"}">'
                        f'<button type="submit" style="width:100%;text-align:left;background:{"#15803d" if paid_ads_enabled else "#475569"}!important;color:#fff!important">'
                        f'{"💰 Bezahlte Werbung: Aktiv" if paid_ads_enabled else "💰 Bezahlte Werbung: Aus"}</button>'
                        f'<output data-admin-status></output></form>'
                        f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/movies-toggle" data-admin-ajax style="margin:0">'
                        f'<input type="hidden" name="enable" value="{"0" if movies_enabled else "1"}">'
                        f'<button type="submit" style="width:100%;text-align:left;background:{"#15803d" if movies_enabled else "#475569"}!important;color:#fff!important">'
                        f'{"🎬 SAL Movies: Aktiv" if movies_enabled else "🎬 SAL Movies: Aus"}</button>'
                        f'<output data-admin-status></output></form>'
                    )
                    ch_bal_c = ch_wallet_map.get(int(c["id"]), 0)
                    ch_wallet_box = (
                        f'<div style="margin-top:6px"><span class="admin-pill" style="background:#ecfdf5;color:#166534;font-weight:700">🪙 {escape(format_sal_coins(ch_bal_c))}</span>'
                        f'<details style="margin-top:4px"><summary style="cursor:pointer;font-size:12px;font-weight:700">🪙 Channel-Coins +/-</summary>'
                        f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/wallet-adjust" data-admin-ajax style="display:grid;gap:4px;margin-top:5px;padding:7px;border:1px solid #cbd5e1;border-radius:8px;background:#f8fafc">'
                        f'<select name="mode" style="font-size:12px;padding:4px 6px"><option value="add">➕ Erhöhen (+)</option><option value="sub">➖ Verringern (-)</option><option value="set">🎯 Direkt setzen (=)</option></select>'
                        f'<input name="amount" type="text" required placeholder="Betrag z. B. 5,00" style="font-size:12px;padding:4px 6px">'
                        f'<input name="note" type="text" maxlength="160" placeholder="Grund (optional)" style="font-size:12px;padding:4px 6px">'
                        f'<button type="submit" style="font-size:12px;padding:4px 8px">Buchen</button><output data-admin-status style="font-size:11px"></output></form></details></div>'
                    )
                    rows += (f'<tr>'
                             f'<td><div style="display:flex;align-items:center;gap:10px"><img src="{prefix}/channels/{c["id"]}/avatar" alt="" loading="lazy" style="width:42px;height:42px;border-radius:50%;object-fit:cover;background:#e2e8f0;flex:none" onerror="this.style.display=\'none\'"><div><strong>{escape(c["title"])}</strong><br><small style="color:#64748b">@{escape(c["name"])}</small> · <a href="{prefix}/@{escape(c["name"], quote=True)}" style="font-size:12px">↗ Öffnen</a></div></div>{ch_wallet_box}</td>'
                             f'<td style="min-width:205px">{monetize_col}</td>'
                             f'<td>{link_state}{music_form}</td>'
                             f'<td><form method="post" action="{prefix}/admin/channels/{c["id"]}/owner" data-admin-ajax style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0 0 8px"><select name="user_id" style="max-width:150px">{options}</select><button>Inhaber</button><output data-admin-status></output></form>'
                             f'<div class="user-actions"><form method="post" action="{prefix}/admin/channels/{c["id"]}/impersonate" data-no-spa><button type="submit" class="secondary">🎭 Nachahmen</button></form>'
                             f'<form method="post" action="{prefix}/admin/channels/{c["id"]}/delete" data-admin-ajax onsubmit="return confirm(\'Kanal samt Videos wirklich löschen?\')"><button class="danger" type="submit">Löschen</button><output data-admin-status></output></form></div></td></tr>')
                ch_tabs_html = ''.join(
                    f'<a href="{prefix}/admin?section=channels&tab={k}" class="admin-subtab {"active" if ch_tab == k else ""}">{lbl}</a>'
                    for k, lbl in [
                        ('all', f'Alle Kanäle ({cnt_all})'),
                        ('memberships', f'★ Mitgliedschaften ({cnt_mem})'),
                        ('paid_ads', f'💰 Bezahlte Werbung ({cnt_ads})'),
                        ('movies', f'🎬 SAL Movies ({cnt_mov})'),
                        ('music', f'♫ SAL Music ({cnt_mus})'),
                    ]
                )
                body = (
                    '<div class="admin-heading"><div><h2>Channel Verwaltung</h2><p>Monetarisierung, SAL-Music-Verknüpfung und Inhaber zentral steuern.</p></div></div>'
                    f'<nav class="admin-subtabs" aria-label="Kanalfilter">{ch_tabs_html}</nav>'
                    '<div class="user-filter" style="margin:12px 0!important"><input type="search" data-admin-search="channels-admin-table" placeholder="Kanal, @Handle oder Inhaber filtern …" aria-label="Kanäle filtern"></div>'
                    f'<div class="table-scroll"><table id="channels-admin-table" style="min-width:980px"><thead><tr><th>Channel</th><th>Monetarisierung</th><th>SAL Music Artist &amp; Label</th><th>Inhaber &amp; Aktionen</th></tr></thead><tbody>{rows or "<tr><td colspan=4>Keine Channels in diesem Filter vorhanden.</td></tr>"}</tbody></table></div>'
                )
        styles = '''<style>.admin-layout{display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}.admin-nav{background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:10px;position:sticky;top:80px}.admin-nav a{display:block;padding:11px 14px;border-radius:8px;color:#334155;font-weight:600}.admin-nav a.active,.admin-nav a:hover{background:#ffe8ee;color:#be123c}.admin-content{min-width:0;margin:0}.admin-subtabs{display:flex;gap:6px;flex-wrap:wrap;margin:14px 0 18px;padding-bottom:10px;border-bottom:1px solid #e2e8f0}.admin-subtab{display:inline-flex;align-items:center;padding:8px 14px;border-radius:999px;background:#f1f5f9;color:#334155;font-size:13.5px;font-weight:700;text-decoration:none;transition:background .15s}.admin-subtab:hover{background:#e2e8f0;color:#0f172a}.admin-subtab.active{background:#be123c;color:#fff}.admin-panel-box{background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:18px;margin:14px 0}.admin-panel-box h3{margin:0 0 12px;font-size:16px}.admin-form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}.admin-form-grid label{margin:0;font-size:13.5px;font-weight:600;color:#334155}.admin-form-grid input{margin-top:5px}.role-chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}.role-chip{display:inline-flex!important;align-items:center;gap:4px;margin:0!important;padding:3px 8px;border-radius:999px;background:#f1f5f9;border:1px solid #cbd5e1;font-size:12px;font-weight:600;cursor:pointer}.role-chip input{width:auto!important;margin:0!important}.admin-pill{display:inline-block;padding:3px 9px;border-radius:999px;background:#f1f5f9;color:#334155;font-size:12px;font-weight:600}.admin-content table{width:100%;border-collapse:collapse}.admin-content th,.admin-content td{text-align:left;padding:10px;border-bottom:1px solid #8884;vertical-align:top}.admin-content input,.admin-content select{margin:3px 0}.admin-content textarea{width:100%;min-width:160px}.admin-content form{margin:8px 0}.admin-content form:empty{display:none}.admin-content button.danger{background:#b91c1c;color:#fff}.admin-content output[data-admin-status]{display:block;min-height:1em;font-size:12px;color:#64748b}.admin-content output[data-failed=true]{color:#b91c1c}.admin-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}.admin-heading h2,.admin-heading h3{margin:0}.admin-heading p{margin:4px 0;color:#64748b}.admin-content dialog{width:min(560px,92vw);padding:24px;border:1px solid #e2e8f0;border-radius:14px}.admin-content dialog::backdrop{background:#0008}.admin-content dialog h2{margin-top:0}.admin-dialog-actions{display:flex;gap:8px;flex-wrap:wrap}.user-filter{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:14px 0!important}.user-filter input[name=q],.user-filter input[type=search]{max-width:380px;min-width:200px}.table-scroll{overflow-x:auto}.users-table{min-width:920px}.users-table input{min-width:150px}.users-table td:last-child{min-width:235px}.user-actions{display:flex;gap:6px;flex-wrap:wrap}.admin-content .user-actions form{margin:0}.user-actions button{padding:9px 11px!important}.user-actions small{align-self:center}@media(max-width:820px){.admin-layout{grid-template-columns:150px minmax(0,1fr);gap:14px}.admin-nav{padding:6px}.admin-nav a{padding:9px 8px;font-size:14px}}</style>'''
        return page('Admin CP · ' + sections[section], '<style>.layout main{min-width:0}</style>' + styles + '<div class="admin-layout"><nav class="admin-nav" aria-label="Admin-Menü">' + menu + '</nav><div class="card admin-content" id="admin-content" data-admin-refresh>' + body + '</div></div><script src="' + prefix + '/admin-ajax.js" defer></script>', actor['username'])


    @app.post('/admin/videos/bulk')
    def admin_bulk_videos(request: Request, action: str = Form(...), video_ids: list[str] = Form([])):
        require_admin(request)
        if action not in {'public','private','delete'} or not 1 <= len(video_ids) <= 200 or len(set(video_ids)) != len(video_ids) or any(not re.fullmatch(r'[a-f0-9]{32}', v) for v in video_ids):
            raise HTTPException(422, 'Ungueltige Auswahl.')
        marks = ','.join('?' for _ in video_ids)
        files = []
        with database() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute(f'SELECT id,filename,cloud_item_id FROM videos WHERE id IN ({marks})', video_ids).fetchall()
            if len(rows) != len(video_ids):
                raise HTTPException(404, 'Ein Video wurde nicht gefunden.')
            if action != 'delete':
                from modules.channel_club import check_publication
                check_publication(db, video_ids, action)
                db.execute(f"UPDATE videos SET published_at=CASE WHEN ?='public' AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END,visibility=? WHERE id IN ({marks})", (action,action,*video_ids))
            else:
                if any(row['cloud_item_id'] for row in rows):
                    raise HTTPException(409, 'Cloud-Videos koennen nicht gemeinsam geloescht werden.')
                db.execute(f'DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN ({marks}))', video_ids)
                for table in ('video_comments','video_reactions','video_views','content_reports','playlist_videos','podcast_episodes'):
                    db.execute(f'DELETE FROM {table} WHERE video_id IN ({marks})', video_ids)
                db.execute(f"UPDATE channels SET trailer_video_id='' WHERE trailer_video_id IN ({marks})", video_ids)
                db.execute(f'DELETE FROM videos WHERE id IN ({marks})', video_ids)
                root = get_data_dir()
                files = [dict(row) for row in rows]
        for row in files:
            vid = row['id']
            if re.fullmatch(re.escape(vid) + r'\.(mp4|webm)', row['filename']):
                (root / 'videos' / row['filename']).unlink(missing_ok=True)
            folder = root / 'images'
            if folder.exists():
                for image in folder.glob(vid + '-*.*'):
                    if re.fullmatch(re.escape(vid) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', image.name):
                        image.unlink(missing_ok=True)
        from modules.cache_layer import invalidate_feed_cache
        invalidate_feed_cache()
        return result('videos')

    @app.post('/admin/videos/{video_id}/boost')
    def admin_video_boost(video_id: str, request: Request, views: int = Form(...), likes: int = Form(...)):
        require_admin(request)
        if not re.fullmatch(r'[a-f0-9]{32}', video_id):
            raise HTTPException(404)
        with database() as db:
            set_video_boost(db, video_id, views, likes)
        from fastapi.responses import JSONResponse
        return JSONResponse({'ok': True, 'views': views, 'likes': likes})

    @app.post('/admin/channels/{channel_id}/movies-toggle')
    def admin_toggle_channel_movies(channel_id: int, request: Request, enable: str = Form('0')):
        require_admin(request)
        flag = 1 if enable in {'1', 'true', 'on', 'yes'} else 0
        with database() as db:
            ensure_series_tables(db)
            db.execute('UPDATE channels SET sal_movies_enabled=? WHERE id=?', (flag, channel_id))
        return result('channels')

    @app.post('/admin/movies/settings')
    def admin_movies_settings(request: Request, show_private: str = Form('')):
        require_admin(request)
        val = '1' if show_private in {'1', 'true', 'on', 'yes'} else '0'
        with database() as db:
            db.execute(
                "INSERT INTO video_settings(key,value) VALUES ('sal_movies_show_private',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (val,),
            )
        from modules.cache_layer import invalidate_feed_cache
        invalidate_feed_cache()
        return result('movies')

    @app.post('/admin/movies/upload')
    async def admin_upload_movie(
        request: Request,
        title: str = Form(...),
        description: str = Form(''),
        movie_genre: str = Form(''),
        movie_year: str = Form(''),
        visibility: str = Form('public'),
        channel_id: int = Form(0),
        video: UploadFile = File(...),
        poster: Optional[UploadFile] = File(None),
    ):
        actor = require_admin(request)
        clean_title = title.strip()
        if not 1 <= len(clean_title) <= 100 or len(description) > 5000 or visibility not in {'public', 'private'}:
            raise HTTPException(422, 'Bitte gültigen Titel (1–100 Zeichen), Beschreibung und Sichtbarkeit angeben.')
        orig_name = (video.filename or '').lower()
        content_type = (video.content_type or '').lower()
        if orig_name.endswith('.webm') or content_type == 'video/webm':
            ext = 'webm'
        elif orig_name.endswith('.mp4') or content_type in {'video/mp4', 'application/octet-stream', ''}:
            ext = 'mp4'
        else:
            raise HTTPException(422, 'Nur MP4- und WebM-Videodateien werden unterstützt.')

        data_dir = get_data_dir()
        video_id = secrets.token_hex(16)
        v_folder = data_dir / 'videos'
        i_folder = data_dir / 'images'
        v_path = v_folder / f'{video_id}.{ext}'
        poster_name = ''
        poster_path = None
        max_upload_bytes = 20 * 1024**3
        created_video = False

        def _cleanup():
            if created_video:
                try:
                    v_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if poster_path is not None:
                try:
                    poster_path.unlink(missing_ok=True)
                except OSError:
                    pass

        try:
            v_folder.mkdir(parents=True, exist_ok=True)
            total_bytes = 0
            signature = b''
            with v_path.open('xb') as out:
                created_video = True
                while True:
                    chunk = await video.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_upload_bytes:
                        raise HTTPException(413, 'Der Film überschreitet das maximale Upload-Limit von 20 GiB.')
                    if len(signature) < 16:
                        signature = (signature + chunk)[:16]
                    out.write(chunk)
            if total_bytes == 0:
                raise HTTPException(422, 'Die hochgeladene Videodatei ist leer.')
            valid_mp4 = len(signature) >= 12 and signature[4:8] == b'ftyp'
            valid_webm = signature.startswith(b'\x1a\x45\xdf\xa3')
            if ext == 'mp4' and not valid_mp4:
                if valid_webm:
                    new_path = v_folder / f'{video_id}.webm'
                    v_path.rename(new_path)
                    v_path = new_path
                    ext = 'webm'
                else:
                    raise HTTPException(422, 'Ungültige Videodatei. Bitte eine gültige MP4- oder WebM-Datei hochladen.')
            elif ext == 'webm' and not valid_webm:
                if valid_mp4:
                    new_path = v_folder / f'{video_id}.mp4'
                    v_path.rename(new_path)
                    v_path = new_path
                    ext = 'mp4'
                else:
                    raise HTTPException(422, 'Ungültige Videodatei. Bitte eine gültige MP4- oder WebM-Datei hochladen.')

            if poster is not None and (poster.filename or '').strip():
                if save_image is None:
                    raise HTTPException(500, 'Bildverarbeitung ist nicht initialisiert.')
                i_folder.mkdir(parents=True, exist_ok=True)
                poster_name = f'{video_id}-{secrets.token_hex(16)}.jpg'
                poster_path = i_folder / poster_name
                save_image(poster, poster_path)

            auto_upload_job_id = None
            with database() as db:
                from modules.subscriptions import ensure_subscription_tables
                ensure_subscription_tables(db)
                movies_cid = 0
                if channel_id and int(channel_id) > 0:
                    ch_exists = db.execute("SELECT id FROM channels WHERE id=?", (int(channel_id),)).fetchone()
                    if ch_exists:
                        movies_cid = int(ch_exists['id'])
                if not movies_cid:
                    movies_cid = _ensure_sal_movies_channel(db, int(actor['id']))
                db.execute(
                    "INSERT INTO videos(id,channel_id,filename,title,description,visibility,published_at,is_short,thumbnail,is_movie,movie_genre,movie_year) "
                    "VALUES (?,?,?,?,?,?,CASE WHEN ?='public' THEN CURRENT_TIMESTAMP ELSE NULL END,0,?,1,?,?)",
                    (
                        video_id,
                        movies_cid,
                        v_path.name,
                        clean_title,
                        description,
                        visibility,
                        visibility,
                        poster_name,
                        movie_genre.strip()[:60],
                        movie_year.strip()[:10],
                    ),
                )
                try:
                    from modules.storage_compression import enqueue_compression, get_compression_policy_settings
                    pol = get_compression_policy_settings(db)
                    up_preset = pol.get('upload_auto_compress_preset') or ''
                    if up_preset:
                        auto_upload_job_id = enqueue_compression(db, video_id, up_preset, False, database, get_data_dir, start_worker=False)
                except Exception:
                    logger.warning('Auto-Komprimierung nach Movie-Upload für %s konnte nicht eingereiht werden', video_id)
            if auto_upload_job_id:
                from modules.storage_compression import dispatch_compression_jobs
                dispatch_compression_jobs([auto_upload_job_id], database, get_data_dir)
            from modules.cache_layer import invalidate_feed_cache, invalidate_media_meta
            invalidate_media_meta(video_id=video_id)
            invalidate_feed_cache()
        except OSError as exc:
            logger.exception('Admin movie upload failed')
            _cleanup()
            if exc.errno in {errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)}:
                raise HTTPException(507, 'Nicht genügend Speicherplatz auf dem Server.') from exc
            raise HTTPException(500, 'Die Filmdatei konnte nicht gespeichert werden.') from exc
        except sqlite3.Error as exc:
            logger.exception('Admin movie DB insert failed')
            _cleanup()
            raise HTTPException(500, 'Der Film konnte nicht in der Datenbank gespeichert werden.') from exc
        except BaseException:
            _cleanup()
            raise

        warning = ''
        if not poster_name and generate_thumbnails is not None:
            try:
                await asyncio.to_thread(generate_thumbnails, video_id, v_path)
            except Exception:
                logger.exception('Thumbnail generation failed for movie %s', video_id)
                warning = 'Vorschaubild konnte nicht automatisch erzeugt werden – du kannst jederzeit ein Poster hochladen.'
        return JSONResponse({'ok': True, 'id': video_id, 'warning': warning}, headers={'Cache-Control': 'no-store'})

    @app.post('/admin/movies/{video_id}')
    def admin_edit_movie(
        video_id: str,
        request: Request,
        title: str = Form(...),
        description: str = Form(''),
        movie_genre: str = Form(''),
        movie_year: str = Form(''),
        visibility: str = Form(...),
        channel_id: int = Form(0),
        views: int = Form(0),
        likes: int = Form(0),
        poster: Optional[UploadFile] = File(None),
    ):
        require_admin(request)
        if not re.fullmatch(r'[a-f0-9]{32}', video_id) or not 1 <= len(title.strip()) <= 100 or len(description) > 5000 or visibility not in {'public', 'private'}:
            raise HTTPException(422, 'Ungültige Eingaben.')
        new_poster_name = None
        if poster is not None and (poster.filename or '').strip():
            if save_image is None:
                raise HTTPException(500, 'Bildverarbeitung ist nicht initialisiert.')
            i_folder = get_data_dir() / 'images'
            i_folder.mkdir(parents=True, exist_ok=True)
            new_poster_name = f'{video_id}-{secrets.token_hex(16)}.jpg'
            save_image(poster, i_folder / new_poster_name)
        with database() as db:
            from modules.channel_club import check_publication
            check_publication(db, [video_id], visibility)
            set_video_boost(db, video_id, views, likes)
            new_cid = None
            if channel_id and int(channel_id) > 0:
                if db.execute('SELECT 1 FROM channels WHERE id=?', (int(channel_id),)).fetchone():
                    new_cid = int(channel_id)
            if new_poster_name:
                db.execute(
                    "UPDATE videos SET title=?,description=?,published_at=CASE WHEN ?='public' AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END,visibility=?,is_movie=1,movie_genre=?,movie_year=?,thumbnail=?,channel_id=COALESCE(?,channel_id) WHERE id=?",
                    (title.strip(), description, visibility, visibility, movie_genre.strip()[:60], movie_year.strip()[:10], new_poster_name, new_cid, video_id),
                )
            else:
                db.execute(
                    "UPDATE videos SET title=?,description=?,published_at=CASE WHEN ?='public' AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END,visibility=?,is_movie=1,movie_genre=?,movie_year=?,channel_id=COALESCE(?,channel_id) WHERE id=?",
                    (title.strip(), description, visibility, visibility, movie_genre.strip()[:60], movie_year.strip()[:10], new_cid, video_id),
                )
        from modules.cache_layer import invalidate_feed_cache, invalidate_media_meta
        invalidate_media_meta(video_id=video_id)
        invalidate_feed_cache()
        return result('movies')

    @app.post('/admin/movies/{video_id}/delete')
    def admin_delete_movie(video_id: str, request: Request):
        require_admin(request)
        if not re.fullmatch(r'[a-f0-9]{32}', video_id):
            raise HTTPException(404)
        with database() as db:
            row = db.execute('SELECT id,filename FROM videos WHERE id=? AND is_movie=1', (video_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'Film nicht gefunden.')
            db.execute('DELETE FROM playlist_videos WHERE video_id=?', (video_id,))
            db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id=?)', (video_id,))
            db.execute('DELETE FROM video_comments WHERE video_id=?', (video_id,))
            db.execute('DELETE FROM video_reactions WHERE video_id=?', (video_id,))
            db.execute('DELETE FROM video_views WHERE video_id=?', (video_id,))
            db.execute('DELETE FROM content_reports WHERE video_id=?', (video_id,))
            db.execute('DELETE FROM podcast_episodes WHERE video_id=?', (video_id,))
            db.execute('DELETE FROM videos WHERE id=?', (video_id,))
        data_dir = get_data_dir()
        if re.fullmatch(r'[a-f0-9]{32}\.(mp4|webm)', row['filename'] or ''):
            (data_dir / 'videos' / row['filename']).unlink(missing_ok=True)
        i_folder = data_dir / 'images'
        if i_folder.exists():
            for image in i_folder.glob(video_id + '-*.*'):
                if re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', image.name):
                    image.unlink(missing_ok=True)
        from modules.cache_layer import invalidate_feed_cache, invalidate_media_meta
        invalidate_media_meta(video_id=video_id)
        invalidate_feed_cache()
        return result('movies')

    @app.post('/admin/videos/{video_id}')
    def admin_edit_video(video_id: str, request: Request, title: str = Form(...), description: str = Form(''), visibility: str = Form(...), views: int = Form(...), likes: int = Form(...), is_movie: str = Form(''), movie_genre: str = Form(''), movie_year: str = Form(''), channel_id: int = Form(0)):
        require_admin(request)
        if not re.fullmatch(r'[a-f0-9]{32}', video_id) or not 1 <= len(title.strip()) <= 100 or len(description) > 5000 or visibility not in {'public','private'}:
            raise HTTPException(422)
        movie_flag = 1 if is_movie in {'1', 'true', 'on', 'yes'} else 0
        with database() as db:
            from modules.channel_club import check_publication
            check_publication(db, [video_id], visibility)
            set_video_boost(db, video_id, views, likes)
            new_cid = None
            if channel_id and int(channel_id) > 0:
                if db.execute('SELECT 1 FROM channels WHERE id=?', (int(channel_id),)).fetchone():
                    new_cid = int(channel_id)
            db.execute(
                "UPDATE videos SET title=?,description=?,published_at=CASE WHEN ?='public' AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END,visibility=?,is_movie=?,movie_genre=?,movie_year=?,channel_id=COALESCE(?,channel_id) WHERE id=?",
                (title.strip(), description, visibility, visibility, movie_flag, movie_genre.strip()[:60], movie_year.strip()[:10], new_cid, video_id),
            )
        from modules.cache_layer import invalidate_feed_cache, invalidate_media_meta
        invalidate_media_meta(video_id=video_id)
        invalidate_feed_cache()
        return result('videos')

    @app.post('/admin/channels/{channel_id}/memberships-toggle')
    def admin_toggle_channel_memberships(channel_id: int, request: Request, enable: str = Form(...)):
        require_admin(request)
        flag = 1 if enable in {'1', 'true', 'on', 'yes'} else 0
        with database() as db:
            from modules.subscriptions import ensure_subscription_tables
            ensure_subscription_tables(db)
            if not db.execute('UPDATE channels SET memberships_enabled=? WHERE id=?', (flag, channel_id)).rowcount:
                raise HTTPException(404, 'Kanal nicht gefunden.')
        from fastapi.responses import JSONResponse
        return JSONResponse({'ok': True, 'memberships_enabled': bool(flag)})

    @app.post('/admin/youtube')
    def save_youtube_config(request: Request, client_id: str = Form(...), client_secret: str = Form(''), redirect_uri: str = Form('')):
        require_admin(request)
        client_id = client_id.strip()
        client_secret = client_secret.strip()
        redirect_uri = redirect_uri.strip()
        if not client_id or len(client_id) > 500 or len(client_secret) > 1000 or len(redirect_uri) > 500:
            raise HTTPException(422)
        if redirect_uri:
            parts = urlsplit(redirect_uri)
            if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise HTTPException(422, 'Bitte eine gültige HTTPS-Weiterleitungs-URI (ohne Query/Fragment) angeben.')
        with database() as db:
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('youtube_client_id',client_id))
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('youtube_redirect_uri', redirect_uri))
            if client_secret:
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('youtube_client_secret', Fernet(base64.urlsafe_b64encode(hashlib.sha256(('sal-video-youtube:' + os.environ['SAL_VIDEO_SESSION_SECRET']).encode()).digest())).encrypt(client_secret.encode()).decode()))
        return result('youtube')

    @app.post('/admin/statistics/channels/{channel_id}')
    def update_channel_statistics(channel_id: int, request: Request, subscribers: int = Form(...)):
        require_admin(request)
        with database() as db:
            set_channel_boost(db, channel_id, subscribers)
        return result('statistics')

    @app.post('/admin/channels/{channel_id}/subscribers')
    def update_channel_list_subscribers(channel_id: int, request: Request, subscribers: int = Form(...)):
        require_admin(request)
        with database() as db:
            set_channel_boost(db, channel_id, subscribers)
        return result('channel_list')

    @app.post('/admin/channels/{channel_id}/views')
    def update_channel_list_views(channel_id: int, request: Request, views: int = Form(...)):
        require_admin(request)
        if not 0 <= views <= 1_000_000_000:
            raise HTTPException(422, 'Zusätzliche Kanalaufrufe müssen zwischen 0 und 1000000000 liegen.')
        with database() as db:
            if not db.execute('UPDATE channels SET view_boost=? WHERE id=?', (views, channel_id)).rowcount:
                raise HTTPException(404, 'Kanal nicht gefunden.')
        return result('channel_list')

    @app.post('/admin/channels/{channel_id}/statistics')
    def update_channel_list_statistics(channel_id: int, request: Request, subscribers: int = Form(...), views: int = Form(...)):
        require_admin(request)
        if not 0 <= subscribers <= 1_000_000_000 or not 0 <= views <= 1_000_000_000:
            raise HTTPException(422, 'Zusatzwerte müssen zwischen 0 und 1000000000 liegen.')
        with database() as db:
            if not db.execute('UPDATE channels SET subscriber_boost=?, view_boost=? WHERE id=?', (subscribers, views, channel_id)).rowcount:
                raise HTTPException(404, 'Kanal nicht gefunden.')
        return result('channel_list')

    @app.post('/admin/statistics/videos/{video_id}')
    def update_video_statistics(video_id: str, request: Request, views: int = Form(...), likes: int = Form(...)):
        require_admin(request)
        with database() as db:
            set_video_boost(db, video_id, views, likes)
        return result('statistics')

    @app.post('/admin/music-connection')
    def save_music_connection(request: Request, public_url: str = Form(...)):
        require_admin(request)
        origin = request.headers.get('origin')
        if origin and urlsplit(origin).netloc != request.headers.get('host'):
            raise HTTPException(403, 'Ungültiger Ursprung.')
        value = public_url.strip().rstrip('/')
        u = urlsplit(value)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment or any(c in value for c in '<>"\\'):
            raise HTTPException(422, 'Bitte eine HTTPS-Hauptdomain ohne Pfad eingeben.')
        with database() as db:
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('music_public_url', value))
        return RedirectResponse(prefix + '/admin?section=general&tab=music', status_code=303)

    @app.post('/admin/social-connection')
    def save_social_connection(request: Request, public_url: str = Form(...)):
        require_admin(request)
        origin = request.headers.get('origin')
        if not origin or urlsplit(origin).netloc != request.headers.get('host'):
            raise HTTPException(403, 'Ungültiger Ursprung.')
        value = public_url.strip().rstrip('/')
        u = urlsplit(value)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment or len(value)>500 or any(c.isspace() or c in '<>"\\' for c in value):
            raise HTTPException(422, 'Bitte HTTPS-Hauptdomain ohne Pfad eingeben.')
        with database() as db:
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('social_public_url', value))
        return RedirectResponse(prefix + '/admin?section=general&tab=social', status_code=303)

    @app.get('/admin/music-connection/check')
    def check_music_connection(request: Request):
        require_admin(request)
        try:
            data = music_api('GET', '/api/agency/v1/public-artists')
            return JSONResponse({'api': 'OK' if isinstance(data, list) else 'Unerwartete Antwort', 'artists': len(data) if isinstance(data, list) else None, 'sso': 'Separater Browser-Test erforderlich'})
        except Exception:
            return JSONResponse({'api': 'Fehler: API-Adresse, Schlüssel und Docker-Netz prüfen'}, status_code=502)

    @app.post('/admin/settings')
    def settings(
        request: Request,
        site_title: str = Form(''),
        site_description: str = Form(''),
        seo_title: str = Form(''),
        seo_description: str = Form(''),
        social_title: str = Form(''),
        social_description: str = Form(''),
        github_url: str = Form(''),
        donation_url: str = Form(''),
        date_format: str = Form('de_dot'),
        registration_enabled: str = Form('0'),
        email_verification_required: str = Form('0'),
    ):
        require_admin(request)
        values = locals().copy()
        for value in (github_url, donation_url):
            parts = urlsplit(value.strip())
            if value.strip() and (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password):
                raise HTTPException(422, 'Bitte gültige HTTP- oder HTTPS-Links eingeben.')
        from modules.site_formatting import normalize_date_format
        clean_date_fmt = normalize_date_format(date_format)
        reg_val = '1' if registration_enabled.strip().lower() in ('1', 'true', 'yes', 'on') else '0'
        ver_val = '1' if email_verification_required.strip().lower() in ('1', 'true', 'yes', 'on') else '0'
        with database() as db:
            for key in ('site_title','site_description','seo_title','seo_description','social_title','social_description','github_url','donation_url'):
                value = values[key].strip()
                if len(value) > 500:
                    raise HTTPException(422)
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('date_format', clean_date_fmt))
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('registration_enabled', reg_val))
            db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('email_verification_required', ver_val))
        try:
            from modules.cache_layer import invalidate_settings_cache
            invalidate_settings_cache()
        except Exception:
            pass
        return result('general')

    @app.post('/admin/legal')
    def save_legal_pages(
        request: Request,
        legal_imprint: str = Form(''),
        legal_privacy: str = Form(''),
        legal_terms: str = Form(''),
    ):
        require_admin(request)
        if len(legal_imprint) > 40000 or len(legal_privacy) > 60000 or len(legal_terms) > 60000:
            raise HTTPException(422, 'Text überschreitet die maximale Länge.')
        with database() as db:
            for key, val in (
                ('legal_imprint', legal_imprint.strip()),
                ('legal_privacy', legal_privacy.strip()),
                ('legal_terms', legal_terms.strip()),
            ):
                db.execute(
                    'INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                    (key, val),
                )
        try:
            from modules.cache_layer import invalidate_settings_cache
            invalidate_settings_cache()
        except Exception:
            pass
        return {'ok': True, 'message': 'Impressum, Datenschutzerklärung und AGB wurden gespeichert.'}

    @app.post('/admin/changelog')
    def save_changelog(request: Request, changelog: str = Form('')):
        require_admin(request)
        if len(changelog) > 30000:
            raise HTTPException(422)
        directory = Path('/data/info')
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'CHANGELOG.md').write_text(changelog.strip() + '\n', encoding='utf-8')
        return {'ok': True}

    @app.post('/admin/logo')
    def save_logo(request: Request, image: UploadFile = File(...)):
        require_admin(request)
        from PIL import Image, UnidentifiedImageError
        from io import BytesIO
        data = image.file.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise HTTPException(413)
        try:
            with Image.open(BytesIO(data), formats=['PNG', 'JPEG', 'WEBP']) as picture:
                if picture.width * picture.height > 16_000_000:
                    raise HTTPException(413)
                picture.thumbnail((1280, 1280))
                picture.convert('RGBA').save(Path('/data') / 'site-logo.png', 'PNG')
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            raise HTTPException(422, 'Bitte ein gültiges Bild auswählen.')
        return result('general')

    @app.post('/admin/logo/delete')
    def delete_logo(request: Request):
        require_admin(request)
        (Path('/data') / 'site-logo.png').unlink(missing_ok=True)
        return result('general')

    @app.post('/admin/channels/{channel_id}/owner')
    def set_channel_owner(channel_id: int, request: Request, user_id: int = Form(...)):
        require_admin(request)
        with database() as db:
            if not db.execute('SELECT id FROM users WHERE id=? AND status=?', (user_id, 'active')).fetchone():
                raise HTTPException(422, 'Aktives Benutzerkonto nicht gefunden.')
            if not db.execute('UPDATE channels SET user_id=? WHERE id=?', (user_id, channel_id)).rowcount:
                raise HTTPException(404, 'Channel nicht gefunden.')
            db.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?', (channel_id, user_id))
        return result('channels')

    @app.post('/admin/channels/{channel_id}/music-artist')
    def set_music_artist(channel_id: int, request: Request, artist_id: int = Form(0)):
        require_admin(request)
        with database() as db:
            if not db.execute('SELECT 1 FROM channels WHERE id=?', (channel_id,)).fetchone():
                raise HTTPException(404, 'Channel nicht gefunden.')
            current = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (channel_id,)).fetchone()
            if artist_id < 0:
                raise HTTPException(422, 'Ungültige Artist-Auswahl.')
            if artist_id and current and current['artist_id'] != artist_id:
                raise HTTPException(409, 'Bitte zuerst die bestehende Music-Verknüpfung entfernen.')
            if artist_id:
                occupied = db.execute('SELECT channel_id FROM music_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
                if occupied and occupied['channel_id'] != channel_id:
                    raise HTTPException(409, 'Dieses SAL-Music-Artist-Profil ist bereits mit einem anderen Video-Channel verknüpft.')
            if not artist_id and not current:
                return result('channels')
        try:
            # SAL Music performs the same uniqueness check and stores the
            # public reference used by both platforms.
            music_api('PUT', f'/api/platform/video/admin/artists/{artist_id}/channel' if artist_id else
                      f'/api/platform/video/admin/artists/{current["artist_id"]}/channel',
                      {'channel_id': channel_id if artist_id else 0})
        except (RuntimeError, httpx.HTTPError) as exc:
            raise HTTPException(502, 'SAL-Music-Verknüpfung fehlgeschlagen: ' + str(exc))
        with database() as db:
            if artist_id:
                db.execute('INSERT INTO music_artist_channels(artist_id,channel_id) VALUES (?,?) ON CONFLICT(artist_id) DO UPDATE SET channel_id=excluded.channel_id', (artist_id, channel_id))
            else:
                db.execute('DELETE FROM music_artist_channels WHERE channel_id=?', (channel_id,))
        return result('channels')

    @app.post('/admin/channels/{channel_id}/music-label')
    def set_music_label(channel_id: int, request: Request, label_id: int = Form(0)):
        require_admin(request)
        with database() as db:
            if not db.execute('SELECT 1 FROM channels WHERE id=?', (channel_id,)).fetchone():
                raise HTTPException(404, 'Channel nicht gefunden.')
        if label_id < 0:
            raise HTTPException(422, 'Ungültige Label-Auswahl.')
        try:
            labels = music_api('GET', '/api/platform/video/admin/labels').get('labels', [])
            current = next((label for label in labels if label.get('video_channel_id') == channel_id), None)
            if current and label_id and current['id'] != label_id:
                raise HTTPException(409, 'Bitte zuerst die bestehende Label-Verknüpfung entfernen.')
            if label_id or current:
                music_api('PUT', f'/api/platform/video/admin/labels/{label_id or current["id"]}/channel', {'channel_id': channel_id if label_id else 0})
        except (RuntimeError, httpx.HTTPError) as exc:
            raise HTTPException(502, 'SAL-Music-Labelverknüpfung fehlgeschlagen: ' + str(exc))
        return result('channels')

    @app.post('/admin/channels/{channel_id}/impersonate')
    def impersonate_channel(channel_id: int, request: Request):
        actor = require_admin(request)
        with database() as db:
            target = db.execute(
                'SELECT channels.user_id, channels.title, channels.name FROM channels JOIN users ON users.id=channels.user_id WHERE channels.id=? AND users.status=?',
                (channel_id, 'active'),
            ).fetchone()
        if not target:
            raise HTTPException(404, 'Channel oder aktiver Inhaber nicht gefunden.')
        now_ts = int(time.time())
        admin_until = int(request.session.get('admin_until') or 0)
        expiry = min(admin_until, now_ts + 7200) if admin_until > now_ts else now_ts + 7200
        logger.info('Admin %s started impersonating user %s via channel %s', actor['id'], target['user_id'], channel_id)
        request.session.clear()
        request.session.update({
            'uid': int(target['user_id']),
            'channel_id': int(channel_id),
            'impersonator_id': int(actor['id']),
            'impersonation_until': expiry,
            'impersonation_return': 'channels',
            'impersonated_label': f"{target['title']} (@{target['name']})",
        })
        return RedirectResponse(prefix + '/studio?tab=channel', status_code=303, headers={'Cache-Control': 'no-store'})

    @app.post('/admin/users/{user_id}/impersonate')
    def impersonate_user(user_id: int, request: Request):
        actor = require_admin(request)
        if int(actor['id']) == int(user_id):
            raise HTTPException(422, 'Das eigene Konto kann nicht nachgeahmt werden.')
        with database() as db:
            target = db.execute('SELECT id, username FROM users WHERE id=? AND status=?', (user_id, 'active')).fetchone()
            channel = db.execute('SELECT id FROM channels WHERE user_id=? ORDER BY id LIMIT 1', (user_id,)).fetchone()
        if not target:
            raise HTTPException(404, 'Aktives Benutzerkonto nicht gefunden.')
        now_ts = int(time.time())
        admin_until = int(request.session.get('admin_until') or 0)
        expiry = min(admin_until, now_ts + 7200) if admin_until > now_ts else now_ts + 7200
        logger.info('Admin %s started impersonating user %s', actor['id'], user_id)
        request.session.clear()
        request.session.update({
            'uid': int(user_id),
            'impersonator_id': int(actor['id']),
            'impersonation_until': expiry,
            'impersonation_return': 'users',
            'impersonated_label': str(target['username'] or f'User #{user_id}'),
        })
        if channel:
            request.session['channel_id'] = int(channel['id'])
        return RedirectResponse(prefix + ('/studio?tab=videos' if channel else '/account'),
                                status_code=303, headers={'Cache-Control': 'no-store'})

    @app.post('/admin/impersonation/stop')
    def stop_impersonation(request: Request):
        actor_id = request.session.get('impersonator_id')
        expiry = int(request.session.get('impersonation_until') or 0)
        return_section = request.session.get('impersonation_return')
        target_id = request.session.get('uid')
        now_ts = int(time.time())
        with database() as db:
            actor = db.execute('SELECT id FROM users WHERE id=? AND status=?', (actor_id, 'active')).fetchone() if actor_id and expiry > now_ts else None
        request.session.clear()
        if not actor:
            return RedirectResponse(prefix + '/login', status_code=303)
        logger.info('Admin %s stopped impersonating user %s', actor_id, target_id)
        request.session.update({'uid': int(actor['id']), 'admin_until': max(expiry, now_ts + 3600)})
        return RedirectResponse(prefix + '/admin?section=' + ('users' if return_section == 'users' else 'channels'), status_code=303, headers={'Cache-Control': 'no-store'})

    @app.post('/admin/users')
    def create_user(request: Request, username: str = Form(...), password: str = Form(...), email: str = Form('')):
        require_admin(request)
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,40}', username) or not 12 <= len(password) <= 200 or len(email) > 254:
            raise HTTPException(422)
        try:
            with database() as db:
                uid = db.execute('INSERT INTO users(username,password_hash,email) VALUES (?,?,?)', (username, passwords.hash(password), email.strip())).lastrowid
                db.execute('INSERT INTO channels(user_id,name,title) VALUES (?,?,?)', (uid, username, username))
                from modules.user_mail import assign_user_mail_address
                assign_user_mail_address(db, int(uid), username)
        except sqlite3.IntegrityError:
            raise HTTPException(409, 'Benutzername oder Kanalname bereits vergeben.')
        return result('users')

    @app.post('/admin/bank')
    def save_bank_settings(request: Request, recipient: str = Form(...), iban: str = Form(...), bic: str = Form(...), name: str = Form(...)):
        require_admin(request)
        values = [('recipient', recipient), ('iban', iban), ('bic', bic), ('name', name)]
        if any(not value.strip() or len(value) > 255 for _, value in values):
            raise HTTPException(422)
        with database() as db:
            for key, value in values:
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('bank_' + key, value.strip()))
        return result('paypal')

    @app.post('/admin/channel-memberships/{membership_id}/status')
    def admin_update_channel_membership_status(membership_id: int, request: Request, status: str = Form(...)):
        require_admin(request)
        clean_status = status.strip().lower()
        if clean_status not in ('active', 'cancelled'):
            raise HTTPException(422, 'Ungültiger Status.')
        with database() as db:
            from modules.subscriptions import activate_order_entitlement, cancel_user_paypal_subscriptions, ensure_subscription_tables
            ensure_subscription_tables(db)
            cm = db.execute('SELECT * FROM channel_memberships WHERE id=?', (membership_id,)).fetchone()
            if not cm:
                raise HTTPException(404, 'Kanal-Mitgliedschaft nicht gefunden.')
            if clean_status == 'active':
                activate_order_entitlement(db, 'channel_tier', int(cm['user_id']), str(membership_id))
                msg = 'Kanal-Mitgliedschaft freigeschaltet.'
            else:
                pp_cnt, _ = cancel_user_paypal_subscriptions(
                    db,
                    int(cm['user_id']),
                    ('channel_tier',),
                    reference_id=str(membership_id),
                    reason='Kanal-Mitgliedschaft vom Administrator beendet',
                )
                db.execute("UPDATE channel_memberships SET status='cancelled' WHERE id=?", (membership_id,))
                msg = 'Kanal-Mitgliedschaft beendet' + (' (PayPal-Abo gestoppt).' if pp_cnt else '.')
        if request.headers.get('x-requested-with') == 'fetch':
            return JSONResponse({'ok': True, 'message': msg, 'reload': True})
        return RedirectResponse(prefix + '/admin?section=users&tab=orders', status_code=303)

    @app.post('/admin/bank-orders/{order_id}/approve')
    def approve_bank_order(order_id: str, request: Request):
        actor = require_admin(request)
        with database() as db:
            from modules.subscriptions import activate_order_entitlement, ensure_subscription_tables
            ensure_subscription_tables(db)
            order = db.execute("SELECT o.*,a.agency_user_id,u.is_premium,u.is_vip FROM bank_orders o JOIN users u ON u.id=o.user_id LEFT JOIN agency_accounts a ON a.video_user_id=u.id WHERE o.id=? AND o.status='pending'", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404)
        order_kind = (order['order_kind'] or 'plan').strip()
        if order_kind == 'plan':
            premium = bool(order['is_premium'] or order['plan'] in ('premium', 'vip'))
            vip = bool(order['is_vip'] or order['plan'] == 'vip')
            if order['agency_user_id']:
                try:
                    music_api('PUT', '/api/platform/video/memberships/' + str(order['agency_user_id']), {'is_premium': premium, 'is_vip': vip})
                except (RuntimeError, httpx.HTTPError, ValueError) as exc:
                    raise HTTPException(503, 'Synchronisierung fehlgeschlagen. Bitte erneut versuchen.') from exc
            with database() as db:
                updated = db.execute("UPDATE bank_orders SET status='approved',approved_at=CURRENT_TIMESTAMP,approved_by=? WHERE id=? AND status='pending'", (actor['id'], order_id))
                if not updated.rowcount:
                    raise HTTPException(409, 'Bestellung wurde bereits bearbeitet.')
                db.execute('UPDATE users SET is_premium=?,is_vip=? WHERE id=?', (int(premium), int(vip), order['user_id']))
        else:
            cm_mail_info = None
            with database() as db:
                updated = db.execute("UPDATE bank_orders SET status='approved',approved_at=CURRENT_TIMESTAMP,approved_by=? WHERE id=? AND status='pending'", (actor['id'], order_id))
                if not updated.rowcount:
                    raise HTTPException(409, 'Bestellung wurde bereits bearbeitet.')
                activate_order_entitlement(db, order_kind, order['user_id'], order['reference_id'])
                if order_kind == 'channel_tier' and str(order['reference_id'] or '').isdigit():
                    row_cm = db.execute(
                        '''SELECT m.channel_id, m.user_id, c.title AS channel_title, t.title AS tier_name, u.username AS actor
                           FROM channel_memberships m
                           JOIN channels c ON c.id = m.channel_id
                           JOIN channel_membership_tiers t ON t.id = m.tier_id
                           JOIN users u ON u.id = m.user_id
                           WHERE m.id=?''',
                        (int(order['reference_id']),),
                    ).fetchone()
                    if row_cm:
                        from modules.mail_service import resolve_public_base_url
                        cm_mail_info = (dict(row_cm), resolve_public_base_url(request, db, prefix))
            if cm_mail_info:
                info, b_url = cm_mail_info
                from modules.mail_service import dispatch_mail_event_async
                dispatch_mail_event_async(
                    database,
                    'new_channel_member',
                    channel_id=int(info['channel_id']),
                    exclude_user_id=int(info['user_id']),
                    context={
                        'channel_title': info['channel_title'],
                        'actor': info['actor'],
                        'tier_name': info['tier_name'],
                        'rel_url': '/studio/memberships',
                    },
                    base_url=b_url,
                )
        return result('paypal')

    @app.post('/admin/paypal/create-plans')
    def create_paypal_plans(request: Request, force: str = Form('0')):
        require_admin(request)
        force_recreate = str(force or '').strip().lower() in ('1', 'true', 'yes', 'on')
        from modules.packages import build_paypal_billing_cycles, ensure_package_tables, list_creator_addons, list_membership_plans
        with database() as db:
            ensure_package_tables(db)
            settings = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'paypal_%' OR key LIKE 'price_%'")}
            m_plans = [p for p in list_membership_plans(db, active_only=True) if not p['invite_only'] and int(p['price_cents']) > 0]
            a_plans = [a for a in list_creator_addons(db, active_only=True) if int(a['price_cents']) > 0]
        if not settings.get('paypal_client_id') or not settings.get('paypal_client_secret'):
            raise HTTPException(422, 'Bitte zuerst Client-ID und Client-Secret speichern.')
        environment = settings.get('paypal_environment', 'sandbox')
        if environment not in ('sandbox', 'live'):
            raise HTTPException(422, 'Ungültige PayPal-Umgebung.')
        base = 'https://api-m.paypal.com' if environment == 'live' else 'https://api-m.sandbox.paypal.com'
        fingerprint = hashlib.sha256((environment + ':' + settings['paypal_client_id']).encode()).hexdigest()[:16]
        def persist(key, value):
            with database() as db:
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))
        def request_id(kind):
            if force_recreate:
                return str(uuid.uuid4())
            key = 'paypal_create_request_' + fingerprint + '_' + kind
            with database() as db:
                db.execute('INSERT OR IGNORE INTO video_settings(key,value) VALUES (?,?)', (key, str(uuid.uuid4())))
                return db.execute('SELECT value FROM video_settings WHERE key=?', (key,)).fetchone()['value']
        stage = 'Secret entschlüsseln'
        created_memberships = 0
        created_addons = 0
        try:
            cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(('sal-video-paypal:' + os.environ['SAL_VIDEO_SESSION_SECRET']).encode()).digest()))
            secret = cipher.decrypt(settings['paypal_client_secret'].encode()).decode()
            with httpx.Client(timeout=15.0) as client:
                stage = 'PayPal-Anmeldung'
                token_response = client.post(base + '/v1/oauth2/token', data={'grant_type':'client_credentials'}, auth=(settings['paypal_client_id'], secret))
                token_response.raise_for_status()
                auth = {'Authorization': 'Bearer ' + token_response.json()['access_token'], 'Prefer': 'return=representation'}
                product_key = 'paypal_product_' + fingerprint
                product = settings.get(product_key)
                if not product:
                    stage = 'PayPal-Produkt erstellen'
                    response = client.post(base + '/v1/catalogs/products', headers={**auth, 'PayPal-Request-Id': request_id('product')}, json={'name':'SAL Mitgliedschaften & Creator-Pakete', 'description':'SAL Videos & SAL Music Abos und Creator-Erweiterungen', 'type':'SERVICE'})
                    response.raise_for_status()
                    product = response.json()['id']
                    if not re.fullmatch(r'[A-Za-z0-9_-]{6,50}', product):
                        raise ValueError('Ungültige Produktantwort.')
                    persist(product_key, product)
                # 1. Alle kostenpflichtigen Mitgliedschaften (Premium, VIP, ...)
                for p in m_plans:
                    slug = str(p['slug'])
                    existing_pid = str(p.get('paypal_plan_id') or settings.get('paypal_' + slug + '_plan', '')).strip()
                    if existing_pid and not force_recreate:
                        if not p.get('paypal_plan_id'):
                            with database() as db:
                                db.execute('UPDATE membership_plans SET paypal_plan_id=? WHERE slug=?', (existing_pid, slug))
                        continue
                    stage = f'Mitgliedschafts-Plan {p["name"]} erstellen'
                    cents = int(p['price_cents'])
                    if not 1 <= cents <= 1000000:
                        raise ValueError('Ungültiger Paketpreis.')
                    cycles = build_paypal_billing_cycles(
                        cents,
                        int(p.get('trial_days') or 0),
                        int(p.get('promo_price_cents') or 0),
                        int(p.get('promo_months') or 0),
                    )
                    payload = {
                        'product_id': product,
                        'name': f'SAL {p["name"]}'[:127],
                        'description': str(p.get('subtitle') or f'SAL Videos & SAL Music {p["name"]}')[:127],
                        'status': 'ACTIVE',
                        'billing_cycles': cycles,
                        'payment_preferences': {'auto_bill_outstanding': True, 'payment_failure_threshold': 3},
                    }
                    response = client.post(base + '/v1/billing/plans', headers={**auth, 'PayPal-Request-Id': request_id('m_' + slug)}, json=payload)
                    response.raise_for_status()
                    plan_id = response.json()['id']
                    if not re.fullmatch(r'P-[A-Z0-9]{24}', plan_id):
                        raise ValueError('Ungültige Planantwort.')
                    with database() as db:
                        db.execute('UPDATE membership_plans SET paypal_plan_id=? WHERE slug=?', (plan_id, slug))
                    if slug in ('premium', 'vip'):
                        persist('paypal_' + slug + '_plan', plan_id)
                    created_memberships += 1

                # 2. Alle kostenpflichtigen Creator-Zusatzpakete (Creator, Creator Plus, Creator Pro, ...)
                for a in a_plans:
                    slug = str(a['slug'])
                    existing_pid = str(a.get('paypal_plan_id') or '').strip()
                    if existing_pid and not force_recreate:
                        continue
                    stage = f'Creator-Plan {a["name"]} erstellen'
                    cents = int(a['price_cents'])
                    if not 1 <= cents <= 1000000:
                        raise ValueError('Ungültiger Creator-Paketpreis.')
                    cycles = build_paypal_billing_cycles(
                        cents,
                        int(a.get('trial_days') or 0),
                        int(a.get('promo_price_cents') or 0),
                        int(a.get('promo_months') or 0),
                    )
                    payload = {
                        'product_id': product,
                        'name': f'SAL Creator · {a["name"]}'[:127],
                        'description': str(a.get('description') or f'SAL Creator-Zusatzpaket {a["name"]}')[:127],
                        'status': 'ACTIVE',
                        'billing_cycles': cycles,
                        'payment_preferences': {'auto_bill_outstanding': True, 'payment_failure_threshold': 3},
                    }
                    response = client.post(base + '/v1/billing/plans', headers={**auth, 'PayPal-Request-Id': request_id('a_' + slug)}, json=payload)
                    response.raise_for_status()
                    plan_id = response.json()['id']
                    if not re.fullmatch(r'P-[A-Z0-9]{24}', plan_id):
                        raise ValueError('Ungültige Planantwort.')
                    with database() as db:
                        db.execute('UPDATE creator_addon_plans SET paypal_plan_id=? WHERE slug=?', (plan_id, slug))
                    created_addons += 1
        except (httpx.HTTPError, InvalidToken, ValueError, KeyError, TypeError) as exc:
            logger.warning('PayPal-Planerstellung fehlgeschlagen bei %s: %s', stage, type(exc).__name__)
            if isinstance(exc, InvalidToken):
                detail = 'Das gespeicherte Secret kann nicht entschlüsselt werden. Bitte erneut eingeben und speichern.'
            elif isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                try:
                    data = exc.response.json()
                    code = str(data.get('name') or data.get('error') or '')
                    issues = [str(x.get('issue', '')) for x in data.get('details', []) if isinstance(x, dict)]
                    codes = [x for x in [code, *issues] if re.fullmatch(r'[A-Za-z0-9_]{1,100}', x)]
                except (ValueError, AttributeError, TypeError):
                    codes = []
                suffix = ' · PayPal-Code: ' + ', '.join(codes[:3]) if codes else ''
                if status == 403 or 'NOT_AUTHORIZED' in codes:
                    detail = (
                        f'{stage} fehlgeschlagen (HTTP 403, {environment}){suffix}. '
                        'In deiner PayPal-App unter developer.paypal.com ist das Feature „Subscriptions“ nicht aktiviert. '
                        'Für den empfohlenen Modus „Direktzahlung wie WooCommerce“ brauchst du KEINE PayPal-Pläne – Zahlungen funktionieren bereits ohne Plan-IDs! '
                        'Falls du dennoch echte PayPal-Abopläne möchtest: developer.paypal.com → Apps & Credentials → Live → App öffnen → unter Features „Subscriptions“ aktivieren.'
                    )
                else:
                    detail = f'{stage} fehlgeschlagen (HTTP {status}, {environment}){suffix}. Bitte Konto, Umgebung und Abo-Berechtigung prüfen.'
            elif isinstance(exc, httpx.HTTPError):
                detail = f'{stage} fehlgeschlagen: PayPal konnte nicht erreicht werden.'
            else:
                detail = f'{stage} fehlgeschlagen: PayPal lieferte ungültige Daten oder der Paketpreis ist ungültig.'
            raise HTTPException(502, detail + ' Bereits gespeicherte Pläne bleiben erhalten.') from exc
        if request.headers.get('x-requested-with') == 'fetch':
            return JSONResponse({
                'ok': True,
                'message': f'✅ PayPal-Pläne synchronisiert: {created_memberships} Mitgliedschafts-Pläne & {created_addons} Creator-Paket-Pläne erstellt.',
                'reload': True,
            })
        return RedirectResponse(prefix + '/admin?section=users&tab=payments', status_code=303)

    @app.post('/admin/paypal/verify')
    def verify_paypal_settings(request: Request):
        require_admin(request)
        with database() as db:
            settings = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'paypal_%'")}
            prices = {row['key']: int(row['value']) for row in db.execute("SELECT key,value FROM video_settings WHERE key IN ('price_premium_cents','price_vip_cents')")}
        if not settings.get('paypal_client_id') or not settings.get('paypal_client_secret'):
            raise HTTPException(422, 'Bitte zuerst PayPal Client-ID und Client-Secret speichern.')
        env = settings.get('paypal_environment', 'sandbox')
        mode = (settings.get('paypal_checkout_mode', 'orders') or 'orders').strip().lower()
        base = 'https://api-m.paypal.com' if env == 'live' else 'https://api-m.sandbox.paypal.com'
        stage = 'secret'
        checked_plans = []
        plan_warnings = []
        app_id = ''
        has_subs_scope = False
        try:
            cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(('sal-video-paypal:' + os.environ['SAL_VIDEO_SESSION_SECRET']).encode()).digest()))
            secret = cipher.decrypt(settings['paypal_client_secret'].encode()).decode()
            with httpx.Client(timeout=10.0) as client:
                stage = 'login'
                token_response = client.post(base + '/v1/oauth2/token', data={'grant_type':'client_credentials'}, auth=(settings['paypal_client_id'], secret))
                token_response.raise_for_status()
                tok_data = token_response.json()
                token = tok_data['access_token']
                app_id = str(tok_data.get('app_id') or '')
                scope_str = str(tok_data.get('scope') or '').lower()
                has_subs_scope = ('subscription' in scope_str) or ('billing' in scope_str)
                for name, default in [('premium', 999), ('vip', 1999)]:
                    plan_id = (settings.get('paypal_' + name + '_plan') or '').strip()
                    if not plan_id:
                        continue
                    stage = name
                    amount = Decimal(prices.get('price_' + name + '_cents', default)) / 100
                    if not re.fullmatch(r'P-[A-Za-z0-9_-]{10,50}', plan_id):
                        raise ValueError('Ungültige Plan-ID für ' + name + ' (muss mit P- beginnen).')
                    response = client.get(base + '/v1/billing/plans/' + plan_id, headers={'Authorization':'Bearer ' + token})
                    if response.status_code == 403 and mode != 'subscriptions':
                        plan_warnings.append(
                            f'{name.upper()}-Plan ({plan_id}): HTTP 403 – in deiner PayPal-App fehlt der Haken bei „Features → Subscriptions“. '
                            'Für den aktuellen Modus „Direktzahlung“ ist das nicht nötig.'
                        )
                        continue
                    response.raise_for_status()
                    plan = response.json()
                    cycles = [cycle for cycle in plan.get('billing_cycles', []) if cycle.get('tenure_type') == 'REGULAR']
                    if plan.get('status') != 'ACTIVE' or len(cycles) != 1:
                        raise ValueError('Der ' + name + '-Plan muss aktiv sein und einen regulären Abrechnungszyklus haben.')
                    cycle = cycles[0]
                    frequency, price = cycle.get('frequency', {}), cycle.get('pricing_scheme', {}).get('fixed_price', {})
                    if frequency.get('interval_unit') != 'MONTH' or frequency.get('interval_count') != 1 or price.get('currency_code') != 'EUR' or Decimal(price.get('value', '0')) != amount or cycle.get('total_cycles') != 0:
                        raise ValueError('Der ' + name + '-Plan muss unbegrenzt monatlich ' + str(amount) + ' EUR kosten.')
                    checked_plans.append(f'{name.upper()} ({amount} EUR/Monat)')
        except (httpx.HTTPError, ValueError, KeyError, TypeError, InvalidToken, InvalidOperation) as exc:
            logger.warning('PayPal-Prüfung fehlgeschlagen bei %s: %s', stage, type(exc).__name__)
            if isinstance(exc, InvalidToken):
                detail = 'Das gespeicherte Secret kann nicht entschlüsselt werden. Bitte das PayPal-Secret erneut speichern.'
            elif isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if stage == 'login':
                    detail = f'PayPal-Anmeldung fehlgeschlagen (HTTP {status}). Client-ID, Secret und Sandbox/Live prüfen.'
                elif status == 403:
                    detail = (
                        f'PayPal-Login erfolgreich, aber {stage.upper()}-Plan wurde von PayPal abgelehnt (HTTP 403 NOT_AUTHORIZED). '
                        'Bitte öffne developer.paypal.com → Apps & Credentials → Live → deine App → unter „Features“ den Haken bei „Subscriptions“ aktivieren und speichern '
                        '(oder im Admin-CP oben den Checkout-Modus auf „Direktzahlung wie WooCommerce“ stellen).'
                    )
                else:
                    detail = f'{stage.upper()}-Plan konnte bei PayPal nicht abgerufen werden (HTTP {status}). Plan-ID, Konto und Sandbox/Live prüfen.'
            elif isinstance(exc, httpx.HTTPError):
                detail = 'PayPal ist nicht erreichbar. Bitte Serververbindung prüfen und erneut versuchen.'
            elif isinstance(exc, ValueError) and not isinstance(exc, InvalidOperation):
                detail = str(exc)
            else:
                detail = f'PayPal hat bei {stage} unerwartete Daten geliefert. Bitte die Konfiguration prüfen.'
            raise HTTPException(400, detail) from exc
        env_lbl = 'Live (Echtbetrieb)' if env == 'live' else 'Sandbox (Testmodus)'
        mode_lbl = 'Direktzahlung (Orders v2 – wie WooCommerce, ohne Plan-IDs)' if mode != 'subscriptions' else 'Wiederkehrende PayPal-Abopläne'
        subs_badge = '✅ Aktiviert' if has_subs_scope else '⚠️ In PayPal-App nicht aktiviert (Features → Subscriptions)'
        plan_note = f'<p>✅ Geprüfte Abo-Pläne: <strong>{escape(", ".join(checked_plans))}</strong></p>' if checked_plans else '<p>ℹ️ Direktzahlung über PayPal Orders v2 aktiv (Artikelname, Beschreibung, Preis &amp; Empfänger werden direkt übergeben).</p>'
        warn_html = ''.join(f'<p style="color:#9a3412;background:#ffedd5;padding:10px 12px;border-radius:10px">⚠️ {escape(w)}</p>' for w in plan_warnings)
        app_note = f'<p>PayPal App-ID: <code>{escape(app_id)}</code><br>Abo-Berechtigung (Subscriptions): <strong>{subs_badge}</strong></p>' if app_id else f'<p>Abo-Berechtigung (Subscriptions): <strong>{subs_badge}</strong></p>'
        return page(
            'PayPal-Verbindung erfolgreich',
            f'<div class="card"><h2>✅ PayPal-Verbindung erfolgreich geprüft</h2>'
            f'<p>Umgebung: <strong>{env_lbl}</strong><br>Checkout-Modus: <strong>{mode_lbl}</strong></p>'
            f'{app_note}{plan_note}{warn_html}'
            f'<p><a class="button" href="{prefix}/admin?section=paypal">← Zurück zu PayPal-Einstellungen</a></p></div>',
            current(request)['username'],
        )

    @app.post('/admin/paypal')
    def save_paypal_settings(request: Request, client_id: str = Form(''), brand_name: str = Form(''), soft_descriptor: str = Form(''), payee_email: str = Form(''), checkout_mode: str = Form('orders'), premium_plan: str = Form(''), vip_plan: str = Form(''), webhook_id: str = Form(''), environment: str = Form('sandbox'), client_secret: str = Form('')):
        require_admin(request)
        clean_mode = 'subscriptions' if checkout_mode == 'subscriptions' else 'orders'
        if environment not in ('sandbox', 'live') or len(client_secret) > 1000 or any(len(value) > 255 for value in (client_id, brand_name, soft_descriptor, payee_email, premium_plan, vip_plan, webhook_id)):
            raise HTTPException(422)
        with database() as db:
            for name, value in [('client_id', client_id), ('brand_name', brand_name[:120]), ('soft_descriptor', soft_descriptor[:22]), ('payee_email', payee_email[:200]), ('checkout_mode', clean_mode), ('premium_plan', premium_plan), ('vip_plan', vip_plan), ('webhook_id', webhook_id), ('environment', environment)]:
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('paypal_' + name, value.strip()))
            if client_secret:
                cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(('sal-video-paypal:' + os.environ['SAL_VIDEO_SESSION_SECRET']).encode()).digest()))
                encrypted = cipher.encrypt(client_secret.encode()).decode()
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('paypal_client_secret', encrypted))
        return result('paypal')

    @app.post('/admin/groups/permissions')
    async def save_planned_permissions(request: Request):
        require_admin(request)
        form = await request.form()
        prices = {}
        for group in ('premium', 'vip'):
            raw = str(form.get('price_' + group, '')).strip()
            if raw:
                try:
                    amount = Decimal(raw.replace(',', '.'))
                    if not amount.is_finite() or amount < Decimal('0.01') or amount > Decimal('10000') or amount * 100 != (amount * 100).to_integral_value():
                        raise ValueError()
                    prices[group] = int(amount * 100)
                except (InvalidOperation, ValueError):
                    raise HTTPException(422, 'Bitte gültige Preise mit höchstens zwei Nachkommastellen eingeben.')
        with database() as db:
            for group, cents in prices.items():
                db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('price_' + group + '_cents', str(cents)))
            for group in ('premium', 'vip'):
                for key, _ in planned_features:
                    db.execute('INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                               ('planned_permission_' + group + '_' + key, '1' if form.get(group + '_' + key) == '1' else '0'))
        return result('groups')

    @app.post('/admin/users/{user_id}')
    def update_user(user_id: int, request: Request, email: str = Form(''), status: str = Form('active'), password: str = Form(''), is_admin: int = Form(0), is_premium: int = Form(0), is_vip: int = Form(0), is_community_partner: int = Form(0), creator_addon_slug: str = Form('')):
        actor = require_admin(request)
        if status not in {'active','inactive','blocked'} or len(email) > 254 or (password and not 12 <= len(password) <= 200):
            raise HTTPException(422)
        if actor['id'] == user_id and status != 'active':
            raise HTTPException(422, 'Das eigene Konto kann nicht deaktiviert werden.')
        if any(value not in (0, 1) for value in (is_admin, is_premium, is_vip, is_community_partner)):
            raise HTTPException(422)
        if actor['id'] == user_id and actor['is_admin'] and not is_admin and request.session.get('admin_until', 0) <= time.time():
            raise HTTPException(422, 'Das eigene Administratorkonto kann nicht herabgestuft werden.')
        clean_addon = creator_addon_slug.strip().lower()
        with database() as db:
            from modules.packages import ensure_package_tables
            ensure_package_tables(db)
            if clean_addon and not db.execute('SELECT 1 FROM creator_addon_plans WHERE slug=?', (clean_addon,)).fetchone():
                raise HTTPException(422, 'Unbekanntes Creator-Zusatzpaket.')
            link = db.execute('SELECT a.agency_user_id,u.is_premium,u.is_vip FROM agency_accounts a JOIN users u ON u.id=a.video_user_id WHERE a.video_user_id=?', (user_id,)).fetchone()
        if link and (link['is_premium'] != is_premium or link['is_vip'] != is_vip or is_community_partner or clean_addon):
            try:
                music_api('PUT', '/api/platform/video/memberships/' + str(link['agency_user_id']),
                          {'is_premium': bool(is_premium or is_vip or is_community_partner), 'is_vip': bool(is_vip or is_community_partner), 'is_community_partner': bool(is_community_partner), 'creator_addon_slug': clean_addon})
            except (RuntimeError, httpx.HTTPError, ValueError) as exc:
                raise HTTPException(503, 'Mitgliedschaft konnte nicht synchronisiert werden. Bitte SAL Music prüfen und erneut speichern.') from exc
        with database() as db:
            if not db.execute('SELECT id FROM users WHERE id=?', (user_id,)).fetchone():
                raise HTTPException(404)
            db.execute('UPDATE users SET email=?, status=?, is_admin=?, is_premium=?, is_vip=?, is_community_partner=?, creator_addon_slug=? WHERE id=?', (email.strip(), status, is_admin, is_premium, is_vip, is_community_partner, clean_addon, user_id))
            if password:
                db.execute('UPDATE users SET password_hash=? WHERE id=?', (passwords.hash(password), user_id))
        return result('users')

    @app.post('/admin/users/{user_id}/delete')
    def delete_user(user_id: int, request: Request):
        actor = require_admin(request)
        if actor['id'] == user_id:
            raise HTTPException(422, 'Das eigene Administratorkonto kann hier nicht gelöscht werden.')
        with database() as db:
            target = db.execute('SELECT id FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                raise HTTPException(404)
            watermarks = [row['watermark'] for row in db.execute('SELECT watermark FROM channels WHERE user_id=?', (user_id,))]
            db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id, user_id))
            db.execute('DELETE FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)))', (user_id,))
            db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id,))
            db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id,))
            db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id,))
            db.execute('DELETE FROM content_reports WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id, user_id))
            db.execute('DELETE FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM channel_links WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM channel_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR user_id=?', (user_id, user_id))
            db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR subscriber_channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id, user_id))
            db.execute('DELETE FROM agency_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM music_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM channel_members WHERE user_id=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id, user_id))
            db.execute('DELETE FROM channel_team_invites WHERE invited_by=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id, user_id))
            db.execute('DELETE FROM channels WHERE user_id=?', (user_id,))
            db.execute('DELETE FROM agency_accounts WHERE video_user_id=?', (user_id,))
            db.execute('DELETE FROM notifications WHERE user_id=?', (user_id,))
            db.execute('DELETE FROM users WHERE id=?', (user_id,))
        for name in watermarks:
            if re.fullmatch(r'[a-f0-9]{32}\.png', name):
                (Path('/data/images') / name).unlink(missing_ok=True)
        return result('users')

    @app.post('/admin/channels/{channel_id}/delete')
    def delete_channel(channel_id: int, request: Request):
        require_admin(request)
        with database() as db:
            channel = db.execute('SELECT avatar,banner,watermark FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not channel:
                raise HTTPException(404)
            videos = db.execute('SELECT id,filename FROM videos WHERE channel_id=?', (channel_id,)).fetchall()
            db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
            db.execute('DELETE FROM playlists WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?))', (channel_id,))
            db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
            db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
            db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
            db.execute('DELETE FROM content_reports WHERE channel_id=? OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
            db.execute('DELETE FROM videos WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_links WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_subscriptions WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id=? OR subscriber_channel_id=?', (channel_id, channel_id))
            db.execute('DELETE FROM agency_artist_channels WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM music_artist_channels WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_members WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_team_invites WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channels WHERE id=?', (channel_id,))
        for video in videos:
            if re.fullmatch(r'[a-f0-9]{32}\.(mp4|webm)', video['filename']):
                (Path('/data/videos') / video['filename']).unlink(missing_ok=True)
            for image in Path('/data/images').glob(video['id'] + '-*.jpg'):
                image.unlink(missing_ok=True)
        for image_name in (channel['avatar'], channel['banner']):
            if re.fullmatch(r'[a-f0-9]{32}\.jpg', image_name):
                (Path('/data/images') / image_name).unlink(missing_ok=True)
        if re.fullmatch(r'[a-f0-9]{32}\.png', channel['watermark']):
            (Path('/data/images') / channel['watermark']).unlink(missing_ok=True)
        return result('channels')

    @app.post('/admin/groups')
    def create_group(request: Request, name: str = Form(...), description: str = Form('')):
        require_admin(request)
        if not 1 <= len(name.strip()) <= 80 or len(description) > 500:
            raise HTTPException(422)
        try:
            with database() as db:
                db.execute('INSERT INTO video_groups(name,description) VALUES (?,?)', (name.strip(), description.strip()))
        except sqlite3.IntegrityError:
            raise HTTPException(409, 'Gruppe existiert bereits.')
        return result('groups')

def profile_key_html(rows, token, action, fresh=''):
    import html as _html
    esc = lambda x: _html.escape(str(x), quote=True)
    body = '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>html{color-scheme:light dark}body{font:16px system-ui;margin:16px}form{margin:18px 0;padding:12px;border:1px solid #8886;border-radius:10px}input,button{font:inherit;padding:10px;border-radius:7px;border:1px solid #888}button{cursor:pointer;background:#087fa8;color:white;margin:6px}input[readonly]{width:90%;box-sizing:border-box}</style><h2>API-Schlüssel · Profilzugriff</h2><p>Nur lesender Zugriff auf berechtigte Suite-Profile. Schlüssel werden einmal angezeigt.</p>'
    if fresh:
        body += '<p>Jetzt kopieren:</p><input readonly value="' + esc(fresh) + '">'
    if not rows: body += '<p>Noch keine API-Schlüssel erstellt.</p>'
    for name in rows:
        body += '<form method="post" action="'+esc(action)+'"><input type="hidden" name="csrf_token" value="'+esc(token)+'"><input type="hidden" name="name" value="'+esc(name)+'">'+esc(name)+' <button name="operation" value="revoke">Widerrufen</button></form>'
    return body + '<form method="post" action="'+esc(action)+'"><input type="hidden" name="csrf_token" value="'+esc(token)+'"><label>Dienstname <input name="name" required maxlength="80" placeholder="SAL Chat"></label><button name="operation" value="create">API-Key erstellen / erneuern</button></form>'
