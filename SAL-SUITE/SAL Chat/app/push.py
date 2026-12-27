"""Optional FCM delivery; no message content or identifiers in payload."""
import hashlib
import logging
import os
import re
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from .db import get_db, utc_now_iso

log = logging.getLogger(__name__)
SCHEMA = '''CREATE TABLE IF NOT EXISTS sal_push_devices (
    registration TEXT PRIMARY KEY,
    session_token CHAR(64) NOT NULL REFERENCES sessions(token) ON DELETE CASCADE
)'''

def enabled():
    return bool(os.environ.get('GOOGLE_APPLICATION_CREDENTIALS'))

class Registration(BaseModel):
    token: str

def router(require_auth):
    r = APIRouter()
    @r.post('/api/push/register')
    def register(payload: Registration, request: Request):
        if not enabled():
            raise HTTPException(503, 'Push nicht konfiguriert')
        if not re.fullmatch(r'[A-Za-z0-9_:\-]{20,4096}', payload.token):
            raise HTTPException(400, 'Ungültiges Push-Token')
        with get_db() as db:
            require_auth(request, db)
            digest = hashlib.sha256(request.cookies['sal_chat'].encode()).hexdigest()
            db.execute('INSERT INTO sal_push_devices(registration,session_token) VALUES (%s,%s) ON CONFLICT(registration) DO UPDATE SET session_token=excluded.session_token', (payload.token,digest))
        return {'ok': True}
    return r

def deliver(targets):
    if not enabled() or not targets:
        return
    try:
        import firebase_admin
        from firebase_admin import messaging
        try:
            app = firebase_admin.get_app()
        except ValueError:
            try:
                app = firebase_admin.initialize_app()
            except ValueError:
                app = firebase_admin.get_app()
        with get_db() as db:
            marks = ','.join(['%s'] * len(targets))
            rows = db.fetch_all(f'''SELECT DISTINCT p.registration FROM sal_push_devices p
                JOIN sessions s ON s.token=p.session_token
                JOIN accounts a ON a.id=s.account_id
                WHERE s.expires > %s AND a.notify AND s.account_id IN ({marks})''', (utc_now_iso(), *targets))
        for row in rows:
            token = row['registration']
            try:
                messaging.send(messaging.Message(token=token, data={'event':'new_message'}, android=messaging.AndroidConfig(priority='high', ttl=__import__('datetime').timedelta(minutes=5), collapse_key='sal_chat')), app=app)
            except messaging.UnregisteredError:
                with get_db() as db:
                    db.execute('DELETE FROM sal_push_devices WHERE registration=%s', (token,))
            except Exception as exc:
                log.warning('FCM delivery failed: %s', type(exc).__name__)
    except Exception as exc:
        log.warning('FCM unavailable: %s', type(exc).__name__)
