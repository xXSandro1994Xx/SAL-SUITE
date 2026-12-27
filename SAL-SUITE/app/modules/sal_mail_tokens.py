"""Revocable, mailbox-bound read tokens. No raw tokens stored."""
import hashlib, secrets, sqlite3, time
from contextlib import contextmanager
from pathlib import Path
from fastapi import HTTPException
PATH=Path('/mail-config/sal-mail-api-tokens.sqlite3')
APPS=('SAL Chat','SAL Social','SAL Video','SAL Music')
@contextmanager
def store():
    with sqlite3.connect(PATH,timeout=10) as db:
        db.execute('CREATE TABLE IF NOT EXISTS tokens (id TEXT PRIMARY KEY, digest TEXT UNIQUE, uid INTEGER, address TEXT, app TEXT, expires INTEGER)')
        if "scope" not in [r[1] for r in db.execute("PRAGMA table_info(tokens)")]:
            db.execute("ALTER TABLE tokens ADD COLUMN scope TEXT NOT NULL DEFAULT 'read'")
        db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, refresh TEXT UNIQUE NOT NULL, expires INTEGER NOT NULL)")
        db.execute('CREATE TABLE IF NOT EXISTS refresh_history (digest TEXT PRIMARY KEY, id TEXT, expires INTEGER)')
        db.execute('CREATE TABLE IF NOT EXISTS oauth_session_clients (id TEXT PRIMARY KEY, client TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS security_events (ts INTEGER, event TEXT, session TEXT)')
        yield db

def issue(uid,address,app,scope="read"):
    if scope not in ("read","write"): raise HTTPException(422)
    if app not in APPS: raise HTTPException(422,'Unbekannte Anwendung')
    raw=secrets.token_urlsafe(32); ident=secrets.token_hex(12)
    with store() as db:
        db.execute('DELETE FROM tokens WHERE expires<=? AND id NOT IN (SELECT id FROM sessions WHERE expires>unixepoch())',(int(time.time()),))
        db.execute('INSERT INTO tokens (id,digest,uid,address,app,expires,scope) VALUES (?,?,?,?,?,?,?)',(ident,hashlib.sha256(raw.encode()).hexdigest(),uid,address,app,int(time.time())+86400,scope))
    return raw

def resolve(header):
    if not header.startswith('Bearer ') or len(header)>200: raise HTTPException(401,'Bearer-Token erforderlich')
    with store() as db:
        row=db.execute('SELECT uid,address,app,scope FROM tokens WHERE digest=? AND expires>?',(hashlib.sha256(header[7:].encode()).hexdigest(),int(time.time()))).fetchone()
    if not row: raise HTTPException(401,'Token ungültig oder abgelaufen')
    return row

def listing(uid):
    with store() as db: return db.execute('SELECT id,address,app,expires FROM tokens WHERE uid=? AND (expires>? OR id IN (SELECT id FROM sessions WHERE expires>unixepoch()))',(uid,int(time.time()))).fetchall()

def revoke(uid,ident):
    with store() as db:
        db.execute('DELETE FROM sessions WHERE id IN (SELECT id FROM tokens WHERE uid=? AND id=?)',(uid,ident))
        db.execute('DELETE FROM tokens WHERE uid=? AND id=?',(uid,ident))

# New grants are separate from legacy single-mailbox tokens.
def grants_table(db):
    db.execute('CREATE TABLE IF NOT EXISTS grants (token_id TEXT, address TEXT, scope TEXT NOT NULL, PRIMARY KEY(token_id,address))')
    db.execute('CREATE TABLE IF NOT EXISTS api_limits (uid INTEGER, app TEXT, minute INTEGER, count INTEGER, PRIMARY KEY(uid,app,minute))')

def issue_multi(uid, app, grants, session=False, client_id=None, connection=None):
    if app not in APPS or not grants or len(grants)>50 or any(s not in ('read','write') for s in grants.values()): raise HTTPException(422)
    raw=secrets.token_urlsafe(32); ident=secrets.token_hex(12)
    from contextlib import nullcontext
    with (nullcontext(connection) if connection is not None else store()) as db:
        grants_table(db)
        db.execute('INSERT INTO tokens (id,digest,uid,address,app,expires,scope) VALUES (?,?,?,?,?,?,?)',(ident,hashlib.sha256(raw.encode()).hexdigest(),uid,'',app,int(time.time())+86400,'read'))
        db.executemany('INSERT INTO grants VALUES (?,?,?)',[(ident,a,s) for a,s in grants.items()])
        if session:
            refresh=secrets.token_urlsafe(48)
            expiry=int(time.time())+30*86400
            db.execute('UPDATE tokens SET expires=? WHERE id=?',(int(time.time())+900,ident))
            db.execute('INSERT INTO sessions VALUES (?,?,?)',(ident,digest(refresh),expiry))
            if client_id: db.execute('INSERT INTO oauth_session_clients VALUES (?,?)',(ident,client_id))
            audit(db,'session_created',ident)
    return {'access_token':raw,'refresh_token':refresh,'expires_in':900,'token_type':'Bearer'} if session else raw

