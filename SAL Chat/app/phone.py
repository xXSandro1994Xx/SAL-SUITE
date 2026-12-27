"""PBX account management & Click-to-Dial. Only administrator-approved HTTPS origins are reachable."""
import json
import os
import re
import uuid
from urllib.parse import urlsplit
import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from .db import get_db


class Account(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    url: str = Field(max_length=500)
    key: str = Field(default='', max_length=128)


class Agent(BaseModel):
    queue_id: int = Field(gt=0)
    status: str = Field(pattern=r"^(available|paused)$")


class Take(BaseModel):
    channel: str = Field(pattern=r"^(?:PJ)?SIP/[A-Za-z0-9._-]+$", max_length=120)


class CallRequest(BaseModel):
    number: str = Field(min_length=1, max_length=64)
    caller_name: str = Field(default='', max_length=120)


class HangupRequest(BaseModel):
    call_id: str = Field(default='', max_length=120)
    channel: str = Field(default='', max_length=120)


def _allowed_origins():
    raw = os.getenv('SAL_PBX_ALLOWED_ORIGINS', '').strip()
    return {x.strip().strip('"\'').rstrip('/') for x in raw.split(',') if x.strip().strip('"\'')}


def origin(value):
    value = value.strip().rstrip('/')
    try:
        u = urlsplit(value)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
            raise ValueError()
        _ = u.port
    except ValueError:
        raise HTTPException(400, 'HTTPS-Adresse ohne Pfad erforderlich (z. B. https://example.local).')
    allowed = _allowed_origins()
    if not allowed:
        raise HTTPException(
            503,
            'SAL_PBX_ALLOWED_ORIGINS ist serverseitig nicht konfiguriert. Bitte in der .env als KEY=VALUE setzen.',
        )
    if value not in allowed:
        raise HTTPException(400, 'PBX-Adresse ist nicht serverseitig in SAL_PBX_ALLOWED_ORIGINS freigegeben.')
    return value


def cipher():
    raw_key = os.getenv('SAL_PBX_FERNET_KEY', '').strip().strip('"\'')
    if not raw_key:
        raise HTTPException(
            503,
            'SAL_PBX_FERNET_KEY fehlt in der Server-Konfiguration. Bitte in der .env als SAL_PBX_FERNET_KEY=... setzen.',
        )
    try:
        return Fernet(raw_key.encode())
    except ValueError:
        raise HTTPException(
            503,
            'SAL_PBX_FERNET_KEY ist ungültig. Bitte gültigen Base64-Fernet-Schlüssel im KEY=VALUE-Format setzen.',
        )


def _remote_raw(url, key, endpoint, form=None):
    url = origin(url)
    req_headers = {
        'Authorization': 'Bearer ' + key,
        'Origin': url,
        'Referer': url + '/',
        'Accept': 'application/json',
    }
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
        with client.stream(
            'POST' if form is not None else 'GET',
            url + '/chat-api/v1/' + endpoint,
            headers=req_headers,
            data=form,
        ) as r:
            status = r.status_code
            data = bytearray()
            for chunk in r.iter_bytes():
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise HTTPException(502, 'PBX-Antwort zu groß.')
    parsed = None
    if data:
        try:
            obj = json.loads(data)
            if isinstance(obj, dict):
                parsed = obj
        except ValueError:
            parsed = None
    return status, parsed


def remote(url, key, endpoint, form=None):
    try:
        status, result = _remote_raw(url, key, endpoint, form=form)
        if status in (403, 409):
            raise HTTPException(status, 'PBX verweigert die Aktion oder der Anruf ist nicht mehr verfügbar.')
        if status != 200:
            raise HTTPException(502, f'PBX-Anmeldung oder Anfrage fehlgeschlagen (HTTP {status}).')
        if result is None:
            raise ValueError('Ungültige JSON-Antwort')
        return result
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'PBX nicht erreichbar oder ungültige Antwort.')


