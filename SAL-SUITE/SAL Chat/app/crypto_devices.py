"""Preparatory device registry; not a message encryption protocol."""
import base64
import re
import secrets, time, hashlib, hmac
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from .db import get_db, utc_now_iso

SCHEMA = '''CREATE TABLE IF NOT EXISTS sal_crypto_devices (
 account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 device_id TEXT NOT NULL, public_key TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(account_id, device_id))'''

PAIR_SCHEMA = "CREATE TABLE IF NOT EXISTS sal_crypto_pair (account_id BIGINT NOT NULL, target TEXT NOT NULL, public_key TEXT NOT NULL, ticket TEXT PRIMARY KEY, expires BIGINT NOT NULL, approver TEXT, proof TEXT, approved INTEGER NOT NULL DEFAULT 0, packet TEXT)"

class SyncPacket(BaseModel):
    source: str
    target: str
    iv: str
    ciphertext: str

SYNC_SCHEMA = "CREATE TABLE IF NOT EXISTS sal_crypto_sync (account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, source TEXT NOT NULL, target TEXT NOT NULL, iv TEXT NOT NULL, ciphertext TEXT NOT NULL, expires BIGINT NOT NULL, PRIMARY KEY(account_id,source,target))"

class PairApproval(BaseModel):
    ticket: str
    approver: str
    proof: str
    packet: str = ""

class PairChallenge(BaseModel):
    ticket: str
    approver: str

class Device(BaseModel):
    account_id: int
    device_id: str
    public_key: str

REVOKED_SCHEMA = "CREATE TABLE IF NOT EXISTS sal_crypto_revoked (account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, device_id TEXT NOT NULL, revoked_at TEXT NOT NULL, PRIMARY KEY(account_id,device_id))"

def lock_account(db, account_id):
    if not db.sqlite:
        db.execute('SELECT id FROM accounts WHERE id=%s FOR UPDATE', (account_id,))

def reject_revoked(db, account_id, device_id):
    if db.fetch_one('SELECT 1 AS ok FROM sal_crypto_revoked WHERE account_id=%s AND device_id=%s', (account_id,device_id)):
        raise HTTPException(403, 'Geräteschlüssel wurde widerrufen.')

def trusted_web_session(db, request):
    # Only server-issued SSO session types, not client-supplied labels.
    token = request.cookies.get('sal_chat') or ''
    if not token:
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = db.fetch_one('SELECT platform FROM sal_session_details WHERE token=%s', (digest,))
    # Native grants are issued only after successful Suite authentication.
    if row and row['platform'] == 'native':
        return True
    origin = request.headers.get('origin') or ''
    host = request.headers.get('host') or ''
    if not token or not host or origin != 'https://' + host:
        return False
    if request.headers.get('sec-fetch-site') != 'same-origin':
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = db.fetch_one('SELECT platform FROM sal_session_details WHERE token=%s', (digest,))
    return bool(row and row['platform'] in ('suite_web', 'music', 'video', 'social'))

