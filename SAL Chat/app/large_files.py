"""Staging API for opaque encrypted chunks. No plaintext or key processing."""
import time
import secrets
import hashlib
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from .db import get_db

BLOCK = 4 * 1024 * 1024
LIMIT = 2_000_000_000
TTL = 86400
SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS sal_large_uploads (
       id TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
       plain_size BIGINT NOT NULL, expires BIGINT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS sal_large_chunks (
       upload_id TEXT NOT NULL REFERENCES sal_large_uploads(id) ON DELETE CASCADE,
       idx INTEGER NOT NULL, digest TEXT NOT NULL, data BYTEA NOT NULL,
       PRIMARY KEY(upload_id, idx))''',
    '''CREATE TABLE IF NOT EXISTS sal_large_committed (upload_id TEXT PRIMARY KEY REFERENCES sal_large_uploads(id) ON DELETE CASCADE, attachment_id INTEGER UNIQUE NOT NULL REFERENCES chat_attachments(id) ON DELETE CASCADE)''',
    'CREATE INDEX IF NOT EXISTS sal_large_expiry ON sal_large_uploads(expires)',
)

class Start(BaseModel):
    size: int

def count(size):
    return (size + BLOCK - 1) // BLOCK

def chunk_size(size, idx):
    if idx < 0 or idx >= count(size):
        raise HTTPException(400, 'Ungültiger Blockindex.')
    return min(BLOCK, size - idx * BLOCK) + 16

def cleanup(db):
    db.execute('DELETE FROM sal_large_uploads WHERE expires <= %s AND NOT EXISTS (SELECT 1 FROM sal_large_committed c WHERE c.upload_id=sal_large_uploads.id)', (int(time.time()),))

def owned(db, uid, owner, lock=False):
    row = db.fetch_one('SELECT * FROM sal_large_uploads WHERE id=%s AND owner=%s AND expires>%s AND NOT EXISTS (SELECT 1 FROM sal_large_committed c WHERE c.upload_id=sal_large_uploads.id)' + (' FOR UPDATE' if lock and not db.sqlite else ''), (uid, owner, int(time.time())))
    if not row:
        raise HTTPException(404, 'Upload nicht verfügbar.')
    return row

def build_router(auth, can_send):
    router = APIRouter(prefix='/api/large-uploads')
    def identity(request, db):
        # Custom header prevents ordinary cross-site form submissions.
        if request.headers.get('x-sal-large-upload') != '1':
            raise HTTPException(403)
        me = auth(request, db)
        if not can_send(db, int(me['owner_id'])):
            raise HTTPException(403)
        return int(me['id'])

    @router.post('')
    def start(payload: Start, request: Request):
        if not 0 < payload.size <= LIMIT:
            raise HTTPException(413, 'Datei maximal 2 GB.')
        with get_db() as db:
            owner = identity(request, db)
            db.fetch_one('SELECT id FROM accounts WHERE id=%s' + ('' if db.sqlite else ' FOR UPDATE'), (owner,))
            cleanup(db)
            reserved = db.fetch_val('SELECT COALESCE(SUM(plain_size),0) FROM sal_large_uploads WHERE owner=%s AND NOT EXISTS (SELECT 1 FROM sal_large_committed c WHERE c.upload_id=sal_large_uploads.id)', (owner,))
            active = db.fetch_val('SELECT COUNT(*) FROM sal_large_uploads WHERE owner=%s AND NOT EXISTS (SELECT 1 FROM sal_large_committed c WHERE c.upload_id=sal_large_uploads.id)', (owner,))
            if reserved + payload.size > LIMIT or active >= 8:
                raise HTTPException(429, 'Uploadkontingent ausgeschöpft.')
            uid = secrets.token_hex(24)
            expires = int(time.time()) + TTL
            db.execute('INSERT INTO sal_large_uploads(id,owner,plain_size,expires) VALUES (%s,%s,%s,%s)', (uid,owner,payload.size,expires))
            return {'id':uid,'block_size':BLOCK,'chunks':count(payload.size),'expires':expires}

    @router.get('/{uid}')
    def status(uid: str, request: Request):
        with get_db() as db:
            row = owned(db,uid,identity(request,db))
            indices = [r['idx'] for r in db.fetch_all('SELECT idx FROM sal_large_chunks WHERE upload_id=%s ORDER BY idx',(uid,))]
            return {'received':indices,'chunks':count(row['plain_size']),'complete':len(indices)==count(row['plain_size']),'expires':row['expires']}

    @router.put('/{uid}/{idx}')
    async def put(uid: str, idx: int, request: Request):
        with get_db() as db:
            owner = identity(request,db)
            expected = chunk_size(owned(db,uid,owner)['plain_size'],idx)
        data = bytearray()
        async for part in request.stream():
            if len(data)+len(part)>expected:
                raise HTTPException(413)
            data.extend(part)
        if len(data)!=expected:
            raise HTTPException(400,'Blockgröße stimmt nicht.')
        digest = hashlib.sha256(data).hexdigest()
        with get_db() as db:
            if identity(request,db)!=owner:
                raise HTTPException(409)
            owned(db,uid,owner,True)
            old = db.fetch_one('SELECT digest FROM sal_large_chunks WHERE upload_id=%s AND idx=%s',(uid,idx))
            if old:
                if old['digest']!=digest:
                    raise HTTPException(409,'Block bereits mit anderem Inhalt gespeichert.')
            else:
                db.execute('INSERT INTO sal_large_chunks(upload_id,idx,digest,data) VALUES (%s,%s,%s,%s)',(uid,idx,digest,bytes(data)))
        return {'index':idx,'sha256':digest}

    @router.delete('/{uid}')
    def cancel(uid: str, request: Request):
        with get_db() as db:
            owner = identity(request,db)
            db.execute('DELETE FROM sal_large_uploads WHERE id=%s AND owner=%s AND NOT EXISTS (SELECT 1 FROM sal_large_committed c WHERE c.upload_id=sal_large_uploads.id)',(uid,owner))
        return {'ok':True}
    return router