def sanitize_phone_number(raw: str) -> str:
    cleaned = re.sub(r'[^+0-9*#]', '', raw or '')
    if '+' in cleaned:
        leading_plus = cleaned.startswith('+')
        cleaned = ('+' if leading_plus else '') + cleaned.replace('+', '')
    return cleaned


def build_phone_router(require_auth):
    r = APIRouter(prefix='/api/phone', tags=['phone'])

    def owned(db, me, id):
        row = db.fetch_one('SELECT * FROM chat_phone_accounts WHERE id=%s AND owner_id=%s', (id, me['id']))
        if not row:
            raise HTTPException(404, 'Telefonkonto nicht gefunden.')
        return row

    def secret(row):
        try:
            return cipher().decrypt(row['secret'].encode()).decode()
        except InvalidToken:
            raise HTTPException(
                503,
                'Telefonkonto kann nicht entschlüsselt werden. Prüfe, ob SAL_PBX_FERNET_KEY unverändert ist.',
            )

    @r.get('/accounts')
    def accounts(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            return {
                'accounts': db.fetch_all(
                    'SELECT id,label,url FROM chat_phone_accounts WHERE owner_id=%s ORDER BY label',
                    (me['id'],),
                )
            }

    def save(p, request, id=None, test=False):
        with get_db() as db:
            me = require_auth(request, db)
            old = owned(db, me, id) if id else None
        url = origin(p.url)
        key = p.key.strip() or (secret(old) if old and old['url'] == url else '')
        if not 40 <= len(key) <= 128:
            raise HTTPException(400, 'API-Schlüssel erforderlich (40–128 Zeichen).')
        result = remote(url, key, 'session')
        if result.get('version') != 1:
            raise HTTPException(502, 'Nicht unterstützte PBX-API.')
        if test:
            return result
        encrypted = cipher().encrypt(key.encode()).decode()
        with get_db() as db:
            current = require_auth(request, db)
            if current['id'] != me['id']:
                raise HTTPException(409, 'Profil geändert.')
            if id:
                owned(db, current, id)
                db.execute(
                    'UPDATE chat_phone_accounts SET label=%s,url=%s,secret=%s WHERE id=%s AND owner_id=%s',
                    (p.label, url, encrypted, id, me['id']),
                )
            else:
                id = uuid.uuid4().hex
                db.execute(
                    'INSERT INTO chat_phone_accounts(id,owner_id,label,url,secret) VALUES(%s,%s,%s,%s,%s)',
                    (id, me['id'], p.label, url, encrypted),
                )
        return {'id': id}

    @r.post('/test')
    def test(p: Account, request: Request, id: str = ''):
        return save(p, request, id or None, True)

    @r.post('/accounts')
    def create(p: Account, request: Request):
        return save(p, request)

    @r.put('/accounts/{id}')
    def update(id: str, p: Account, request: Request):
        return save(p, request, id)

    @r.delete('/accounts/{id}')
    def delete(id: str, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            owned(db, me, id)
            db.execute('DELETE FROM chat_phone_accounts WHERE id=%s AND owner_id=%s', (id, me['id']))
        return {'ok': True}

    @r.get('/accounts/{id}/history')
    def history(id: str, request: Request):
        with get_db() as db:
            row = owned(db, require_auth(request, db), id)
        return remote(row['url'], secret(row), 'history')

    @r.get('/accounts/{id}/queues')
    def queues(id: str, request: Request):
        with get_db() as db:
            row = owned(db, require_auth(request, db), id)
        return remote(row['url'], secret(row), 'queues')

    @r.get('/accounts/{id}/session')
    def session(id: str, request: Request):
        with get_db() as db:
            row = owned(db, require_auth(request, db), id)
        return remote(row['url'], secret(row), 'session')

    @r.post('/accounts/{id}/take')
    def take(id: str, p: Take, request: Request):
        with get_db() as db:
            row = owned(db, require_auth(request, db), id)
        return remote(row['url'], secret(row), 'take', {'channel': p.channel})

    @r.post('/accounts/{id}/agent')
    def agent(id: str, p: Agent, request: Request):
        with get_db() as db:
            row = owned(db, require_auth(request, db), id)
        return remote(row['url'], secret(row), 'agent', p.model_dump())

    @r.post('/accounts/{account_id}/call')
    def call(account_id: str, p: CallRequest, request: Request):
        clean_number = sanitize_phone_number(p.number)
        if len(clean_number) < 2:
            raise HTTPException(400, 'Bitte eine gültige Rufnummer eingeben (Ziffern, +, *, #).')
        tel_uri = f'tel:{clean_number}'
        with get_db() as db:
            row = owned(db, require_auth(request, db), account_id)
        key = secret(row)
        extension = ''
        try:
            sess = remote(row['url'], key, 'session')
            extension = str(sess.get('extension') or '').strip()
        except HTTPException:
            extension = ''

        payload = {
            'number': clean_number,
            'destination': clean_number,
            'extension': extension,
        }
        if p.caller_name.strip():
            payload['caller_name'] = p.caller_name.strip()

        last_error = 'PBX Click-to-Dial Endpunkt ist auf dem Telefonserver noch nicht eingerichtet.'
        for endpoint in ('call', 'originate', 'dial'):
            try:
                status, result = _remote_raw(row['url'], key, endpoint, form=payload)
            except HTTPException as exc:
                return {
                    'ok': False,
                    'error': exc.detail,
                    'number': clean_number,
                    'extension': extension,
                    'tel_uri': tel_uri,
                }
            except httpx.HTTPError:
                return {
                    'ok': False,
                    'error': 'PBX ist aktuell nicht erreichbar. Du kannst direkt über dein Handy anrufen.',
                    'number': clean_number,
                    'extension': extension,
                    'tel_uri': tel_uri,
                }
            if status in (200, 201, 202):
                res = result or {}
                return {
                    'ok': True,
                    'call_id': str(res.get('call_id') or res.get('id') or res.get('channel') or ''),
                    'channel': str(res.get('channel') or ''),
                    'number': clean_number,
                    'extension': str(res.get('extension') or extension),
                    'tel_uri': tel_uri,
                    'message': str(res.get('message') or 'Anruf wird über die PBX aufgebaut …'),
                }
            if status in (404, 405, 501):
                continue
            detail = (result or {}).get('detail') or (result or {}).get('error') or f'PBX meldete HTTP {status}.'
            last_error = str(detail)
            break

        return {
            'ok': False,
            'error': last_error,
            'number': clean_number,
            'extension': extension,
            'tel_uri': tel_uri,
        }

    @r.post('/accounts/{account_id}/hangup')
    def hangup(account_id: str, p: HangupRequest, request: Request):
        with get_db() as db:
            row = owned(db, require_auth(request, db), account_id)
        key = secret(row)
        payload = {}
        if p.call_id.strip():
            payload['call_id'] = p.call_id.strip()
        if p.channel.strip():
            payload['channel'] = p.channel.strip()
        try:
            status, result = _remote_raw(row['url'], key, 'hangup', form=payload)
        except HTTPException as exc:
            return {'ok': False, 'error': exc.detail}
        except httpx.HTTPError:
            return {'ok': False, 'error': 'PBX zum Auflegen nicht erreichbar.'}
        if status in (200, 202, 204):
            return {'ok': True, **(result or {})}
        if status in (404, 405, 501):
            return {'ok': False, 'error': 'Auflegen wird vom PBX-Endpunkt nicht unterstützt (bitte am Telefon auflegen).'}
        detail = (result or {}).get('detail') or (result or {}).get('error') or f'Auflegen fehlgeschlagen (HTTP {status}).'
        return {'ok': False, 'error': str(detail)}

    return r
