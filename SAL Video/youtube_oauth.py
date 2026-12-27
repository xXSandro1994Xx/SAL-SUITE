"""YouTube OAuth helpers for SAL Videos."""
import base64
import hashlib
import hmac
import os
import secrets
import time
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse, JSONResponse


def cipher():
    key = hashlib.sha256(('sal-video-youtube:' + os.environ['SAL_VIDEO_SESSION_SECRET']).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _fetch_configured_video_domain() -> str:
    """Liest die konfigurierte Video-Hauptdomain aus /api/platform-domains der SAL Suite (falls erreichbar)."""
    candidates = []
    suite = os.environ.get('SAL_SUITE_URL', '').strip().rstrip('/')
    if suite:
        candidates.append(suite + '/api/platform-domains')
    candidates.append('http://app:8000/api/platform-domains')
    for endpoint in candidates:
        try:
            with httpx.Client(timeout=1.5, trust_env=False, follow_redirects=False) as client:
                r = client.get(endpoint)
                if r.status_code != 200:
                    continue
                data = r.json()
                if isinstance(data, dict):
                    raw = str(data.get('video') or '').strip().rstrip('/')
                    p = urlsplit(raw)
                    if p.scheme == 'https' and p.hostname and not p.username and not p.password:
                        return f'{p.scheme}://{p.netloc}'
        except Exception:
            continue
    return ''


def resolve_youtube_callback(request: Request, db, prefix: str) -> str:
    """Bestimmt die aktive YouTube-OAuth-Weiterleitungs-URI passend zur konfigurierten Hauptdomain."""
    try:
        custom = db.execute("SELECT value FROM video_settings WHERE key='youtube_redirect_uri'").fetchone()
    except Exception:
        custom = None
    if custom and str(custom['value'] or '').strip():
        return str(custom['value']).strip()

    host = (request.headers.get('host') or '').strip()
    proto = (request.headers.get('x-forwarded-proto') or request.url.scheme or 'https').split(',')[0].strip().lower()
    valid_host = proto in {'http', 'https'} and bool(re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]{1,5})?', host))

    if request.headers.get('x-sal-direct-alias') == 'video' and valid_host:
        return f'{proto}://{host}/youtube/oauth/callback'

    env_uri = os.environ.get('SAL_YOUTUBE_REDIRECT_URI', '').strip()
    if env_uri:
        return env_uri

    primary_video_origin = _fetch_configured_video_domain()
    if primary_video_origin:
        return f'{primary_video_origin}/youtube/oauth/callback'

    if valid_host:
        return f'{proto}://{host}{prefix}/youtube/oauth/callback'
    return (os.environ.get('SAL_SUITE_URL', '').strip().rstrip('/') or 'https://sal-suite') + '/SALVideos/youtube/oauth/callback'


def _return_url_for_request(request: Request, prefix: str, next_target: str) -> str:
    rel = '/studio/live' if next_target == 'live' else '/studio?tab=channel'
    host = (request.headers.get('host') or '').strip()
    proto = (request.headers.get('x-forwarded-proto') or request.url.scheme or 'https').split(',')[0].strip().lower()
    valid_host = proto in {'http', 'https'} and bool(re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]{1,5})?', host))
    if request.headers.get('x-sal-direct-alias') == 'video' and valid_host:
        return f'{proto}://{host}{rel}'
    if valid_host:
        return f'{proto}://{host}{prefix}{rel}'
    return prefix + rel


def _ensure_oauth_state_table(db) -> None:
    db.execute(
        '''CREATE TABLE IF NOT EXISTS youtube_oauth_states (
            state TEXT PRIMARY KEY,
            verifier TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            redirect_uri TEXT NOT NULL,
            return_url TEXT NOT NULL,
            next_target TEXT NOT NULL DEFAULT 'channel',
            created INTEGER NOT NULL
        )'''
    )