def build_crypto_router(require_auth):
    router = APIRouter(prefix='/api/crypto')
    @router.post('/devices')
    def register(payload: Device, request: Request):
        if not re.fullmatch(r'[0-9a-f]{64}', payload.device_id) or not re.fullmatch(r'[A-Za-z0-9+/]{86}==|[A-Za-z0-9+/]{87}=', payload.public_key):
            raise HTTPException(400, 'Ungültiger Geräteschlüssel.')
        import hashlib
        raw = base64.b64decode(payload.public_key, validate=True)
        if len(raw) != 65 or raw[0] != 4 or hashlib.sha256(raw).hexdigest() != payload.device_id:
            raise HTTPException(400, 'Ungültiger Fingerabdruck.')
        with get_db() as db:
            me = require_auth(request, db)
            if int(me['id']) != payload.account_id:
                raise HTTPException(409, 'Profil wurde gewechselt.')
            lock_account(db, payload.account_id)
            reject_revoked(db, payload.account_id, payload.device_id)
            db.execute('INSERT INTO sal_crypto_devices(account_id,device_id,public_key,created_at) VALUES (%s,%s,%s,%s) ON CONFLICT(account_id,device_id) DO NOTHING', (payload.account_id,payload.device_id,payload.public_key,utc_now_iso()))
        return {'device_id':payload.device_id,'message_encryption':False}
    @router.get('/devices')
    def devices(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            return {'devices':db.fetch_all('SELECT device_id,created_at FROM sal_crypto_devices WHERE account_id=%s ORDER BY created_at', (int(me['id']),)), 'message_encryption':False}
    @router.post('/exchange')
    def exchange(payload: Device, request: Request):
        import hashlib
        try:
            raw = base64.b64decode(payload.public_key, validate=True)
            if len(raw) != 65 or raw[0] != 4 or hashlib.sha256(raw).hexdigest() != payload.device_id:
                raise ValueError('invalid fingerprint')
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        except Exception:
            raise HTTPException(400, 'Ungültiger Schlüssel.')
        with get_db() as db:
            me = require_auth(request, db)
            if int(me['id']) != payload.account_id:
                raise HTTPException(409, 'Profilwechsel.')
            lock_account(db, payload.account_id)
            reject_revoked(db, payload.account_id, payload.device_id)
            existing = db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s', (payload.account_id,payload.device_id))
            any_key = db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s LIMIT 1', (payload.account_id,))
            revoked = db.fetch_one('SELECT 1 AS ok FROM sal_crypto_revoked WHERE account_id=%s LIMIT 1', (payload.account_id,))
            if not existing and (any_key or revoked) and not trusted_web_session(db, request):
                raise HTTPException(409, 'Gerät muss im Sicherheitscenter bestätigt werden.')
            db.execute('INSERT INTO sal_crypto_exchange(account_id,device_id,public_key) VALUES (%s,%s,%s) ON CONFLICT(account_id,device_id) DO NOTHING', (payload.account_id,payload.device_id,payload.public_key))
        return {'ok': True}
    @router.post('/pair/start')
    def pair_start(payload: Device, request: Request):
        try:
            raw=base64.b64decode(payload.public_key,validate=True)
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),raw)
            if hashlib.sha256(raw).hexdigest()!=payload.device_id: raise ValueError()
        except Exception: raise HTTPException(400,'Ungültiger Schlüssel.')
        with get_db() as db:
            aid=int(require_auth(request,db)['id'])
            if aid!=payload.account_id: raise HTTPException(403,'Profilwechsel.')
            lock_account(db,aid); reject_revoked(db,aid,payload.device_id)
            db.execute('DELETE FROM sal_crypto_pair WHERE expires<%s OR (account_id=%s AND target=%s)',(int(time.time()),aid,payload.device_id))
            ticket=secrets.token_hex(32)
            db.execute('INSERT INTO sal_crypto_pair(account_id,target,public_key,ticket,expires) VALUES (%s,%s,%s,%s,%s)',(aid,payload.device_id,payload.public_key,ticket,int(time.time())+300))
        return {'ticket':ticket}
    @router.post('/smart/start')
    def smart_start(payload: Device, request: Request):
        try:
            raw=base64.b64decode(payload.public_key,validate=True)
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),raw)
            if hashlib.sha256(raw).hexdigest()!=payload.device_id: raise ValueError()
        except Exception: raise HTTPException(400,'Ungültiger Schlüssel.')
        with get_db() as db:
            aid=int(require_auth(request,db)['id'])
            if aid!=payload.account_id: raise HTTPException(403,'Profilwechsel.')
            lock_account(db,aid); reject_revoked(db,aid,payload.device_id)
            now=int(time.time())
            old=db.fetch_one("SELECT ticket,expires FROM sal_crypto_pair WHERE account_id=%s AND target=%s AND packet='smart-android' AND approved=0 AND expires>%s",(aid,payload.device_id,now))
            if old: return {'ticket':old['ticket'],'expires_in':int(old['expires'])-now}
            db.execute('DELETE FROM sal_crypto_pair WHERE expires<%s',(now,))
            if len(db.fetch_all('SELECT ticket FROM sal_crypto_pair WHERE account_id=%s AND approved=0 AND expires>%s',(aid,now)))>=10: raise HTTPException(429,'Zu viele Geräteanfragen.')
            ticket=secrets.token_hex(32)
            db.execute('INSERT INTO sal_crypto_pair(account_id,target,public_key,ticket,expires,packet) VALUES (%s,%s,%s,%s,%s,%s)',(aid,payload.device_id,payload.public_key,ticket,now+600,'smart-android'))
        return {'ticket':ticket,'expires_in':600}
    @router.get('/smart/pending')
    def smart_pending(request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id'])
            return {'requests':db.fetch_all("SELECT ticket,target,expires FROM sal_crypto_pair WHERE account_id=%s AND approved=0 AND packet='smart-android' AND expires>%s ORDER BY expires LIMIT 10",(aid,int(time.time())))}
    @router.post('/smart/deny')
    def smart_deny(payload: PairApproval,request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); lock_account(db,aid)
            row=pair_row(db,aid,payload.ticket)
            if row['approved'] or row['packet']!='smart-android' or row['approver']!=payload.approver or not hmac.compare_digest(row['proof'] or '',payload.proof): raise HTTPException(403,'Bestätigung ungültig.')
            if not db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s',(aid,payload.approver)): raise HTTPException(403,'Gerät widerrufen.')
            db.execute('UPDATE sal_crypto_pair SET approved=-1,proof=NULL,packet=NULL WHERE ticket=%s',(payload.ticket,))
        return {'ok':True}
    def pair_row(db,aid,ticket):
        row=db.fetch_one('SELECT * FROM sal_crypto_pair WHERE account_id=%s AND ticket=%s AND expires>%s',(aid,ticket,int(time.time())))
        if not row: raise HTTPException(404,'Anfrage abgelaufen.')
        return row
    @router.post('/pair/challenge')
    def pair_challenge(payload: PairChallenge,request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); lock_account(db,aid)
            row=pair_row(db,aid,payload.ticket)
            if row['approved'] or row['target']==payload.approver: raise HTTPException(409,'Ungültige Anfrage.')
            old=db.fetch_one('SELECT public_key FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s',(aid,payload.approver))
            if not old: raise HTTPException(403,'Gerät nicht registriert.')
            ephemeral=ec.generate_private_key(ec.SECP256R1())
            shared=ephemeral.exchange(ec.ECDH(),ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),base64.b64decode(old['public_key'])))
            proof=hmac.new(shared,('SAL-pair-v1:'+payload.ticket+':'+row['target']).encode(),hashlib.sha256).hexdigest()
            db.execute('UPDATE sal_crypto_pair SET approver=%s,proof=%s WHERE ticket=%s',(payload.approver,proof,payload.ticket))
            return {'public_key':base64.b64encode(ephemeral.public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)).decode(),'target':row['target']}
    @router.post('/pair/approve')
    def pair_approve(payload: PairApproval,request: Request):
        if len(payload.packet)>16384: raise HTTPException(400,'Paket zu groß.')
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); lock_account(db,aid)
            row=pair_row(db,aid,payload.ticket)
            if row['approved'] or row['approver']!=payload.approver or not hmac.compare_digest(row['proof'] or '',payload.proof): raise HTTPException(403,'Bestätigung ungültig.')
            if not db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s',(aid,payload.approver)): raise HTTPException(403,'Gerät widerrufen.')
            reject_revoked(db,aid,row['target'])
            db.execute('INSERT INTO sal_crypto_exchange(account_id,device_id,public_key) VALUES (%s,%s,%s) ON CONFLICT(account_id,device_id) DO NOTHING',(aid,row['target'],row['public_key']))
            db.execute('UPDATE sal_crypto_pair SET approved=1,proof=NULL,packet=%s WHERE ticket=%s',(payload.packet,payload.ticket))
        return {'ok':True}
    @router.get('/pair/status/{ticket}')
    def pair_status(ticket: str,request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); row=pair_row(db,aid,ticket)
            return {'approved':row['approved']==1,'denied':row['approved']==-1,'target':row['target'],'packet':row['packet'] if row['approved']==1 else None}
    def sync_device(db, aid, device):
        reject_revoked(db, aid, device)
        if not db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s',(aid,device)):
            raise HTTPException(403,'Gerät nicht registriert.')
    @router.post('/sync/packet')
    def sync_put(payload: SyncPacket, request: Request):
        if payload.source == payload.target or len(payload.ciphertext)>4096 or len(payload.iv)>32:
            raise HTTPException(400,'Ungültiges Schlüsselpaket.')
        try:
            if len(base64.b64decode(payload.iv,validate=True))!=12 or len(base64.b64decode(payload.ciphertext,validate=True))<16: raise ValueError()
        except Exception: raise HTTPException(400,'Ungültiges Schlüsselpaket.')
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); lock_account(db,aid)
            if not trusted_web_session(db,request): raise HTTPException(403,'Suite-Anmeldung erforderlich.')
            sync_device(db,aid,payload.source); sync_device(db,aid,payload.target)
            db.execute(SYNC_SCHEMA)
            now=int(time.time())
            db.execute('DELETE FROM sal_crypto_sync WHERE expires<%s',(now,))
            db.execute('INSERT INTO sal_crypto_sync(account_id,source,target,iv,ciphertext,expires) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(account_id,source,target) DO UPDATE SET iv=excluded.iv,ciphertext=excluded.ciphertext,expires=excluded.expires',(aid,payload.source,payload.target,payload.iv,payload.ciphertext,now+86400))
        return {'ok':True}
    @router.get('/sync/packets/{target}')
    def sync_get(target: str, request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); sync_device(db,aid,target)
            db.execute(SYNC_SCHEMA)
            return {'packets':db.fetch_all('SELECT s.source,s.iv,s.ciphertext,e.public_key FROM sal_crypto_sync s JOIN sal_crypto_exchange e ON e.account_id=s.account_id AND e.device_id=s.source WHERE s.account_id=%s AND s.target=%s AND s.expires>%s LIMIT 32',(aid,target,int(time.time())))}
    @router.get('/exchange/{account_id}')
    def exchange_keys(account_id: int, request: Request):
        with get_db() as db:
            require_auth(request, db)
            return {'devices':db.fetch_all('SELECT device_id,public_key FROM sal_crypto_exchange WHERE account_id=%s LIMIT 32', (account_id,))}
    @router.get('/rooms/{room_id}')
    def room_keys(room_id: int, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            if not db.fetch_one('SELECT 1 AS ok FROM chat_room_members WHERE room_id=%s AND account_id=%s', (room_id, int(me['id']))):
                raise HTTPException(403, 'Kein Gruppenmitglied.')
            return {'members': room_devices(db, room_id)}
    @router.post('/revoke/{device_id}')
    def revoke(device_id: str, request: Request):
        if not re.fullmatch(r'[0-9a-f]{64}', device_id):
            raise HTTPException(400, 'Ungültiger Fingerabdruck.')
        with get_db() as db:
            me = require_auth(request, db)
            aid = int(me['id'])
            lock_account(db, aid)
            if not db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s', (aid,device_id)):
                raise HTTPException(404, 'Schlüssel nicht gefunden.')
            db.execute('INSERT INTO sal_crypto_revoked(account_id,device_id,revoked_at) VALUES (%s,%s,%s) ON CONFLICT(account_id,device_id) DO NOTHING', (aid,device_id,utc_now_iso()))
            for table in ('sal_crypto_exchange','sal_crypto_devices'):
                db.execute('DELETE FROM '+table+' WHERE account_id=%s AND device_id=%s', (aid,device_id))
        return {'ok':True}
    return router

EXCHANGE_SCHEMA = "CREATE TABLE IF NOT EXISTS sal_crypto_exchange (account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, device_id TEXT NOT NULL, public_key TEXT NOT NULL, PRIMARY KEY(account_id,device_id))"


def room_devices(db, room_id):
    rows = db.fetch_all('SELECT m.account_id, a.name FROM chat_room_members m JOIN accounts a ON a.id=m.account_id WHERE m.room_id=%s ORDER BY m.account_id', (room_id,))
    return [{'id':int(r['account_id']), 'name':r['name'], 'devices':db.fetch_all('SELECT device_id,public_key FROM sal_crypto_exchange WHERE account_id=%s ORDER BY device_id', (r['account_id'],))} for r in rows]


def validate_room_envelope(db, body, me, room):
    import json
    try:
        x=json.loads(body[8:])
        if x['me'] != me or x['room'] != room: raise ValueError()
        pub=base64.b64decode(x['pub'],validate=True)
        if len(pub)!=65 or pub[0]!=4: raise ValueError()
        for row in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id=%s ORDER BY account_id", (room,)):
            lock_account(db, row["account_id"])
        members=room_devices(db,room)
        if any(not m['devices'] for m in members): raise ValueError()
        expected={(m['id'],d['device_id']) for m in members for d in m['devices']}
        actual=set()
        for e in x['entries']:
            pair=(e['id'],e['d'])
            if pair in actual or len(base64.b64decode(e['iv'],validate=True))!=12 or len(base64.b64decode(e['ct'],validate=True))<16: raise ValueError()
            actual.add(pair)
        if actual!=expected: raise ValueError()
    except (ValueError,TypeError,KeyError,AttributeError):
        raise HTTPException(409,'Gruppenmitglieder oder Geräteschlüssel geändert. Bitte erneut senden.')


def validate_direct_envelope(db, body, me, target):
    import json
    try:
        x=json.loads(body[8:])
        if x['me'] != me or x['target'] != target: raise ValueError()
        expected=set()
        for aid in sorted({me,target}):
            lock_account(db, aid)
            rows=db.fetch_all('SELECT device_id FROM sal_crypto_exchange WHERE account_id=%s', (aid,))
            if not rows: raise ValueError()
            expected.update((aid,r['device_id']) for r in rows)
        actual=[(e['id'],e['d']) for e in x['entries']]
        if len(actual)!=len(set(actual)) or set(actual)!=expected: raise ValueError()
    except (ValueError,TypeError,KeyError,AttributeError):
        raise HTTPException(409,'Geräteschlüssel geändert. Bitte erneut senden.')
