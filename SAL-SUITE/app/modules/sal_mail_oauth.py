"""Opt-in public OAuth clients; exact HTTPS callbacks, S256 and one-use codes."""
import base64, hashlib, re, secrets, time, json, os
from urllib.parse import urlsplit, urlencode
from html import escape as e
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from modules import sal_mail_tokens as tokens
HEAD={'Cache-Control':'no-store','Referrer-Policy':'no-referrer','Content-Security-Policy':"default-src 'none'; form-action 'self'; frame-ancestors 'none'"}

def schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS oauth_clients (id TEXT PRIMARY KEY, app TEXT, redirect TEXT)')
    if 'active' not in [r[1] for r in db.execute('PRAGMA table_info(oauth_clients)')]: db.execute('ALTER TABLE oauth_clients ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
    db.execute('CREATE TABLE IF NOT EXISTS oauth_codes (digest TEXT PRIMARY KEY, client TEXT, uid INTEGER, challenge TEXT, grants TEXT, expires INTEGER)')

def client(db, ident, redirect):
    row=db.execute('SELECT app,redirect FROM oauth_clients WHERE id=? AND active=1',(ident,)).fetchone()
    if not row or row[1]!=redirect: raise HTTPException(400,'Ungültiger Client oder Redirect')
    return row[0]

def install(app,base,get_db,account,admin,origin,mailboxes,role):
    root=base+'/oauth'
    def enabled():
        if os.getenv('SAL_MAIL_CLIENT_API')!='1' or os.getenv('SAL_MAIL_OAUTH')!='1': raise HTTPException(503)
    def hidden(k,v): return '<input type="hidden" name="'+e(k)+'" value="'+e(str(v),quote=True)+'">'
    @app.get(root+'/clients')
    def clients(user=Depends(admin)):
        with tokens.store() as db:
            schema(db); rows=db.execute('SELECT id,app,redirect,active FROM oauth_clients').fetchall()
        return HTMLResponse('<h2>OAuth-Anwendungen</h2>'+''.join('<p>'+e(str(r))+'</p><form method="post" action="'+root+'/clients/update">'+hidden('ident',r[0])+'<input name="redirect" type="url" value="'+e(r[2],quote=True)+'" required><select name="active"><option value="1"'+(' selected' if r[3] else '')+'>Aktiv</option><option value="0"'+(' selected' if not r[3] else '')+'>Deaktiviert</option></select><button>Speichern / Sitzungen widerrufen</button></form>' for r in rows)+'<form method="post"><select name="application">'+''.join('<option>'+e(a)+'</option>' for a in tokens.APPS)+'</select><input name="redirect" type="url" required><button>Client registrieren</button></form>',headers=HEAD)
    @app.post(root+'/clients')
    def register(request:Request,application:str=Form(...),redirect:str=Form(...),user=Depends(admin)):
        origin(request); u=urlsplit(redirect)
        if application not in tokens.APPS or len(redirect)>1024 or u.scheme!='https' or not u.hostname or u.username or u.password or u.fragment or u.query or any(c.isspace() for c in redirect): raise HTTPException(422)
        with tokens.store() as db:
            schema(db); db.execute('INSERT INTO oauth_clients (id,app,redirect) VALUES (?,?,?)',(secrets.token_urlsafe(24),application,redirect))
        return RedirectResponse(root+'/clients',303)
    @app.post(root+'/clients/update')
    def update(request:Request,ident:str=Form(...),redirect:str=Form(...),active:int=Form(...),user=Depends(admin)):
        origin(request); u=urlsplit(redirect)
        if active not in (0,1) or len(redirect)>1024 or u.scheme!='https' or not u.hostname or u.username or u.password or u.fragment or u.query or any(c.isspace() for c in redirect): raise HTTPException(422)
        with tokens.store() as db:
            schema(db); db.commit(); db.execute('BEGIN IMMEDIATE')
            if not db.execute('UPDATE oauth_clients SET redirect=?,active=? WHERE id=?',(redirect,active,ident)).rowcount: raise HTTPException(404)
            db.execute('DELETE FROM oauth_codes WHERE client=?',(ident,))
            for (sid,) in db.execute('SELECT id FROM oauth_session_clients WHERE client=?',(ident,)).fetchall(): tokens.revoke_session(db,sid)
        return RedirectResponse(root+'/clients',303)
    @app.get(root+'/security')
    def security(user=Depends(admin)):
        with tokens.store() as db: rows=db.execute('SELECT ts,event,session FROM security_events ORDER BY ts DESC LIMIT 200').fetchall()
        return JSONResponse({'events':[dict(timestamp=t,event=v,session=i) for t,v,i in rows]},headers=HEAD)
    @app.get(root+'/metadata')
    def metadata():
        enabled(); issuer=os.getenv('SAL_MAIL_PUBLIC_URL','https://example.local').rstrip('/')+root
        return JSONResponse(dict(issuer=issuer,authorization_endpoint=issuer+'/authorize',token_endpoint=issuer+'/token',response_types_supported=['code'],grant_types_supported=['authorization_code'],code_challenge_methods_supported=['S256'],token_endpoint_auth_methods_supported=['none']),headers=HEAD)
    @app.get(root+'/authorize')
    def authorize(client_id:str,redirect_uri:str,code_challenge:str,state:str,response_type:str='code',code_challenge_method:str='S256',db=Depends(get_db),user=Depends(account)):
        enabled()
        if response_type!='code' or code_challenge_method!='S256' or not re.fullmatch(r'[A-Za-z0-9_-]{43}',code_challenge) or not 1<=len(state)<=512: raise HTTPException(400)
        with tokens.store() as conn:
            schema(conn); name=client(conn,client_id,redirect_uri)
        fields=dict(client_id=client_id,redirect_uri=redirect_uri,code_challenge=code_challenge,state=state)
        choices=''
        for item in json.loads(mailboxes(db,user).body)['mailboxes']:
            a=item['address']; r=role(db,user,a)
            if r: choices+='<p>'+e(a)+' <label><input type="checkbox" name="reads" value="'+e(a)+'">Lesen</label>'+('<label><input type="checkbox" name="writes" value="'+e(a)+'">Lesen und Schreiben</label>' if r in ('owner','editor') else '')+'</p>'
        return HTMLResponse('<h2>'+e(name)+' verbinden</h2><form method="post">'+''.join(hidden(k,v) for k,v in fields.items())+choices+'<button>Freigeben</button></form><p>Zum Ablehnen Fenster schließen.</p>',headers=HEAD)
    @app.post(root+'/authorize')
    def approve(request:Request,client_id:str=Form(...),redirect_uri:str=Form(...),code_challenge:str=Form(...),state:str=Form(...),reads:list[str]=Form(default=[]),writes:list[str]=Form(default=[]),db=Depends(get_db),user=Depends(account)):
        enabled(); origin(request)
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',code_challenge) or not 1<=len(state)<=512: raise HTTPException(400)
        grants={a:'read' for a in reads}; grants.update({a:'write' for a in writes})
        if not grants or len(grants)>50: raise HTTPException(422)
        for a,s in grants.items():
            r=role(db,user,a)
            if not r or s=='write' and r not in ('owner','editor'): raise HTTPException(403)
        code=secrets.token_urlsafe(32)
        with tokens.store() as conn:
            schema(conn); client(conn,client_id,redirect_uri); conn.execute('DELETE FROM oauth_codes WHERE expires<=?',(int(time.time()),)); conn.execute('INSERT INTO oauth_codes VALUES (?,?,?,?,?,?)',(tokens.digest(code),client_id,user.id,code_challenge,json.dumps(grants),int(time.time())+120))
        return RedirectResponse(redirect_uri+'?'+urlencode({'code':code,'state':state}),303,headers=HEAD)
    @app.post(root+'/token')
    def exchange(client_id:str=Form(...),redirect_uri:str=Form(...),code:str=Form(...),code_verifier:str=Form(...),grant_type:str=Form(...)):
        enabled()
        if grant_type!='authorization_code' or len(code)>200 or not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}',code_verifier): raise HTTPException(400)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).decode().rstrip('=')
        with tokens.store() as conn:
            schema(conn); conn.commit(); conn.execute('BEGIN IMMEDIATE'); name=client(conn,client_id,redirect_uri)
            row=conn.execute('SELECT uid,grants FROM oauth_codes WHERE digest=? AND client=? AND challenge=? AND expires>?',(tokens.digest(code),client_id,challenge,int(time.time()))).fetchone()
            if not row: raise HTTPException(400,'invalid_grant')
            conn.execute('DELETE FROM oauth_codes WHERE digest=?',(tokens.digest(code),))
            result=tokens.issue_multi(row[0],name,json.loads(row[1]),session=True,client_id=client_id,connection=conn)
        return JSONResponse(result,headers=HEAD)