def install_youtube(app, database, current, active_channel, require_channel_role, prefix):
    def configuration(db):
        data = {r['key']: r['value'] for r in db.execute("SELECT key,value FROM video_settings WHERE key IN ('youtube_client_id','youtube_client_secret')")}
        if not data.get('youtube_client_id') or not data.get('youtube_client_secret'):
            raise HTTPException(503, 'YouTube ist noch nicht im Admin CP konfiguriert.')
        try:
            return data['youtube_client_id'], cipher().decrypt(data['youtube_client_secret'].encode()).decode()
        except (InvalidToken, ValueError):
            raise HTTPException(503, 'YouTube-Zugangsdaten muessen erneut gespeichert werden.')

    def owner(request):
        user = current(request)
        if not user:
            raise HTTPException(401, 'Bitte anmelden.')
        channel = active_channel(request, user)
        require_channel_role(channel, {'owner', 'admin'})
        return user, channel

    @app.get('/youtube/oauth/start')
    def start(request: Request, next: str = ''):
        user, channel = owner(request)
        next_target = 'live' if next == 'live' else 'channel'
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        now = int(time.time())
        with database() as db:
            client_id, _ = configuration(db)
            callback = resolve_youtube_callback(request, db, prefix)
            return_url = _return_url_for_request(request, prefix, next_target)
            _ensure_oauth_state_table(db)
            db.execute('DELETE FROM youtube_oauth_states WHERE created < ?', (now - 900,))
            db.execute(
                'INSERT INTO youtube_oauth_states(state,verifier,channel_id,user_id,redirect_uri,return_url,next_target,created) VALUES (?,?,?,?,?,?,?,?)',
                (state, verifier, int(channel['id']), int(user['id']), callback, return_url, next_target, now),
            )
        request.session['youtube_oauth'] = {
            'state': state,
            'verifier': verifier,
            'channel_id': int(channel['id']),
            'user_id': int(user['id']),
            'redirect_uri': callback,
            'return_url': return_url,
            'created': now,
            'next': next_target,
        }
        params = {'client_id': client_id, 'redirect_uri': callback, 'response_type': 'code', 'scope': 'https://www.googleapis.com/auth/youtube https://www.googleapis.com/auth/youtube.upload', 'access_type': 'offline', 'prompt': 'consent', 'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256'}
        return RedirectResponse('https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(params), status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.get('/youtube/oauth/callback')
    def finish(request: Request, code: str = '', state: str = '', error: str = ''):
        sess_saved = request.session.pop('youtube_oauth', None)
        user = current(request)
        saved = None
        with database() as db:
            _ensure_oauth_state_table(db)
            if state:
                row = db.execute('SELECT * FROM youtube_oauth_states WHERE state=?', (state,)).fetchone()
                if row:
                    db.execute('DELETE FROM youtube_oauth_states WHERE state=?', (state,))
                    saved = dict(row)
        if not saved and sess_saved and state and hmac.compare_digest(str(sess_saved.get('state', '')), state):
            saved = sess_saved

        if not saved or not state or not hmac.compare_digest(str(saved.get('state', '')), state) or time.time() - int(saved.get('created', 0)) > 600:
            raise HTTPException(400, 'Die Anmeldung ist abgelaufen. Bitte erneut versuchen.')
        if user and int(saved.get('user_id', 0)) != int(user['id']):
            raise HTTPException(400, 'Die Anmeldung ist abgelaufen. Bitte erneut versuchen.')
        if error or not code:
            raise HTTPException(400, 'Google-Anmeldung abgebrochen oder fehlgeschlagen.')

        channel_id = int(saved['channel_id'])
        with database() as db:
            client_id, client_secret = configuration(db)
            callback = str(saved.get('redirect_uri') or '') or resolve_youtube_callback(request, db, prefix)
        try:
            with httpx.Client(timeout=30, trust_env=False) as client:
                token_result = client.post('https://oauth2.googleapis.com/token', data={'code': code, 'client_id': client_id, 'client_secret': client_secret, 'redirect_uri': callback, 'grant_type': 'authorization_code', 'code_verifier': saved['verifier']})
                token_result.raise_for_status()
                token = token_result.json()
                if not token.get('refresh_token') or not token.get('access_token'):
                    raise HTTPException(400, 'Google hat keine dauerhafte Berechtigung erteilt.')
                response = client.get('https://www.googleapis.com/youtube/v3/channels', params={'part': 'snippet', 'mine': 'true'}, headers={'Authorization': 'Bearer ' + token['access_token']})
                response.raise_for_status()
                items = response.json().get('items', [])
                if len(items) != 1:
                    raise HTTPException(400, 'Bitte ein Google-Konto mit genau einem ausgewaehlten YouTube-Kanal verwenden.')
                entry = items[0]
        except (httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(502, 'YouTube-Verknuepfung fehlgeschlagen. Bitte erneut versuchen.')
        with database() as db:
            db.execute('CREATE TABLE IF NOT EXISTS youtube_channel_connections (channel_id INTEGER PRIMARY KEY, youtube_channel_id TEXT NOT NULL, youtube_title TEXT NOT NULL, refresh_token TEXT NOT NULL)')
            db.execute('INSERT INTO youtube_channel_connections(channel_id,youtube_channel_id,youtube_title,refresh_token) VALUES (?,?,?,?) ON CONFLICT(channel_id) DO UPDATE SET youtube_channel_id=excluded.youtube_channel_id,youtube_title=excluded.youtube_title,refresh_token=excluded.refresh_token', (channel_id, entry['id'], entry.get('snippet', {}).get('title', ''), cipher().encrypt(token['refresh_token'].encode()).decode()))
        next_target = saved.get('next_target') or saved.get('next') or 'channel'
        redirect_dest = str(saved.get('return_url') or '').strip() or _return_url_for_request(request, prefix, next_target)
        return RedirectResponse(redirect_dest, status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.post('/youtube/disconnect')
    def disconnect(request: Request):
        _, channel = owner(request)
        with database() as db:
            db.execute('DELETE FROM youtube_channel_connections WHERE channel_id=?', (channel['id'],))
        return RedirectResponse(prefix + '/studio?tab=channel', status_code=303)

    def run_upload(job_id, video, connection, client_id, client_secret, root):
        def finish(status, message, youtube_id=''):
            with database() as db:
                db.execute('UPDATE youtube_export_jobs SET status=?,message=?,youtube_id=? WHERE id=?', (status, message, youtube_id, job_id))
        transfer_started = False
        try:
            refresh = cipher().decrypt(connection['refresh_token'].encode()).decode()
            with httpx.Client(timeout=httpx.Timeout(60, write=300, read=300), trust_env=False, follow_redirects=False) as client:
                token = client.post('https://oauth2.googleapis.com/token', data={'client_id':client_id, 'client_secret':client_secret, 'refresh_token':refresh, 'grant_type':'refresh_token'})
                token.raise_for_status()
                access = token.json()['access_token']
                try:
                    tags = json.loads(video['tags'] or '[]')
                    if not isinstance(tags, list): tags = []
                except (ValueError, TypeError):
                    tags = []
                metadata = {'snippet': {'title':video['title'], 'description':video['description'], 'tags':tags}, 'status': {'privacyStatus':'private'}}
                path = root / 'videos' / video['filename']
                size = path.stat().st_size
                mime = 'video/webm' if path.suffix.lower() == '.webm' else 'video/mp4'
                init = client.post('https://www.googleapis.com/upload/youtube/v3/videos', params={'uploadType':'resumable','part':'snippet,status'}, headers={'Authorization':'Bearer '+access,'X-Upload-Content-Length':str(size),'X-Upload-Content-Type':mime}, json=metadata)
                init.raise_for_status()
                location = init.headers['location']
                from urllib.parse import urlsplit
                parsed = urlsplit(location)
                if parsed.scheme != 'https' or parsed.hostname not in {'www.googleapis.com','youtube.googleapis.com'}:
                    raise ValueError('ungueltiges Upload-Ziel')
                with path.open('rb') as media:
                    transfer_started = True
                    result = client.put(location, headers={'Content-Type':mime,'Content-Length':str(size)}, content=iter(lambda: media.read(1024*1024), b''))
                result.raise_for_status()
                item = result.json()
                if not re.fullmatch(r'[A-Za-z0-9_-]{11}', item.get('id', '')):
                    raise ValueError('ungueltige YouTube-ID')
                youtube_id = item['id']
                with database() as db:
                    db.execute('UPDATE youtube_export_jobs SET status=?,message=?,youtube_id=? WHERE id=?', ('completed','Privat zu YouTube hochgeladen.',youtube_id,job_id))
        except Exception:
            # A network failure after transfer may mean YouTube accepted the video.
            # Keep the job locked until a human checks YouTube Studio.
            if transfer_started:
                finish('uncertain', 'Upload nicht eindeutig bestaetigt. Bitte YouTube Studio pruefen, bevor erneut hochgeladen wird.')
            else:
                finish('failed', 'Upload konnte nicht gestartet werden. Bitte YouTube-Kanal erneut verbinden und Berechtigungen pruefen.')

    @app.post('/youtube/videos/{video_id}/upload')
    def upload_video(request: Request, video_id: str):
        user, channel = owner(request)
        if not re.fullmatch(r'[a-f0-9]{32}', video_id):
            raise HTTPException(404)
        with database() as db:
            db.execute('BEGIN IMMEDIATE')
            connection = db.execute('SELECT * FROM youtube_channel_connections WHERE channel_id=?', (channel['id'],)).fetchone()
            if not connection:
                raise HTTPException(409, 'Bitte zuerst einen YouTube-Kanal verknuepfen.')
            video = db.execute('SELECT * FROM videos WHERE id=? AND channel_id=?', (video_id,channel['id'])).fetchone()
            if not video:
                raise HTTPException(404)
            if video['cloud_item_id']:
                raise HTTPException(409, 'Cloud-Videos werden fuer den Export noch nicht unterstuetzt.')
            if video['youtube_id']:
                raise HTTPException(409, 'Dieses Video ist bereits mit YouTube verknuepft.')
            if not re.fullmatch(re.escape(video_id) + r'\.(?:mp4|webm)', video['filename']):
                raise HTTPException(409, 'Lokale Videodatei nicht verfuegbar.')
            root = Path(db.execute('PRAGMA database_list').fetchone()[2]).parent
            if not (root / 'videos' / video['filename']).is_file():
                raise HTTPException(404, 'Lokale Videodatei nicht gefunden.')
            if db.execute("SELECT 1 FROM youtube_export_jobs WHERE channel_id=? AND video_id=? AND status IN ('queued','running','completed','uncertain')", (channel['id'],video_id)).fetchone():
                raise HTTPException(409, 'Ein Upload existiert bereits oder muss zuerst in YouTube Studio geprueft werden.')
            client_id, client_secret = configuration(db)
            job_id = secrets.token_hex(16)
            db.execute("INSERT INTO youtube_export_jobs(id,channel_id,user_id,video_id,status,message) VALUES (?,?,?,?,'running','Upload laeuft')", (job_id,channel['id'],user['id'],video_id))
        threading.Thread(target=run_upload,args=(job_id,dict(video),dict(connection),client_id,client_secret,root),daemon=True).start()
        return JSONResponse({'id':job_id}, status_code=202)

    @app.get('/youtube/uploads/{job_id}')
    def upload_status(request: Request, job_id: str):
        _, channel = owner(request)
        if not re.fullmatch(r'[a-f0-9]{32}',job_id):
            raise HTTPException(404)
        with database() as db:
            row = db.execute('SELECT status,message,youtube_id FROM youtube_export_jobs WHERE id=? AND channel_id=?', (job_id,channel['id'])).fetchone()
        if not row:
            raise HTTPException(404)
        return JSONResponse(dict(row), headers={'Cache-Control':'no-store'})