def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()

def audit(db,event,ident):
    db.execute('INSERT INTO security_events VALUES (?,?,?)',(int(time.time()),event,ident))
    db.execute('DELETE FROM security_events WHERE ts<?',(int(time.time())-90*86400,))

def revoke_session(db,ident):
    grants_table(db)
    for table,col in [('tokens','id'),('sessions','id'),('grants','token_id'),('oauth_session_clients','id')]:
        db.execute(f'DELETE FROM {table} WHERE {col}=?',(ident,))
    audit(db,'session_revoked',ident)

def rotate(raw):
    if not raw or len(raw)>200: raise HTTPException(401)
    replay=False
    with store() as db:
        db.commit(); db.execute('BEGIN IMMEDIATE')
        now=int(time.time()); hashed=digest(raw)
        db.execute('DELETE FROM refresh_history WHERE expires<=?',(now,))
        row=db.execute('SELECT s.id,s.expires FROM sessions s JOIN tokens t ON t.id=s.id WHERE s.refresh=? AND s.expires>?',(hashed,now)).fetchone()
        if not row:
            old=db.execute('SELECT id FROM refresh_history WHERE digest=?',(hashed,)).fetchone()
            if old:
                revoke_session(db,old[0]); audit(db,'refresh_replay',old[0]); replay=True
            else: raise HTTPException(401,'Refresh-Token ungültig')
        else:
            ident,expiry=row
            access=secrets.token_urlsafe(32); refresh=secrets.token_urlsafe(48)
            db.execute('INSERT INTO refresh_history VALUES (?,?,?)',(hashed,ident,expiry))
            db.execute('UPDATE sessions SET refresh=? WHERE id=?',(digest(refresh),ident))
            db.execute('UPDATE tokens SET digest=?,expires=? WHERE id=?',(digest(access),min(now+900,expiry),ident))
            audit(db,'refresh_rotated',ident)
    if replay: raise HTTPException(401,'Refresh-Token erneut verwendet; Sitzung widerrufen')
    return {'access_token':access,'refresh_token':refresh,'expires_in':min(900,expiry-now),'token_type':'Bearer'}

def logout(raw):
    if not raw or len(raw)>200: raise HTTPException(401)
    with store() as db:
        db.execute('DELETE FROM tokens WHERE id IN (SELECT id FROM sessions WHERE refresh=?)',(digest(raw),))
        db.execute('DELETE FROM sessions WHERE refresh=?',(digest(raw),))

def access(header):
    import os
    if not header.startswith('Bearer ') or len(header)>200: raise HTTPException(401)
    with store() as db:
        grants_table(db)
        row=db.execute('SELECT id,uid,address,app,scope FROM tokens WHERE digest=? AND expires>?',(hashlib.sha256(header[7:].encode()).hexdigest(),int(time.time()))).fetchone()
        if not row: raise HTTPException(401)
        ident,uid,address,app,scope=row
        grants={address:scope} if address else dict(db.execute('SELECT address,scope FROM grants WHERE token_id=?',(ident,)))
        minute=int(time.time())//60
        limit=max(1,int(os.getenv('SAL_MAIL_API_REQUESTS_PER_MINUTE','60')))
        db.execute('DELETE FROM api_limits WHERE minute<?',(minute-1,))
        db.execute('INSERT INTO api_limits VALUES (?,?,?,1) ON CONFLICT(uid,app,minute) DO UPDATE SET count=count+1',(uid,app,minute))
        count=db.execute('SELECT count FROM api_limits WHERE uid=? AND app=? AND minute=?',(uid,app,minute)).fetchone()[0]
    if count>limit: raise HTTPException(429,'API-Limit erreicht',headers={'Retry-After':str(60-int(time.time())%60)})
    return uid,app,grants

def grant_listing(uid):
    with store() as db:
        grants_table(db)
        return [(i,app,{a:s} if a else dict(db.execute('SELECT address,scope FROM grants WHERE token_id=?',(i,)))) for i,a,app,s in db.execute('SELECT id,address,app,scope FROM tokens WHERE uid=? AND (expires>? OR id IN (SELECT id FROM sessions WHERE expires>unixepoch()))',(uid,int(time.time())))]

def revoke_grant(uid,ident,address):
    with store() as db:
        grants_table(db)
        row=db.execute('SELECT address FROM tokens WHERE uid=? AND id=?',(uid,ident)).fetchone()
        if not row: return
        if row[0]==address: db.execute('DELETE FROM tokens WHERE id=?',(ident,))
        elif not row[0]: db.execute('DELETE FROM grants WHERE token_id=? AND address=?',(ident,address))
