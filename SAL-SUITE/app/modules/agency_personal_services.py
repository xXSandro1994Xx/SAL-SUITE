"""Persönliche Dienste der SAL Agency (Passwortmanager, Kontakte/CardDAV, Kalender, Notizen, Lesezeichen, Meine Cloud)."""
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from html import escape as e
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request as OutboundRequest, build_opener
from xml.etree import ElementTree as ET

import jwt
from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError

from modules.cloud import render_cloud_header


def install_agency_personal_services(
    app,
    get_db,
    account,
    portal_page,
    uploads_dir,
    User,
    PasswordFolder,
    PasswordEntry,
    ContactCache,
    PersonalCloudItem,
    PersonalCloudShare,
    AUDIO_TYPES,
    IMAGE_TYPES,
    NoRedirect,
    password_cipher,
    user_password_folder,
    valid_vault_text,
    vault_custom_fields,
    vault_password,
    web_url,
):
    @app.get('/agency/my-services/{service}')
    def personal_service(service: str, db=Depends(get_db), user=Depends(account)):
        descriptions = {
            'cloud': ('Meine Cloud', 'Der persönliche Cloud-Ordner ist noch nicht eingerichtet. Die bestehende SAL Cloud gewährt Administratoren Zugriff und neue Dateien sind standardmäßig öffentlich.'),
            'calendar': ('Meine Kalender', 'Verwalte deine Kalender und Freigaben in der Kalenderverwaltung. Für CalDAV-Apps verwende deinen Suite-Benutzernamen und dein Suite-Passwort.'),
            'contacts': ('Mein Adressbuch', 'Deine Adressbücher werden über denselben DAV-Dienst wie deine Kalender verwaltet. Für CardDAV-Apps verwende deinen Suite-Benutzernamen und dein Suite-Passwort.'),
            'passwords': ('Passwortmanager', 'Der persönliche Passwortmanager ist noch nicht eingerichtet.'),
        }
        descriptions['bookmarks'] = ('Lesezeichen', 'Speichere und verwalte deine persönlichen Links.')
        descriptions['remote'] = ('SAL Remote', 'Fernwartung für Windows- und Linux-Rechner mit Live-Chat.')
        if service not in descriptions:
            raise HTTPException(404)
        title, message = descriptions[service]
        body = '<p>' + e(message) + '</p>'
        if service == 'cloud':
            return RedirectResponse('/agency/private-cloud', status_code=303)
        if service == 'passwords':
            return RedirectResponse('/agency/passwords', status_code=303)
        if service == 'bookmarks':
            return RedirectResponse('/agency/bookmarks', status_code=303)
        if service == 'remote':
            return RedirectResponse('/agency/remote', status_code=303)
        if service == 'calendar':
            public_url = os.getenv('SAL_PUBLIC_URL', '').rstrip('/')
            dav_url = public_url + '/SALCalendar/u' + str(user.id) + '/'
            body += f'<label>Persönliche CalDAV-Adresse<input readonly value="{e(dav_url)}"></label><div id="sal-calendar-app" data-principal="u{user.id}"></div><script src="/agency/calendar-ui.js" defer></script>'
        elif service == 'contacts':
            public_url = os.getenv('SAL_PUBLIC_URL', '').rstrip('/')
            dav_url = public_url + '/SALCalendar/u' + str(user.id) + '/'
            body += f'<label>Persönliche CardDAV-Adresse<input readonly value="{e(dav_url)}"></label><div id="sal-contacts-app" data-principal="u{user.id}"></div><script src="/agency/contacts-ui.js" defer></script>'
        return portal_page(db, user, 'home', title, body, '')

    from modules.sal_passwords import install_password_manager
    from modules.sal_remote import install_sal_remote

    install_password_manager(
        app=app,
        get_db=get_db,
        account=account,
        portal_page=portal_page,
        uploads_dir=uploads_dir,
        User=User,
        PasswordFolder=PasswordFolder,
        PasswordEntry=PasswordEntry,
        password_cipher=password_cipher,
        user_password_folder=user_password_folder,
        valid_vault_text=valid_vault_text,
        vault_custom_fields=vault_custom_fields,
        vault_password=vault_password,
    )
    install_sal_remote(
        app=app,
        get_db=get_db,
        account=account,
        portal_page=portal_page,
        uploads_dir=uploads_dir,
        User=User,
    )

    @app.get('/agency/dav-ui.js')
    def dav_ui_script(user=Depends(account)):
        return FileResponse(Path(__file__).with_name('dav_ui.js'), media_type='application/javascript', headers={'Cache-Control':'no-cache', 'X-Content-Type-Options':'nosniff'})

    @app.get('/agency/contacts-ui.js')
    def contacts_ui_script(user=Depends(account)):
        return FileResponse(Path(__file__).with_name('contacts_ui.js'), media_type='application/javascript', headers={'Cache-Control':'no-cache', 'X-Content-Type-Options':'nosniff'})

    def contact_book_path(user, book: str):
        """Only permit a user's own simple CardDAV address-book paths."""
        path = urlsplit(book or '').path
        # Radicale emits the externally visible script prefix in some responses.
        # Internally it is mounted at /, so normalize it before validating.
        if path.startswith('/SALCalendar/'):
            path = path[len('/SALCalendar'):]
        prefix = f'/u{user.id}/'
        if not path.startswith(prefix) or not path.endswith('/') or path.count('/') != 3:
            raise HTTPException(422, 'Ungültiges Adressbuch.')
        name = path[len(prefix):-1]
        if not re.fullmatch(r'[A-Za-z0-9._~-]{1,180}', name):
            raise HTTPException(422, 'Ungültiges Adressbuch.')
        return path

    def cached_contact_data(raw: str, href: str):
        unfolded = re.sub(r'\r?\n[ \t]', '', raw)
        def values(key):
            return [re.sub(r'\\\\n', ' ', match.group(1).strip(), flags=re.I).replace('\\\\,', ',').replace('\\\\;', ';')
                    for match in re.finditer(r'^' + key + r'(?:;[^:]*)?:(.*)$', unfolded, re.I | re.M)]
        photo = re.search(r'^PHOTO(?:;[^:]*)?:(data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=]+|[A-Za-z0-9+/=]+)$', unfolded, re.I | re.M)
        image = ''
        if photo:
            image = photo.group(1) if photo.group(1).startswith('data:') else ('data:image/' + ('png' if 'TYPE=PNG' in photo.group(0).upper() else 'jpeg') + ';base64,' + photo.group(1))
        n = (values('N') or ['']).pop(0).split(';')
        cats = [part.strip() for value in values('CATEGORIES') for part in value.split(',') if part.strip()]
        address = '\n'.join(part for part in (values('ADR') or [''])[0].split(';') if part)
        return {'path': href, 'raw': raw, 'uid': (values('UID') or [''])[0], 'name': (values('FN') or ['Kontakt'])[0],
                'given': n[1] if len(n) > 1 else '', 'family': n[0] if n else '', 'organization': (values('ORG') or [''])[0],
                'address': address, 'birthday': (values('BDAY') or [''])[0], 'emails': values('EMAIL'), 'phones': values('TEL'),
                'nicknames': values('NICKNAME'), 'urls': values('URL'), 'notes': values('NOTE'), 'categories': cats, 'image': image}

    def sync_contact_cache(db, user, book_path: str):
        """Read CardDAV internally once and persist a local searchable mirror."""
        propfind = b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
        headers = {'X-Remote-User': f'u{user.id}', 'Depth': '1', 'Content-Type': 'application/xml; charset=utf-8'}
        request = OutboundRequest('http://sal-calendar:5232' + book_path, data=propfind, method='PROPFIND', headers=headers)
        try:
            with build_opener().open(request, timeout=20) as response:
                listing = response.read()
            root = ET.fromstring(listing)
        except (HTTPError, URLError, OSError, ET.ParseError) as exc:
            raise HTTPException(503, 'Adressbuchdienst ist vorübergehend nicht erreichbar.') from exc
        hrefs = []
        for node in root.findall('{DAV:}response'):
            href = node.findtext('{DAV:}href') or ''
            path = urlsplit(href).path
            if path.startswith(book_path) and path.lower().endswith('.vcf'):
                hrefs.append(path)
        seen = set()
        for href in hrefs:
            try:
                request = OutboundRequest('http://sal-calendar:5232' + href, headers={'X-Remote-User': f'u{user.id}'})
                with build_opener().open(request, timeout=12) as response:
                    raw = response.read().decode('utf-8', 'replace')
            except (HTTPError, URLError, OSError):
                # A broken/deleted vCard must not make the complete address book unusable.
                continue
            data = cached_contact_data(raw, href)
            row = db.query(ContactCache).filter_by(owner_id=user.id, book_path=book_path, href=href).first()
            if not row:
                row = ContactCache(owner_id=user.id, book_path=book_path, href=href, vcard=raw)
                db.add(row)
            row.vcard, row.display_name = raw, data['name'][:300]
            row.email_text = ' '.join(data['emails'])
            row.phone_text = ' '.join(data['phones'])
            row.category_text = ' '.join(data['categories'])
            seen.add(href)
        stale = db.query(ContactCache).filter_by(owner_id=user.id, book_path=book_path)
        if seen:
            stale.filter(~ContactCache.href.in_(seen)).delete(synchronize_session=False)
        else:
            stale.delete(synchronize_session=False)
        db.commit()

    @app.get('/agency/contacts/cache')
    def contacts_cache(book: str, page: int = 1, query: str = '', category: str = '', refresh: int = 0,
                       db=Depends(get_db), user=Depends(account)):
        book_path = contact_book_path(user, book)
        if refresh or not db.query(ContactCache.id).filter_by(owner_id=user.id, book_path=book_path).first():
            sync_contact_cache(db, user, book_path)
        page = max(1, min(int(page or 1), 100000))
        query = (query or '').strip()[:200]
        category = (category or '').strip()[:150]
        rows = db.query(ContactCache).filter_by(owner_id=user.id, book_path=book_path)
        if category:
            rows = rows.filter(ContactCache.category_text.ilike('%' + category + '%'))
        if query:
            needle = '%' + query + '%'
            rows = rows.filter(or_(ContactCache.display_name.ilike(needle), ContactCache.email_text.ilike(needle), ContactCache.phone_text.ilike(needle)))
        total = rows.count()
        items = rows.order_by(ContactCache.display_name.asc(), ContactCache.id.asc()).offset((page - 1) * 10).limit(10).all()
        categories = [row[0] for row in db.query(ContactCache.category_text).filter_by(owner_id=user.id, book_path=book_path).all()]
        all_categories = sorted({part.strip() for value in categories for part in value.split() if part.strip()}, key=str.casefold)
        return {'page': page, 'page_size': 10, 'total': total, 'pages': max(1, (total + 9) // 10), 'categories': all_categories,
                # Browser-side editing still uses the public proxy route.
                'contacts': [cached_contact_data(row.vcard, '/SALCalendar' + row.href) for row in items]}

    @app.post('/agency/contacts/cache/refresh')
    def contacts_cache_refresh(book: str = Form(...), db=Depends(get_db), user=Depends(account)):
        book_path = contact_book_path(user, book)
        sync_contact_cache(db, user, book_path)
        return {'ok': True}

    @app.get('/agency/contacts/cache/duplicates')
    def contacts_duplicates(book: str, refresh: int = 0, db=Depends(get_db), user=Depends(account)):
        """Find possible duplicates without changing CardDAV data.

        A match is offered only when a non-empty normalized email, telephone
        number or complete display name occurs more than once.  The browser
        must explicitly approve every merge afterwards.
        """
        book_path = contact_book_path(user, book)
        if refresh:
            sync_contact_cache(db, user, book_path)
        rows = db.query(ContactCache).filter_by(owner_id=user.id, book_path=book_path).order_by(ContactCache.display_name, ContactCache.id).all()
        groups = {}
        def add(key, row):
            if key:
                groups.setdefault(key, []).append(row)
        for row in rows:
            data = cached_contact_data(row.vcard, '/SALCalendar' + row.href)
            for email in data['emails']:
                add('email:' + email.strip().casefold(), row)
            for phone in data['phones']:
                normalized = re.sub(r'\D+', '', phone)
                if len(normalized) >= 5:
                    add('phone:' + normalized, row)
            normalized_name = re.sub(r'[^\w]+', '', data['name'].casefold())
            if len(normalized_name) >= 3:
                add('name:' + normalized_name, row)
        pairs, emitted = [], set()
        for key, matches in groups.items():
            unique = {row.id: row for row in matches}
            if len(unique) < 2:
                continue
            signature = tuple(sorted(unique))
            if signature in emitted:
                continue
            emitted.add(signature)
            contacts = [cached_contact_data(row.vcard, '/SALCalendar' + row.href) for row in unique.values()]
            pairs.append({'reason': key.split(':', 1)[0], 'contacts': contacts})
            if len(pairs) >= 100:
                break
        return {'groups': pairs, 'total': len(pairs)}

    @app.get('/agency/calendar-ui.js')
    def calendar_ui_script(user=Depends(account)):
        return FileResponse(Path(__file__).with_name('calendar_ui.js'), media_type='application/javascript', headers={'Cache-Control':'no-cache', 'X-Content-Type-Options':'nosniff'})

    def personal_cloud_access(db, user, item):
        if not item:
            return False
        if item.owner_id == user.id:
            return True
        groups = set(getattr(user, 'permission_group_names', []) or [])
        current, seen = item, set()
        while current and current.id not in seen:
            seen.add(current.id)
            for share in db.query(PersonalCloudShare).filter_by(item_id=current.id).all():
                if share.recipient_id == user.id or (share.group_name and share.group_name in groups):
                    return True
            current = db.get(PersonalCloudItem, current.parent_id) if current.parent_id else None
        return False

    def personal_cloud_name(name):
        name = name.strip()
        if not name or name in {'.', '..'} or len(name) > 255 or any(ord(c) < 32 or c in '/\\' for c in name):
            raise HTTPException(422, 'Ungültiger Name.')
        return name

    def personal_cloud_size(size):
        value, unit = float(max(0, int(size or 0))), 0
        units = ('Byte', 'KB', 'MB', 'GB', 'TB')
        while value >= 1024 and unit < len(units) - 1:
            value /= 1024
            unit += 1
        return f'{int(value)} {units[unit]}' if unit == 0 else f'{value:.1f} {units[unit]}'

    def personal_cloud_folder(db, user, folder_id, owner_only=False):
        if folder_id is None:
            return None
        item = db.get(PersonalCloudItem, folder_id)
        if not item or not item.is_folder or not personal_cloud_access(db, user, item) or (owner_only and item.owner_id != user.id):
            raise HTTPException(404, 'Ordner nicht gefunden.')
        return item

    def notes_root(db, user):
        db.query(User).filter_by(id=user.id).with_for_update().first()
        root = db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=None, name='.Notizen', is_folder=1).order_by(PersonalCloudItem.id).first()
        if not root:
            root = PersonalCloudItem(owner_id=user.id, parent_id=None, name='.Notizen', is_folder=1)
            db.add(root)
            db.commit()
            db.refresh(root)
        return root

    @app.get('/agency/notes')
    def personal_notes(category: str = 'all', q: str = '', db=Depends(get_db), user=Depends(account)):
        root = notes_root(db, user)
        categories = db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=root.id, is_folder=1).order_by(PersonalCloudItem.name).all()
        category_ids = {item.id for item in categories}
        if category == 'none':
            parent_ids = [root.id]
        elif category == 'all':
            parent_ids = [root.id] + list(category_ids)
        elif category.isdigit() and int(category) in category_ids:
            parent_ids = [int(category)]
        else: raise HTTPException(404)
        notes = db.query(PersonalCloudItem).filter(PersonalCloudItem.owner_id == user.id, PersonalCloudItem.parent_id.in_(parent_ids), PersonalCloudItem.is_folder == 0).order_by(PersonalCloudItem.name).all()
        notes = [item for item in notes if item.name.lower().endswith('.md') and q.strip().casefold() in item.name.casefold()]
        category_links = ''.join(f'<a href="/agency/notes?category={item.id}" class="notes-category {"active" if category == str(item.id) else ""}">📁 {e(item.name)}</a>' for item in categories)
        choices = ''.join(f'<option value="{item.id}" {"selected" if category == str(item.id) else ""}>{e(item.name)}</option>' for item in categories)
        rows = ''.join(f'<a class="notes-entry" href="/agency/private-cloud/markdown/{item.id}"><strong>{e(item.name[:-3])}</strong><span>Bearbeiten →</span></a>' for item in notes)
        body = f'''<style>.notes-layout{{display:grid;grid-template-columns:230px minmax(0,1fr);gap:18px}}.notes-side{{background:#1e293b;color:white;border-radius:10px;padding:14px}}.notes-side a{{display:block;color:#e2e8f0;padding:10px;text-decoration:none;border-radius:6px}}.notes-side a:hover,.notes-side a.active{{background:#334155;color:white}}.notes-side input,.notes-side button{{width:100%}}.notes-main{{min-width:0}}.notes-entry{{display:flex;justify-content:space-between;gap:12px;padding:13px;border:1px solid #dbe3ec;border-radius:8px;margin:8px 0;text-decoration:none;color:#1e293b}}.notes-entry:hover{{background:#eff6ff}}@media(max-width:800px){{.notes-layout{{grid-template-columns:1fr}}}}</style><div class="notes-layout"><nav class="notes-side"><a href="/agency/notes" class="{'active' if category == 'all' else ''}">🕘 Alle Notizen</a><strong>Kategorien</strong><a href="/agency/notes?category=none" class="{'active' if category == 'none' else ''}">📁 Ohne Kategorie</a>{category_links}<details><summary>＋ Kategorie erstellen</summary><form method="post" action="/agency/notes/category"><input name="name" placeholder="Kategoriename" maxlength="100" required><button>Erstellen</button></form></details></nav><section class="notes-main"><details><summary class="btn">＋ Neue Notiz</summary><form method="post" action="/agency/notes/create"><label>Titel<input name="title" maxlength="200" required></label><label>Kategorie<select name="category"><option value="">Ohne Kategorie</option>{choices}</select></label><button>Notiz erstellen</button></form></details><form method="get" action="/agency/notes"><input type="hidden" name="category" value="{e(category)}"><input name="q" placeholder="Nach Notizen suchen" value="{e(q)}"><button>Suchen</button></form>{rows or '<p>Keine Notizen gefunden.</p>'}</section></div><dialog id="private-md" style="width:min(850px,95vw);border:0;border-radius:12px"><h2>Notiz bearbeiten</h2><form id="private-md-form"><textarea name="content" style="width:100%;min-height:350px"></textarea><p role="status"></p><button>Speichern</button> <button type="button" onclick="document.getElementById('private-md').close()">Schließen</button></form></dialog><script src="/agency/private-cloud/editor.js" defer></script>'''
        return portal_page(db, user, 'home', 'Meine Notizen', body, '')

    @app.post('/agency/notes/category')
    def personal_notes_category(name: str = Form(...), db=Depends(get_db), user=Depends(account)):
        root = notes_root(db, user)
        name = personal_cloud_name(name)
        if len(name) > 100 or name.startswith('.'): raise HTTPException(422, 'Ungültiger Kategoriename.')
        if db.query(PersonalCloudItem).filter_by(owner_id=user.id,parent_id=root.id,name=name,is_folder=1).first(): raise HTTPException(409, 'Kategorie existiert bereits.')
        row = PersonalCloudItem(owner_id=user.id,parent_id=root.id,name=name,is_folder=1)
        db.add(row); db.commit(); db.refresh(row)
        return RedirectResponse('/agency/notes?' + urlencode({'category':row.id}), status_code=303)

    @app.post('/agency/notes/create')
    def personal_notes_create(title: str = Form(...), category: str = Form(''), db=Depends(get_db), user=Depends(account)):
        root = notes_root(db, user)
        parent = root.id
        if category:
            if not category.isdigit(): raise HTTPException(422)
            folder = db.get(PersonalCloudItem, int(category))
            if not folder or folder.owner_id != user.id or not folder.is_folder or folder.parent_id != root.id: raise HTTPException(404)
            parent = folder.id
        title = personal_cloud_name(title)
        if len(title)>200: raise HTTPException(422)
        name = title if title.lower().endswith('.md') else title + '.md'
        if db.query(PersonalCloudItem).filter_by(owner_id=user.id,parent_id=parent,name=name).first(): raise HTTPException(409, 'Eine Notiz mit diesem Namen existiert bereits.')
        directory = Path(uploads_dir) / 'private-cloud' / str(user.id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = secrets.token_hex(32); path = directory / key
        try:
            with path.open('xb'): pass
            db.add(PersonalCloudItem(owner_id=user.id,parent_id=parent,name=name,is_folder=0,storage_key=key,size=0))
            db.commit()
        except Exception:
            db.rollback(); path.unlink(missing_ok=True); raise
        return RedirectResponse('/agency/notes?' + urlencode({'category':category or 'none'}), status_code=303)

    def bookmarks_store(db, user):
        """Keep bookmarks in the user's hidden private-cloud folder for future client sync."""
        db.query(User).filter_by(id=user.id).with_for_update().first()
        root = db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=None, name='.Lesezeichen', is_folder=1).order_by(PersonalCloudItem.id).first()
        if not root:
            root = PersonalCloudItem(owner_id=user.id, parent_id=None, name='.Lesezeichen', is_folder=1)
            db.add(root); db.commit(); db.refresh(root)
        store = db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=root.id, name='bookmarks.json', is_folder=0).order_by(PersonalCloudItem.id).first()
        directory = Path(uploads_dir) / 'private-cloud' / str(user.id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not store:
            key = secrets.token_hex(32)
            path = directory / key
            with path.open('x', encoding='utf-8') as target:
                json.dump([], target)
            store = PersonalCloudItem(owner_id=user.id, parent_id=root.id, name='bookmarks.json', is_folder=0, storage_key=key, size=2)
            db.add(store); db.commit(); db.refresh(store)
        path = directory / store.storage_key
        return store, path

    def load_bookmarks(db, user):
        store, path = bookmarks_store(db, user)
        try:
            payload = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else []
        except (OSError, UnicodeError, json.JSONDecodeError):
            payload = []
        if not isinstance(payload, list):
            payload = []
        return store, path, [item for item in payload if isinstance(item, dict)]

    def save_bookmarks(db, store, path, bookmarks):
        raw = json.dumps(bookmarks, ensure_ascii=False, separators=(',', ':'))
        if len(raw.encode('utf-8')) > 2 * 1024 * 1024:
            raise HTTPException(413, 'Die Lesezeichensammlung ist zu groß.')
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(raw, encoding='utf-8')
        temp.replace(path)
        store.size = len(raw.encode('utf-8'))
        db.commit()

    @app.get('/agency/api/extension/bookmarks')
    def extension_bookmarks(db=Depends(get_db), user=Depends(account)):
        _, _, items = load_bookmarks(db, user)
        safe = []
        for item in items:
            url = str(item.get('url', ''))
            parts = urlsplit(url)
            if parts.scheme in ('http', 'https') and parts.hostname and not parts.username and not parts.password:
                safe.append({'id': str(item.get('id', '')), 'title': str(item.get('title', ''))[:200], 'url': url})
        return JSONResponse({'bookmarks': safe}, headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/agency/bookmarks')
    def bookmarks(notice: str = '', q: str = '', db=Depends(get_db), user=Depends(account)):
        _, _, items = load_bookmarks(db, user)
        needle = q.strip().casefold()
        if needle:
            items = [item for item in items if needle in str(item.get('title', '')).casefold() or needle in str(item.get('url', '')).casefold() or needle in str(item.get('tags', '')).casefold()]
        items.sort(key=lambda item: str(item.get('title', '')).casefold())
        cards = ''
        for item in items:
            ident = e(str(item.get('id', '')))
            title = e(str(item.get('title', 'Unbenannt')))
            url = str(item.get('url', ''))
            parsed = urlsplit(url)
            host = e(parsed.hostname or url)
            tags = e(str(item.get('tags', '')))
            cards += f'<article class="bookmark"><div><h3><a href="{e(url)}" target="_blank" rel="noopener noreferrer">{title}</a></h3><a class="bookmark-url" href="{e(url)}" target="_blank" rel="noopener noreferrer">{host}</a>{f"<p>{tags}</p>" if tags else ""}</div><form method="post" action="/agency/bookmarks/delete"><input type="hidden" name="bookmark_id" value="{ident}"><button class="delete" aria-label="{title} löschen">×</button></form></article>'
        body = f'''<style>.bookmarks-head{{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}}.bookmark-form{{display:grid;grid-template-columns:1fr 1.6fr 1fr auto;gap:8px;margin:16px 0}}.bookmark{{display:flex;justify-content:space-between;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:9px;margin:8px 0;background:#fff}}.bookmark h3{{margin:0 0 4px}}.bookmark-url{{font-size:.9rem;color:#475569;overflow-wrap:anywhere}}.bookmark p{{margin:8px 0 0;color:#475569}}.delete{{color:#b91c1c;padding:2px 9px;font-size:20px}}@media(max-width:760px){{.bookmark-form{{grid-template-columns:1fr}}}}</style><div class="bookmarks-head"><div><h2>Meine Lesezeichen</h2><p class="muted">Gespeichert in deiner privaten Cloud: <code>.Lesezeichen/bookmarks.json</code></p></div><a class="btn" href="/agency/private-cloud?section=private">Private Cloud</a></div><form method="get" class="bookmark-form"><input name="q" value="{e(q)}" placeholder="Lesezeichen durchsuchen"><button>Suchen</button></form><form method="post" action="/agency/bookmarks/add" class="bookmark-form"><input name="title" maxlength="200" required placeholder="Name"><input name="url" type="url" maxlength="2048" required placeholder="https://..."><input name="tags" maxlength="300" placeholder="Tags, z. B. Arbeit"><button>Lesezeichen speichern</button></form>{cards or '<p>Noch keine Lesezeichen vorhanden.</p>'}'''
        return portal_page(db, user, 'home', 'Lesezeichen', body, notice)

    @app.post('/agency/bookmarks/add')
    def bookmark_add(title: str = Form(...), url: str = Form(...), tags: str = Form(''), db=Depends(get_db), user=Depends(account)):
        title, url, tags = valid_vault_text(title, 200), valid_vault_text(url, 2048), valid_vault_text(tags, 300)
        parts = urlsplit(url)
        if not title or parts.scheme not in {'http', 'https'} or not parts.hostname:
            raise HTTPException(422, 'Bitte einen Namen und eine vollständige http(s)-Adresse eingeben.')
        store, path, items = load_bookmarks(db, user)
        items.append({'id': secrets.token_urlsafe(12), 'title': title, 'url': url, 'tags': tags, 'created_at': datetime.now(timezone.utc).isoformat()})
        save_bookmarks(db, store, path, items)
        return RedirectResponse('/agency/bookmarks?' + urlencode({'notice':'Lesezeichen gespeichert.'}), status_code=303)

    @app.post('/agency/bookmarks/delete')
    def bookmark_delete(bookmark_id: str = Form(...), db=Depends(get_db), user=Depends(account)):
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,32}', bookmark_id):
            raise HTTPException(422)
        store, path, items = load_bookmarks(db, user)
        updated = [item for item in items if item.get('id') != bookmark_id]
        if len(updated) == len(items):
            raise HTTPException(404)
        save_bookmarks(db, store, path, updated)
        return RedirectResponse('/agency/bookmarks?' + urlencode({'notice':'Lesezeichen gelöscht.'}), status_code=303)

    @app.get('/agency/private-cloud')
    def personal_cloud(request: Request, section: str = 'private', folder_id: int = None, sal_folder_id: int = None, hidden: int = 0, notice: str = '', db=Depends(get_db), user=Depends(account)):
        if section not in {'private', 'received', 'sent', 'sal'}:
            raise HTTPException(404)
        sidebar = '<nav class="admin-subnav"><div class="admin-menu-title">Meine Cloud</div>' + ''.join(f'<a href="/agency/private-cloud?section={key}"' + (' class="active"' if section == key else '') + '>' + label + '</a>' for key,label in [('private','Private Cloud'),('received','Für mich freigegeben'),('sent','Von mir freigegeben'),('sal','SAL Cloud')]) + '</nav>'
        if section == 'sal':
            from main import CloudItem
            from modules.cloud import user_has_cloud_access
            current = db.get(CloudItem, sal_folder_id) if sal_folder_id else None
            if sal_folder_id and (not current or not current.is_folder or not user_has_cloud_access(current, user)):
                raise HTTPException(404)
            cloud_items = db.query(CloudItem).filter(CloudItem.parent_id == sal_folder_id).order_by(CloudItem.is_folder.desc(), CloudItem.name).all()
            rows = ''
            for item in cloud_items:
                if not user_has_cloud_access(item, user): continue
                target = f'/agency/private-cloud?section=sal&sal_folder_id={item.id}' if item.is_folder else f'/cloud/edit/{item.id}' if item.name.lower().endswith(('.docx','.xlsx','.pptx')) else f'/cloud/download/{item.id}'
                rows += f'<tr><td><a href="{target}">{"📁" if item.is_folder else "📄"} {e(item.name)}</a></td><td>{"Ordner" if item.is_folder else str(item.file_size or 0) + " Byte"}</td></tr>'
            parent = sal_folder_id or ''
            controls = f'''<details><summary class="btn">＋ Neu</summary><form method="post" action="/cloud/create_folder"><input type="hidden" name="parent_id" value="{parent}"><label>Neuer Ordner<input name="name" required maxlength="255"></label><button>Ordner erstellen</button></form><form method="post" action="/cloud/create_file"><input type="hidden" name="parent_id" value="{parent}"><label>Office-Dokument<input name="filename" required></label><select name="ext"><option value="docx">Word</option><option value="xlsx">Excel</option><option value="pptx">PowerPoint</option></select><button>Dokument erstellen</button></form><form method="post" enctype="multipart/form-data" action="/cloud/upload_file"><input type="hidden" name="parent_id" value="{parent}"><input type="file" name="files" multiple required><button>Dateien hochladen</button></form></details>'''
            path = f'<p>Ordner: {e(current.name)} · <a href="/agency/private-cloud?section=sal">SAL Cloud Übersicht</a></p>' if current else ''
            if user.role == 'admin' or getattr(user, 'agency_rights', None) is not None or 'cloud' in (user.allowed_views or '').split(','):
                full_view = '/?' + urlencode({'tab':'cloud', **({'folder_id':sal_folder_id} if sal_folder_id else {})})
                path += f'<p><a href="{e(full_view)}">Vollständige SAL-Cloud-Verwaltung öffnen</a></p>'
            body = '<div id="private-cloud-workspace"></div><style>.main-area:has(#private-cloud-workspace){max-width:1600px}.agency-artist-workspace .admin-workspace{grid-template-columns:210px minmax(0,1fr)}</style>' + path + controls + '<table><thead><tr><th>Name</th><th>Typ / Größe</th></tr></thead><tbody>' + (rows or '<tr><td colspan="2">Keine Einträge vorhanden.</td></tr>') + '</tbody></table>'
            return portal_page(db, user, 'home', 'SAL Cloud', body, notice, sidebar=sidebar)
        folder = personal_cloud_folder(db, user, folder_id)
        if folder:
            items = db.query(PersonalCloudItem).filter_by(parent_id=folder.id).order_by(PersonalCloudItem.is_folder.desc(), PersonalCloudItem.name).all()
            items = [item for item in items if personal_cloud_access(db, user, item)]
        elif section == 'private':
            items = db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=None).order_by(PersonalCloudItem.is_folder.desc(), PersonalCloudItem.name).all()
        elif section == 'received':
            shares = db.query(PersonalCloudShare).filter(PersonalCloudShare.token == None).all()
            ids = {s.item_id for s in shares if s.recipient_id == user.id or (s.group_name and s.group_name in set(getattr(user, 'permission_group_names', []) or []))}
            items = db.query(PersonalCloudItem).filter(PersonalCloudItem.id.in_(ids), PersonalCloudItem.owner_id != user.id).all() if ids else []
        elif section == 'sent':
            items = db.query(PersonalCloudItem).join(PersonalCloudShare, PersonalCloudShare.item_id == PersonalCloudItem.id).filter(PersonalCloudItem.owner_id == user.id).distinct().all()
        else:
            raise HTTPException(404)
        can_write = (section == 'private' and not folder) or (folder and folder.owner_id == user.id)
        if not hidden:
            items = [item for item in items if not item.name.startswith('.')]
        parent = folder.id if folder else ''
        controls = f"""
        <div class="pc-create-grid">
            <section class="card">
                <h3>?? Neuen Ordner anlegen</h3>
                <form method="post" action="/agency/private-cloud/folder">
                    <input type="hidden" name="parent_id" value="{parent}">
                    <label>Ordnername<input name="name" maxlength="255" required></label>
                    <button class="btn-cyan">? Ordner anlegen</button>
                </form>
            </section>
            <section class="card">
                <h3>?? Dokument erstellen oder Datei hochladen</h3>
                <form class="pc-office-form" method="post" action="/agency/private-cloud/create">
                    <input type="hidden" name="parent_id" value="{parent}">
                    <label>Dokumentname<input name="name" maxlength="220" required></label>
                    <label>Dateityp<select name="kind">
                        <option value="docx">Word (.docx)</option>
                        <option value="xlsx">Excel (.xlsx)</option>
                        <option value="pptx">PowerPoint (.pptx)</option>
                    </select></label>
                    <button>? Erstellen</button>
                </form>
                <div class="pc-extra-actions" id="pc-new">
                    <button type="button" class="btn-success" data-create="upload">? Datei hochladen</button>
                    <details>
                        <summary class="btn btn-secondary">? Weitere Dateitypen</summary>
                        <div class="pc-new-menu">
                            <button type="button" data-create="markdown">Markdown-Datei</button>
                            <button type="button" data-create="link">Link</button>
                        </div>
                    </details>
                    <form hidden data-create-form="document" method="post" action="/agency/private-cloud/create">
                        <input type="hidden" name="parent_id" value="{parent}">
                        <input type="hidden" name="kind">
                        <label>Name<input name="name" maxlength="220" required></label>
                        <label>Linkadresse<input type="url" name="link" placeholder="https://?"></label>
                        <button>Erstellen</button>
                    </form>
                    <form hidden data-create-form="upload" method="post" enctype="multipart/form-data" action="/agency/private-cloud/upload">
                        <input type="hidden" name="parent_id" value="{parent}">
                        <label>Datei ausw?hlen<input type="file" name="file" required></label>
                        <button>Hochladen</button>
                    </form>
                </div>
            </section>
        </div>""" if can_write else ""
        rows = ''
        for item in items:
            name = e(item.name)
            suffix = Path(item.name).suffix.lower()
            is_audio = suffix in AUDIO_TYPES
            is_pdf = suffix == '.pdf'
            is_image = suffix in IMAGE_TYPES
            is_office = suffix in {'.docx', '.xlsx', '.pptx'}
            folder_link = f'/agency/private-cloud?section={section}&folder_id={item.id}&hidden={1 if hidden else 0}'
            if item.is_folder:
                name_html = f'<a href="{folder_link}">📁 {name}</a>'
            elif is_audio:
                name_html = f'<button type="button" class="pc-file-name" data-pc-audio="/agency/private-cloud/preview/{item.id}" data-pc-name="{name}">🎵 {name}</button>'
            elif is_office and item.owner_id == user.id:
                name_html = f'<a class="pc-file-name" href="/agency/private-cloud/office/{item.id}">📄 {name}</a>'
            elif suffix == '.md' and item.owner_id == user.id:
                name_html = f'<a class="pc-file-name" href="/agency/private-cloud/markdown/{item.id}">📄 {name}</a>'
            elif is_pdf or is_image:
                name_html = f'<button type="button" class="pc-file-name" data-pc-preview="{item.id}" data-pc-name="{name}">📄 {name}</button>'
            elif suffix == '.url':
                name_html = f'<a class="pc-file-name" href="/agency/private-cloud/link/{item.id}">🔗 {name}</a>'
            else:
                name_html = f'<span class="pc-file-name">📄 {name}</span>'
            view = f'<button type="button" class="btn-secondary" data-pc-preview="{item.id}" data-pc-name="{name}">👁 Vorschau</button>' if is_pdf or is_image else ''
            office = f'<a class="btn" href="/agency/private-cloud/office/{item.id}">✏️ In Euro-Office bearbeiten</a>' if is_office and item.owner_id == user.id else ''
            download = f'<a class="btn pc-download" href="/agency/private-cloud/files/{item.id}">⬇ Herunterladen</a>' if not item.is_folder else ''
            share = f'<button type="button" class="btn" data-pc-share="{item.id}" data-pc-share-name="{name}">🔗 Teilen</button>' if item.owner_id == user.id else ''
            checkbox = f'<input type="checkbox" class="pc-select" value="{item.id}" aria-label="{name} auswählen">' if item.owner_id == user.id else ''
            rename = f'<button type="button" class="pc-rename" data-id="{item.id}" data-name="{name}" aria-label="{name} umbenennen">✎</button>' if item.owner_id == user.id else ''
            rows += f'<tr><td>{checkbox}</td><td>{name_html} {rename}</td><td>{"Ordner" if item.is_folder else personal_cloud_size(item.size)}</td><td><div class="pc-actions">{view}{office}{download}{share}</div></td></tr>'
        title = {'private':'Private Cloud','received':'F?r mich freigegeben','sent':'Von mir freigegeben'}[section]
        root = '/agency/private-cloud?' + urlencode({'section':section, 'hidden':hidden})
        crumbs = []
        current = folder
        seen = set()
        while current and current.id not in seen and personal_cloud_access(db, user, current):
            seen.add(current.id)
            crumbs.append(f'<a href="{e(root)}&amp;folder_id={current.id}">{e(current.name)}</a>')
            current = db.get(PersonalCloudItem, current.parent_id) if current.parent_id else None
        breadcrumb = ' / '.join([f'<a href="{e(root)}">?? {title}</a>', *reversed(crumbs)])
        toggle = '/agency/private-cloud?' + urlencode({'section':section,'hidden':0 if hidden else 1, **({'folder_id':folder.id} if folder else {})})
        toggle_label = "Versteckte Eintr?ge ausblenden" if hidden else "Versteckte Eintr?ge einblenden"
        actions = f'<a class="btn btn-secondary" href="{e(toggle)}">{toggle_label}</a>'
        header = render_cloud_header(title, breadcrumb, actions=actions)
        listing = rows or '<tr><td colspan="4">Keine Eintr?ge vorhanden.</td></tr>'
        body = f"""
        <section id="private-cloud-workspace">
            {header}
            {controls}
            <section class="card pc-listing">
                <h3>?? Ordnerinhalt ({len(items)} Eintr?ge sichtbar)</h3>
                <div id="pc-toolbar" hidden>
                    <span id="pc-count"></span>
                    <button type="button" data-action="copy">Kopieren nach</button>
                    <button type="button" data-action="move">Verschieben nach</button>
                    <button type="button" data-action="zip">Als ZIP herunterladen</button>
                    <button type="button" class="btn-danger" data-action="delete">L?schen</button>
                </div>
                <div class="pc-table-wrap"><table>
                    <thead><tr><th>Auswahl</th><th>Name</th><th>Gr??e / Typ</th><th>Aktionen</th></tr></thead>
                    <tbody>{listing}</tbody>
                </table></div>
            </section>
        </section>
        <style>
            .main-area:has(#private-cloud-workspace) {{max-width:1600px}}
            .agency-artist-workspace .admin-workspace:has(#private-cloud-workspace) {{grid-template-columns:210px minmax(0,1fr)}}
            #private-cloud-workspace .card {{min-width:0}}
            #private-cloud-workspace h3 {{margin:0 0 12px}}
            #private-cloud-workspace nav a {{color:#2563eb;font-weight:700}}
            .pc-create-grid {{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-bottom:16px}}
            .pc-create-grid .card {{margin:0}}
            .pc-create-grid form {{display:grid;gap:8px}}
            .pc-office-form {{grid-template-columns:minmax(0,1fr) minmax(105px,.65fr) auto;align-items:end}}
            .pc-extra-actions {{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;padding-top:12px;border-top:1px solid #e2e8f0}}
            .pc-extra-actions details {{position:relative}}
            #pc-new form[hidden] {{display:none!important}}
            .pc-new-menu {{position:absolute;z-index:40;top:calc(100% + 6px);right:0;min-width:180px;padding:6px;background:#fff;border:1px solid #d8e0eb;border-radius:10px;box-shadow:0 8px 24px #0f172a30}}
            .pc-new-menu button {{display:block;width:100%;text-align:left;background:transparent;color:#17243b;border:0;padding:10px;border-radius:6px;white-space:nowrap}}
            .pc-new-menu button:hover,.pc-new-menu button:focus {{background:#eaf0fb}}
            .pc-table-wrap {{overflow-x:auto}}
            .pc-listing thead {{background:#f1f5f9}}
            #pc-toolbar:not([hidden]),.pc-actions {{display:flex;align-items:center;flex-wrap:wrap;gap:7px}}
            .pc-file-name {{border:0;background:transparent;color:#17243b;padding:0;font:inherit;font-weight:700;text-align:left;text-decoration:none;overflow-wrap:anywhere}}
            button.pc-file-name {{cursor:pointer}}
            .pc-download {{display:inline-flex!important;align-items:center;white-space:nowrap}}
            @media(max-width:1250px) {{.pc-office-form {{grid-template-columns:1fr}}}}
            @media(max-width:1050px) {{.pc-create-grid {{grid-template-columns:1fr}}}}
            @media(max-width:800px) {{.agency-artist-workspace .admin-workspace:has(#private-cloud-workspace) {{grid-template-columns:minmax(0,1fr)}}}}
        </style>
        """
        body += """<dialog id="private-md" style="width:min(850px,95vw);border:0;border-radius:12px"><h2>Markdown bearbeiten</h2><form id="private-md-form"><textarea name="content" style="width:100%;min-height:350px"></textarea><p role="status"></p><button>Speichern</button> <button type="button" onclick="document.getElementById('private-md').close()">Schließen</button></form></dialog><dialog id="pc-preview" style="width:min(1100px,96vw);height:min(82vh,900px);border:0;border-radius:12px;padding:16px"><header style="display:flex;justify-content:space-between;gap:10px"><strong data-title></strong><button type="button" data-close>Schließen</button></header><iframe style="width:100%;height:calc(100% - 46px);border:0"></iframe></dialog><script src="/agency/private-cloud/editor.js" defer></script><script src="/agency/private-cloud/actions.js" defer></script>"""
        return portal_page(db, user, 'home', title, body, notice, sidebar=sidebar, custom_header=True)

    @app.get('/agency/private-cloud/editor.js')
    def personal_cloud_editor_script(user=Depends(account)):
        return FileResponse(Path(__file__).with_name('private_cloud_editor.js'), media_type='application/javascript', headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})

    @app.get('/agency/private-cloud/actions.js')
    def personal_cloud_actions_script(user=Depends(account)):
        return FileResponse(Path(__file__).with_name('private_cloud_actions.js'), media_type='application/javascript', headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})

    @app.get('/agency/private-cloud/folders')
    def personal_cloud_folders(hidden: int = 0, db=Depends(get_db), user=Depends(account)):
        folders = db.query(PersonalCloudItem).filter_by(owner_id=user.id, is_folder=1).order_by(PersonalCloudItem.name).all()
        if not hidden:
            folders = [folder for folder in folders if not folder.name.startswith('.')]
        return JSONResponse([{'id':f.id,'parent_id':f.parent_id,'name':f.name} for f in folders], headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-cloud/rename/{item_id}')
    def personal_cloud_rename(item_id: int, name: str = Form(...), db=Depends(get_db), user=Depends(account)):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.owner_id != user.id: raise HTTPException(404)
        name = personal_cloud_name(name)
        if not item.is_folder and Path(name).suffix.lower() != Path(item.name).suffix.lower():
            raise HTTPException(422, 'Die Dateiendung muss erhalten bleiben.')
        item.name = name
        db.commit()
        return JSONResponse({'ok':True,'name':name}, headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-cloud/bulk')
    async def personal_cloud_bulk(request: Request, db=Depends(get_db), user=Depends(account)):
        data = await request.json()
        action = data.get('action') if isinstance(data, dict) else None
        ids = data.get('ids') if isinstance(data, dict) else None
        if action not in {'copy','move','delete','zip'} or not isinstance(ids, list) or not ids or len(ids)>100 or any(type(i) is not int or i<1 for i in ids): raise HTTPException(422)
        ids = list(dict.fromkeys(ids))
        selected = db.query(PersonalCloudItem).filter(PersonalCloudItem.id.in_(ids), PersonalCloudItem.owner_id == user.id).all()
        if len(selected) != len(ids): raise HTTPException(404)
        selected_ids = set(ids)
        for item in selected:
            current = item
            seen = set()
            while current.parent_id:
                if current.parent_id in seen: raise HTTPException(409, 'Ungültige Ordnerstruktur.')
                if current.parent_id in selected_ids: raise HTTPException(422, 'Bitte nicht gleichzeitig einen Ordner und dessen Inhalt auswählen.')
                seen.add(current.parent_id)
                current = db.get(PersonalCloudItem, current.parent_id)
                if not current or current.owner_id != user.id: raise HTTPException(409)
        descendants = []
        def collect(item):
            descendants.append(item)
            if len(descendants)>5000: raise HTTPException(413, 'Zu viele Einträge.')
            if item.is_folder:
                for child in db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=item.id).all(): collect(child)
        for item in selected: collect(item)
        if action == 'zip':
            if sum(i.size or 0 for i in descendants if not i.is_folder)>100*1024*1024: raise HTTPException(413, 'ZIP ist auf 100 MB begrenzt.')
            output = BytesIO()
            def add_zip(z, item, prefix=''):
                path = prefix + item.name + ('/' if item.is_folder else '')
                if item.is_folder:
                    z.writestr(path, b'')
                    for child in db.query(PersonalCloudItem).filter_by(owner_id=user.id, parent_id=item.id).all(): add_zip(z, child, path)
                else:
                    if not re.fullmatch(r'[a-f0-9]{64}', item.storage_key or ''): raise HTTPException(409)
                    z.write(Path(uploads_dir)/'private-cloud'/str(user.id)/item.storage_key, path)
            with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
                for item in selected: add_zip(archive,item, str(item.id) + '_')
            return Response(output.getvalue(), media_type='application/zip', headers={'Content-Disposition':'attachment; filename="private-cloud.zip"','Cache-Control':'no-store'})
        target_id = data.get('target_id')
        if action in {'copy','move'}:
            if target_id is not None and (type(target_id) is not int or target_id<1): raise HTTPException(422)
            target = personal_cloud_folder(db,user,target_id,owner_only=True)
            if target and target.id in {i.id for i in descendants}: raise HTTPException(409, 'Ziel darf nicht im ausgewählten Ordner liegen.')
        if action == 'move':
            for item in selected: item.parent_id = target_id
            db.commit()
        elif action == 'delete':
            paths = [Path(uploads_dir)/'private-cloud'/str(user.id)/i.storage_key for i in descendants if not i.is_folder and re.fullmatch(r'[a-f0-9]{64}',i.storage_key or '')]
            db.query(PersonalCloudShare).filter(PersonalCloudShare.item_id.in_([i.id for i in descendants])).delete(synchronize_session=False)
            for item in reversed(descendants):
                db.query(PersonalCloudItem).filter_by(id=item.id, owner_id=user.id).delete(synchronize_session=False)
            db.commit()
            for path in paths: path.unlink(missing_ok=True)
        elif action == 'copy':
            directory = Path(uploads_dir)/'private-cloud'/str(user.id)
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            created = []
            def copy_item(item, parent):
                key = None
                if not item.is_folder:
                    if not re.fullmatch(r'[a-f0-9]{64}',item.storage_key or ''): raise HTTPException(409)
                    key=secrets.token_hex(32)
                    with (directory/item.storage_key).open('rb') as source, (directory/key).open('xb') as destination:
                        created.append(directory/key)
                        shutil.copyfileobj(source,destination)
                clone=PersonalCloudItem(owner_id=user.id,parent_id=parent,name=item.name,is_folder=item.is_folder,storage_key=key,size=item.size)
                db.add(clone);db.flush()
                if item.is_folder:
                    for child in db.query(PersonalCloudItem).filter_by(owner_id=user.id,parent_id=item.id).all(): copy_item(child,clone.id)
            try:
                for item in selected: copy_item(item,target_id)
                db.commit()
            except Exception:
                db.rollback()
                for path in created: path.unlink(missing_ok=True)
                raise
        return JSONResponse({'ok':True}, headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-cloud/create')
    def personal_cloud_create(name: str = Form(...), kind: str = Form(...), link: str = Form(''), parent_id: str = Form(''), db=Depends(get_db), user=Depends(account)):
        parent = int(parent_id) if parent_id.isdigit() else None
        personal_cloud_folder(db, user, parent, owner_only=True)
        if kind not in {'markdown','link','docx','xlsx','pptx'}: raise HTTPException(422)
        name = personal_cloud_name(name)
        suffix = {'markdown':'.md','link':'.url','docx':'.docx','xlsx':'.xlsx','pptx':'.pptx'}[kind]
        if not name.lower().endswith(suffix): name += suffix
        content = web_url(link, ('http','https')) if kind == 'link' else ''
        directory = Path(uploads_dir) / 'private-cloud' / str(user.id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = secrets.token_hex(32)
        path = directory / key
        try:
            if kind in {'docx','xlsx','pptx'}:
                from modules.cloud import create_valid_office_file
                create_valid_office_file(str(path), kind)
            else:
                with path.open('x', encoding='utf-8') as output: output.write(content)
            created = PersonalCloudItem(owner_id=user.id, parent_id=parent, name=name, is_folder=0, storage_key=key, size=path.stat().st_size)
            db.add(created)
            db.commit()
        except Exception:
            db.rollback()
            path.unlink(missing_ok=True)
            raise
        if kind in {'docx','xlsx','pptx'}:
            return RedirectResponse(f'/agency/private-cloud/office/{created.id}', status_code=303)
        return RedirectResponse('/agency/private-cloud?' + urlencode({'section':'private', **({'folder_id':parent} if parent else {})}), status_code=303)

    def private_office_item(db, item_id, owner_id):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.owner_id != owner_id or item.is_folder or not item.name.lower().endswith(('.docx','.xlsx','.pptx')) or not re.fullmatch(r'[a-f0-9]{64}', item.storage_key or ''):
            raise HTTPException(404)
        path = Path(uploads_dir) / 'private-cloud' / str(item.owner_id) / item.storage_key
        if not path.is_file(): raise HTTPException(404)
        return item, path

    def private_office_token(access, item_id):
        try:
            claims = jwt.decode(access, os.environ['SECRET_SALT'], algorithms=['HS256'], audience='private-office', issuer='sal-agency')
            if claims.get('item_id') != item_id or not isinstance(claims.get('owner_id'), int) or not isinstance(claims.get('key'), str): raise ValueError()
            return claims
        except (jwt.InvalidTokenError, KeyError, ValueError):
            raise HTTPException(403)

    @app.get('/agency/private-cloud/office/{item_id}')
    def private_office_editor(item_id: int, db=Depends(get_db), user=Depends(account)):
        from modules.cloud import JWT_SECRET
        item, path = private_office_item(db, item_id, user.id)
        ext = item.name.rsplit('.', 1)[-1].lower()
        key = f'sal_private_{item.id}_{path.stat().st_mtime_ns}'
        access = jwt.encode({'iss':'sal-agency','aud':'private-office','exp':int(time.time())+8*3600,'item_id':item.id,'owner_id':user.id,'key':key}, os.environ['SECRET_SALT'], algorithm='HS256')
        connector = os.getenv('SAL_OFFICE_CONNECTOR_URL', 'http://suite:8081').rstrip('/')
        query = urlencode({'access':access})
        back = '/agency/private-cloud?' + urlencode({'section':'private', **({'folder_id':item.parent_id} if item.parent_id else {})})
        config = {'documentType':{'docx':'word','xlsx':'cell','pptx':'slide'}[ext], 'width':'100%', 'height':'100%', 'document':{'fileType':ext,'key':key,'title':item.name,'url':f'{connector}/agency/private-office/raw/{item.id}?{query}','permissions':{'edit':True,'download':True,'print':True}}, 'editorConfig':{'mode':'edit','callbackUrl':f'{connector}/agency/private-office/callback/{item.id}?{query}','user':{'id':str(user.id),'name':user.username},'lang':'de','customization':{'goback':{'url':back,'text':'Zurück zur privaten Cloud','blank':False}}}}
        config['token'] = jwt.encode(config, JWT_SECRET, algorithm='HS256')
        config_json = json.dumps(config).replace('<', '\\u003c')
        return HTMLResponse(f'''<!doctype html><html><head><meta charset="utf-8"><title>{e(item.name)} · Euro-Office</title><script src="/ds-vpath/web-apps/apps/api/documents/api.js"></script><style>html,body{{height:100%;margin:0;font-family:sans-serif}}header{{height:42px;background:#0f172a;color:white;display:flex;align-items:center;padding:0 16px;gap:20px}}header a{{color:white}}#editor{{height:calc(100% - 42px)}}</style></head><body><header><a href="{e(back)}">← Private Cloud</a><span>{e(item.name)}</span></header><div id="editor"></div><script>const cfg={config_json};if(window.DocsAPI){{new DocsAPI.DocEditor('editor',cfg)}}else{{document.getElementById('editor').textContent='Euro-Office ist gerade nicht erreichbar.'}}</script></body></html>''', headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})

    @app.get('/agency/private-office/raw/{item_id}')
    def private_office_raw(item_id: int, access: str = '', db=Depends(get_db)):
        claims = private_office_token(access, item_id)
        _, path = private_office_item(db, item_id, claims['owner_id'])
        return FileResponse(path, headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-office/callback/{item_id}')
    def private_office_callback(item_id: int, request: Request, data: dict, access: str = '', db=Depends(get_db)):
        from modules.cloud import JWT_SECRET
        claims = private_office_token(access, item_id)
        scheme, _, token = request.headers.get('authorization', '').partition(' ')
        try:
            signed = jwt.decode(token if scheme.lower() == 'bearer' else '', JWT_SECRET, algorithms=['HS256'])
        except jwt.InvalidTokenError:
            return JSONResponse({'error':1}, status_code=403)
        payload = signed.get('payload', signed)
        if not isinstance(payload, dict) or any(payload.get(k) != data.get(k) for k in ('status','key','url')) or data.get('key') != claims['key']:
            return JSONResponse({'error':1}, status_code=403)
        if data.get('status') not in (2,6): return JSONResponse({'error':0})
        if not isinstance(data.get('url'), str): return JSONResponse({'error':1})
        try:
            item, path = private_office_item(db, item_id, claims['owner_id'])
            parts = urlsplit(data['url'])
            cache_path = parts.path.removeprefix('/ds-vpath')
            decoded = unquote(cache_path)
            if not decoded.startswith('/cache/files/') or '\\' in decoded or any(p in ('.','..') for p in decoded.split('/')): return JSONResponse({'error':1})
            source = urlunsplit(('http','eurooffice',cache_path,parts.query,''))
            temporary = None
            try:
                with build_opener(ProxyHandler({}), NoRedirect()).open(source, timeout=30) as response, tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                    temporary = output.name
                    total = 0
                    while True:
                        chunk = response.read(1024*1024)
                        if not chunk: break
                        total += len(chunk)
                        if total > 250*1024*1024: raise ValueError('Datei zu groß')
                        output.write(chunk)
                os.replace(temporary, path)
                item.size = total
                db.commit()
            finally:
                if temporary and os.path.exists(temporary): os.unlink(temporary)
        except (HTTPException, OSError, ValueError, URLError):
            db.rollback()
            return JSONResponse({'error':1})
        return JSONResponse({'error':0})

    def private_cloud_text_file(db, user, item_id, suffix, owner_only=False):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.is_folder or not item.name.lower().endswith(suffix) or not personal_cloud_access(db, user, item) or (owner_only and item.owner_id != user.id) or not re.fullmatch(r'[a-f0-9]{64}', item.storage_key or ''):
            raise HTTPException(404)
        path = Path(uploads_dir) / 'private-cloud' / str(item.owner_id) / item.storage_key
        if not path.is_file(): raise HTTPException(404)
        if path.stat().st_size > 1024 * 1024: raise HTTPException(413, 'Datei ist größer als 1 MB.')
        return item, path

    @app.get('/agency/private-cloud/markdown/{item_id}')
    def personal_cloud_markdown_read(item_id: int, db=Depends(get_db), user=Depends(account)):
        item, path = private_cloud_text_file(db, user, item_id, '.md', owner_only=True)
        try: content = path.read_text(encoding='utf-8')
        except UnicodeError: raise HTTPException(422, 'Datei ist kein UTF-8-Text.')
        return JSONResponse({'name':item.name,'content':content}, headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-cloud/markdown/{item_id}')
    def personal_cloud_markdown_save(item_id: int, content: str = Form(''), db=Depends(get_db), user=Depends(account)):
        item, path = private_cloud_text_file(db, user, item_id, '.md', owner_only=True)
        data = content.encode('utf-8')
        if len(data) > 1024 * 1024: raise HTTPException(413, 'Datei ist größer als 1 MB.')
        temporary = path.with_name(secrets.token_hex(32) + '.tmp')
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
            item.size = len(data)
            db.commit()
        finally:
            temporary.unlink(missing_ok=True)
        return JSONResponse({'ok':True}, headers={'Cache-Control':'no-store'})

    @app.get('/agency/private-cloud/link/{item_id}')
    def personal_cloud_link(item_id: int, db=Depends(get_db), user=Depends(account)):
        item, path = private_cloud_text_file(db, user, item_id, '.url')
        try: target = web_url(path.read_text(encoding='utf-8'), ('http','https'))
        except (UnicodeError, OSError): raise HTTPException(422, 'Ungültige Linkdatei.')
        return RedirectResponse(target, status_code=303, headers={'Referrer-Policy':'no-referrer'})

    @app.post('/agency/private-cloud/folder')
    def personal_cloud_create_folder(name: str = Form(...), parent_id: str = Form(''), db=Depends(get_db), user=Depends(account)):
        parent = int(parent_id) if parent_id.isdigit() else None
        personal_cloud_folder(db, user, parent, owner_only=True)
        db.add(PersonalCloudItem(owner_id=user.id, parent_id=parent, name=personal_cloud_name(name), is_folder=1))
        db.commit()
        return RedirectResponse('/agency/private-cloud?' + urlencode({'section':'private', **({'folder_id':parent} if parent else {})}), status_code=303)

    @app.post('/agency/private-cloud/upload')
    def personal_cloud_upload(file: UploadFile = File(...), parent_id: str = Form(''), db=Depends(get_db), user=Depends(account)):
        parent = int(parent_id) if parent_id.isdigit() else None
        personal_cloud_folder(db, user, parent, owner_only=True)
        name = personal_cloud_name((file.filename or '').replace('\\','/').rsplit('/',1)[-1])
        key = secrets.token_hex(32)
        directory = Path(uploads_dir) / 'private-cloud' / str(user.id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / key
        try:
            size = 0
            with path.open('xb') as destination:
                while True:
                    block = file.file.read(1024 * 1024)
                    if not block: break
                    size += len(block)
                    if size > 250 * 1024 * 1024: raise HTTPException(413, 'Datei ist größer als 250 MB.')
                    destination.write(block)
            db.add(PersonalCloudItem(owner_id=user.id, parent_id=parent, name=name, is_folder=0, storage_key=key, size=size))
            db.commit()
        except Exception:
            db.rollback()
            path.unlink(missing_ok=True)
            raise
        return RedirectResponse('/agency/private-cloud?' + urlencode({'section':'private', **({'folder_id':parent} if parent else {})}), status_code=303)

    @app.get('/agency/private-cloud/files/{item_id}')
    def personal_cloud_file(item_id: int, db=Depends(get_db), user=Depends(account)):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.is_folder or not personal_cloud_access(db, user, item) or not re.fullmatch(r'[a-f0-9]{64}', item.storage_key or ''):
            raise HTTPException(404)
        path = Path(uploads_dir) / 'private-cloud' / str(item.owner_id) / item.storage_key
        if not path.is_file(): raise HTTPException(404)
        return FileResponse(path, filename=item.name, media_type='application/octet-stream', headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

    @app.get('/agency/private-cloud/preview/{item_id}')
    def personal_cloud_preview(item_id: int, db=Depends(get_db), user=Depends(account)):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.is_folder or not personal_cloud_access(db, user, item) or not re.fullmatch(r'[a-f0-9]{64}', item.storage_key or ''):
            raise HTTPException(404)
        path = Path(uploads_dir) / 'private-cloud' / str(item.owner_id) / item.storage_key
        if not path.is_file(): raise HTTPException(404)
        suffix = Path(item.name).suffix.lower()
        content_type = 'application/pdf' if suffix == '.pdf' else AUDIO_TYPES.get(suffix) or IMAGE_TYPES.get(suffix)
        if not content_type: raise HTTPException(415, 'Für diesen Dateityp ist keine Vorschau verfügbar.')
        return FileResponse(path, media_type=content_type, headers={'Cache-Control':'private, no-store','Content-Disposition':'inline','X-Content-Type-Options':'nosniff'})

    @app.get('/agency/private-cloud/share/{item_id}')
    def personal_cloud_share_page(item_id: int, request: Request, db=Depends(get_db), user=Depends(account)):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.owner_id != user.id: raise HTTPException(404)
        users = db.query(User).filter(User.id != user.id).order_by(User.username).all()
        groups = db.execute(text('SELECT name FROM permission_groups ORDER BY name')).scalars().all()
        options = ''.join(f'<option value="u:{u.id}">Benutzer: {e(u.username)}</option>' for u in users)
        options += ''.join(f'<option value="g:{e(group)}">Gruppe: {e(group)}</option>' for group in groups)
        options += '<option value="public">Öffentlicher Link</option>'
        current = db.query(PersonalCloudShare).filter_by(item_id=item.id).all()
        rows = ''
        for share in current:
            recipient = db.get(User, share.recipient_id) if share.recipient_id else None
            value = ('Benutzer: ' + recipient.username) if recipient else ('Gruppe: ' + share.group_name if share.group_name else 'Öffentlicher Link')
            link = ''
            if share.token:
                address = os.getenv('SAL_PUBLIC_URL', '').strip().rstrip('/') + '/private-cloud/share/' + share.token
                link = f'<input readonly value="{e(address)}" aria-label="Öffentlicher Link">'
            rows += f'<li>{e(value)} {link}<form method="post" action="/agency/private-cloud/share/{item.id}/remove"><input type="hidden" name="share_id" value="{share.id}"><button>Freigabe entfernen</button></form></li>'
        body = f'''<p>Freigaben sind lesend. Bei Ordnern gilt die Freigabe auch für deren Inhalt.</p><form method="post" action="/agency/private-cloud/share/{item.id}"><label>Freigeben für<select name="target" required>{options}</select></label><button>Freigeben</button></form><h2>Bestehende Freigaben</h2><ul>{rows or '<li>Keine Freigaben vorhanden.</li>'}</ul><p><a href="/agency/private-cloud?section=sent">Zurück zu meinen Freigaben</a></p>'''
        return portal_page(db, user, 'home', 'Teilen · ' + item.name, body, '')

    @app.post('/agency/private-cloud/share/{item_id}')
    def personal_cloud_share_add(item_id: int, target: str = Form(...), db=Depends(get_db), user=Depends(account)):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.owner_id != user.id: raise HTTPException(404)
        share = PersonalCloudShare(item_id=item.id)
        if target == 'public':
            share.token = secrets.token_urlsafe(32)
        elif target.startswith('u:') and target[2:].isdigit():
            recipient = db.get(User, int(target[2:]))
            if not recipient or recipient.id == user.id: raise HTTPException(422, 'Benutzer nicht gefunden.')
            share.recipient_id = recipient.id
        elif target.startswith('g:'):
            group = target[2:]
            if not db.execute(text('SELECT 1 FROM permission_groups WHERE name=:name'), {'name':group}).first(): raise HTTPException(422, 'Gruppe nicht gefunden.')
            share.group_name = group
        else: raise HTTPException(422, 'Ungültiges Freigabeziel.')
        db.add(share)
        db.commit()
        return RedirectResponse(f'/agency/private-cloud/share/{item.id}', status_code=303)

    @app.post('/agency/private-cloud/share/{item_id}/remove')
    def personal_cloud_share_remove(item_id: int, share_id: int = Form(...), db=Depends(get_db), user=Depends(account)):
        item, share = db.get(PersonalCloudItem, item_id), db.get(PersonalCloudShare, share_id)
        if not item or item.owner_id != user.id or not share or share.item_id != item.id: raise HTTPException(404)
        db.delete(share)
        db.commit()
        return RedirectResponse(f'/agency/private-cloud/share/{item.id}', status_code=303)

    def personal_cloud_share_payload(db, user, item_id):
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.owner_id != user.id:
            raise HTTPException(404)
        users = [{'id': row.id, 'name': row.display_name or row.username} for row in db.query(User).filter(User.id != user.id).order_by(User.username)]
        groups = list(db.execute(text('SELECT name FROM permission_groups ORDER BY name')).scalars())
        public_url = os.getenv('SAL_PUBLIC_URL', '').strip().rstrip('/')
        shares = []
        for share in db.query(PersonalCloudShare).filter_by(item_id=item.id).order_by(PersonalCloudShare.id.desc()):
            recipient = db.get(User, share.recipient_id) if share.recipient_id else None
            kind = 'public' if share.token else ('group' if share.group_name else 'user')
            label = 'Öffentlicher Link' if share.token else ('Gruppe: ' + (share.group_name or '') if share.group_name else 'Benutzer: ' + (recipient.display_name or recipient.username if recipient else 'Unbekannt'))
            shares.append({'id':share.id, 'kind':kind, 'label':label, 'permission':share.permission or 'read', 'hide_download':bool(share.hide_download), 'url':(public_url + '/private-cloud/share/' + share.token) if share.token else ''})
        return {'item_id':item.id, 'item_name':item.name, 'users':users, 'groups':groups, 'shares':shares}

    @app.get('/agency/private-cloud/shares/{item_id}')
    def personal_cloud_shares(item_id: int, db=Depends(get_db), user=Depends(account)):
        return JSONResponse(personal_cloud_share_payload(db, user, item_id), headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-cloud/shares/{item_id}')
    def personal_cloud_share_ajax(item_id: int, target: str = Form(...), permission: str = Form('read'), hide_download: bool = Form(False), custom_code: str = Form(''), db=Depends(get_db), user=Depends(account)):
        if permission not in {'read', 'edit', 'upload'}:
            raise HTTPException(422, 'Ungültige Berechtigung.')
        item = db.get(PersonalCloudItem, item_id)
        if not item or item.owner_id != user.id: raise HTTPException(404)
        share = PersonalCloudShare(item_id=item.id, permission=permission, hide_download=1 if hide_download else 0)
        if target == 'public':
            token = custom_code.strip() or secrets.token_urlsafe(8)
            if not re.fullmatch(r'[A-Za-z0-9_-]{3,64}', token):
                raise HTTPException(422, 'Der Link-Code muss 3 bis 64 Zeichen enthalten (A–Z, 0–9, Bindestrich oder Unterstrich).')
            if db.query(PersonalCloudShare).filter_by(token=token).first():
                raise HTTPException(409, 'Dieser Link-Code ist bereits vergeben.')
            share.token = token
        elif target.startswith('u:') and target[2:].isdigit():
            recipient = db.get(User, int(target[2:]))
            if not recipient or recipient.id == user.id: raise HTTPException(422, 'Benutzer nicht gefunden.')
            share.recipient_id = recipient.id
        elif target.startswith('g:'):
            group = target[2:]
            if not db.execute(text('SELECT 1 FROM permission_groups WHERE name=:name'), {'name':group}).first(): raise HTTPException(422, 'Gruppe nicht gefunden.')
            share.group_name = group
        else:
            raise HTTPException(422, 'Ungültiges Freigabeziel.')
        db.add(share)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Diese Freigabe existiert bereits.')
        return JSONResponse(personal_cloud_share_payload(db, user, item.id), status_code=201, headers={'Cache-Control':'no-store'})

    @app.post('/agency/private-cloud/shares/{item_id}/{share_id}/remove')
    def personal_cloud_share_ajax_remove(item_id: int, share_id: int, db=Depends(get_db), user=Depends(account)):
        item, share = db.get(PersonalCloudItem, item_id), db.get(PersonalCloudShare, share_id)
        if not item or item.owner_id != user.id or not share or share.item_id != item.id: raise HTTPException(404)
        db.delete(share)
        db.commit()
        return JSONResponse(personal_cloud_share_payload(db, user, item.id), headers={'Cache-Control':'no-store'})

    @app.get('/private-cloud/share/{token}')
    def personal_cloud_public(token: str, item_id: int = None, db=Depends(get_db)):
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,64}', token): raise HTTPException(404)
        share = db.query(PersonalCloudShare).filter_by(token=token).first()
        root = db.get(PersonalCloudItem, share.item_id) if share else None
        item = db.get(PersonalCloudItem, item_id) if item_id else root
        if not root or not item: raise HTTPException(404)
        current, seen, contained = item, set(), False
        while current and current.id not in seen:
            seen.add(current.id)
            if current.id == root.id: contained = True; break
            current = db.get(PersonalCloudItem, current.parent_id) if current.parent_id else None
        if not contained: raise HTTPException(404)
        headers = {'Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'}
        if not item.is_folder:
            if not re.fullmatch(r'[a-f0-9]{64}', item.storage_key or ''): raise HTTPException(404)
            path = Path(uploads_dir) / 'private-cloud' / str(item.owner_id) / item.storage_key
            if not path.is_file(): raise HTTPException(404)
            if share.hide_download:
                headers['Content-Disposition'] = 'inline'
                return FileResponse(path, media_type='application/octet-stream', headers=headers)
            return FileResponse(path, filename=item.name, media_type='application/octet-stream', headers=headers)
        children = db.query(PersonalCloudItem).filter_by(parent_id=item.id).order_by(PersonalCloudItem.is_folder.desc(), PersonalCloudItem.name).all()
        rows = ''.join(f'<li><a href="?item_id={child.id}">{"📁" if child.is_folder else "📄"} {e(child.name)}</a></li>' for child in children)
        return HTMLResponse(f'<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{e(item.name)}</title><body><h1>{e(item.name)}</h1><ul>{rows or "<li>Ordner ist leer.</li>"}</ul></body></html>', headers=headers)

    @app.get('/agency/calendar/users')
    def calendar_users(db=Depends(get_db), user=Depends(account)):
        users = db.query(User).filter(User.id != user.id).order_by(User.username).all()
        return JSONResponse([{'id': row.id, 'name': row.username} for row in users], headers={'Cache-Control':'no-store'})

    @app.get('/calendar/public')
    def public_calendar(token: str = '', title: str = 'Kalender'):
        if not re.fullmatch(r'[A-Za-z0-9_-]{20,200}', token):
            raise HTTPException(404)
        return HTMLResponse(f'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title[:120])}</title><style>body{{font:15px system-ui;color:#1e293b;margin:0;padding:18px}}.head{{display:flex;gap:8px;align-items:center;flex-wrap:wrap}}h1{{font-size:22px;margin-right:auto}}button{{border:0;border-radius:6px;padding:8px 12px;cursor:pointer}}.grid{{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));border-top:1px solid #dbe3ec;border-left:1px solid #dbe3ec}}.cell{{min-height:80px;padding:7px;border-right:1px solid #dbe3ec;border-bottom:1px solid #dbe3ec;overflow-wrap:anywhere}}.weekday{{min-height:auto;background:#eef2f7;text-align:center;font-weight:bold}}.muted{{background:#f8fafc;color:#94a3b8}}.event{{display:block;font-size:12px;background:#dbeafe;color:#1e40af;border-radius:4px;padding:4px;margin-top:4px}}@media(max-width:600px){{.cell{{min-height:55px;padding:3px}}}}</style></head><body><div class="head"><h1>{e(title[:120] or 'Kalender')}</h1><button id="prev" aria-label="Vorheriger Monat">‹</button><strong id="month"></strong><button id="next" aria-label="Nächster Monat">›</button></div><p id="status" role="status">Kalender wird geladen …</p><div class="grid" id="grid" data-token="{e(token)}"></div><script src="/calendar/public.js" defer></script></body></html>''', headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors *"})

    @app.get('/calendar/public.js')
    def public_calendar_script():
        return FileResponse(Path(__file__).with_name('calendar_public.js'), media_type='application/javascript', headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})
