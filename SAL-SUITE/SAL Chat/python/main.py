"""First migration stage: shared message access to existing SAL Chat data."""
import os
import hashlib
from contextlib import contextmanager
from fastapi import FastAPI, Request, HTTPException, Query
from psycopg import connect
from psycopg.rows import dict_row

app = FastAPI(title='SAL Chat migration API', version='0.2.0', docs_url=None, redoc_url=None, openapi_url=None)

@contextmanager
def db(write=False):
    with connect(host='sal-chat-db', dbname='salchat', user='salchat', password=os.environ['CHAT_DB_PASSWORD'], row_factory=dict_row) as conn:
        if not write:
            conn.execute('SET TRANSACTION READ ONLY')
        yield conn

def identity(conn, request):
    token = request.cookies.get('sal_chat', '')
    if not token:
        raise HTTPException(401, 'Bitte anmelden.')
    row = conn.execute('SELECT account_id, active_identity, chat_admin FROM sessions WHERE token=%s AND expires>now()', (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
    if not row:
        raise HTTPException(401, 'Bitte anmelden.')
    owner = row['account_id']
    active = row['active_identity'] or owner
    if active != owner and not conn.execute('SELECT 1 FROM chat_identity_access WHERE owner=%s AND identity=%s', (owner,active)).fetchone():
        raise HTTPException(403, 'Profil nicht berechtigt.')
    return owner, active

@app.middleware('http')
async def no_cache(request, call_next):
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    return response

@app.get('/health')
def health():
    with db() as conn:
        conn.execute('SELECT 1 FROM chat_identity_access LIMIT 1')
    return {'status':'ok','stage':'phase5e-contacts'}

@app.get('/v1/me')
def me(request: Request):
    with db() as conn:
        owner, active = identity(conn,request)
        return {'owner':owner,'active':active,'profiles':conn.execute('SELECT id,coalesce(suite_name,name) AS name FROM accounts WHERE id=%s OR id IN (SELECT identity FROM chat_identity_access WHERE owner=%s) ORDER BY id',(owner,owner)).fetchall()}

@app.get('/v1/spaces')
def spaces(request: Request):
    with db() as conn:
        identity(conn,request)
        return [{'id':p,'name':n,'available':p=='sal'} for p,n in [('sal','SAL Chat'),('whatsapp','WhatsApp'),('facebook','Facebook'),('instagram','Instagram')]]

@app.get('/v1/history/{peer}')
def history(peer:int, request:Request, before:int=Query(9223372036854775807,ge=1)):
    with db() as conn:
        _, active = identity(conn,request)
        if peer==active:
            raise HTTPException(400,'Ungültiger Kontakt.')
        rows=conn.execute('SELECT id,sender,recipient,body,sent_at FROM messages WHERE ((sender=%s AND recipient=%s) OR (sender=%s AND recipient=%s)) AND id<%s ORDER BY id DESC LIMIT 100',(active,peer,peer,active,before)).fetchall()
        return list(reversed(rows))


from pydantic import BaseModel, Field
from fastapi import WebSocket, WebSocketDisconnect
import asyncio

class MessageInput(BaseModel):
    reply_to: int | None = None
    code: bool = False
    body: str = Field(min_length=1, max_length=16000)

@app.post('/v1/history/{peer}', status_code=201)
def send(peer: int, data: MessageInput, request: Request):
    # Cookie-authenticated writes require an explicit same-origin browser request.
    origin = request.headers.get('origin', '')
    from urllib.parse import urlsplit
    if not origin or urlsplit(origin).netloc != request.headers.get('host') or request.headers.get('sec-fetch-site') == 'cross-site':
        raise HTTPException(403, 'Ungültige Anfrage.')
    body = data.body.strip()
    if not body or len(body.encode('utf-8')) > 16000:
        raise HTTPException(400, 'Nachricht leer oder zu lang.')
    with db(write=True) as conn:
        owner, active = identity(conn, request)
        if peer == active or not conn.execute('SELECT 1 FROM accounts WHERE id=%s', (peer,)).fetchone():
            raise HTTPException(404, 'Kontakt nicht gefunden.')
        if conn.execute('SELECT 1 FROM accounts a JOIN chat_groups g ON g.id=a.group_id WHERE a.id=%s AND NOT g.can_send', (owner,)).fetchone():
            raise HTTPException(403, 'Deine Gruppe darf nur lesen.')
        return conn.execute('INSERT INTO messages(sender,recipient,body) VALUES (%s,%s,%s) RETURNING id,sender,recipient,body,sent_at', (active,peer,body)).fetchone()

@app.get('/v1/updates')
def updates(request: Request, after: int = Query(0, ge=0)):
    with db() as conn:
        _, active = identity(conn, request)
        return conn.execute('SELECT id,sender,recipient,body,sent_at FROM messages WHERE (sender=%s OR recipient=%s) AND id>%s ORDER BY id LIMIT 100', (active,active,after)).fetchall()

@app.websocket('/v1/events')
async def events(ws: WebSocket):
    from urllib.parse import urlsplit
    origin = ws.headers.get('origin', '')
    if not origin or urlsplit(origin).netloc != ws.headers.get('host'):
        await ws.close(code=1008)
        return
    def snapshot():
        with db() as conn:
            _, active = identity(conn, ws)
            row = conn.execute('SELECT coalesce(max(id),0) AS cursor FROM messages WHERE sender=%s OR recipient=%s', (active,active)).fetchone()
            return active, row['cursor']
    try:
        active, cursor = await asyncio.to_thread(snapshot)
    except HTTPException:
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        while True:
            current, latest = await asyncio.to_thread(snapshot)
            if current != active:
                await ws.close(code=1008)
                return
            if latest != cursor:
                await ws.send_json({'type':'messages.changed','cursor':latest})
                cursor = latest
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=3)
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, HTTPException):
        return

# SAL Connect: authorization-code provider, PKCE S256, explicit consent.
import secrets, base64, re, html
from urllib.parse import urlsplit, urlencode, parse_qsl, urlunsplit
from fastapi.responses import HTMLResponse, RedirectResponse

CONNECT_SCHEMA = '''
CREATE TABLE IF NOT EXISTS connect_clients (
 id text PRIMARY KEY, name text NOT NULL, redirect_uri text NOT NULL, enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS connect_codes (
 digest text PRIMARY KEY, client_id text NOT NULL REFERENCES connect_clients ON DELETE CASCADE,
 owner integer NOT NULL REFERENCES accounts ON DELETE CASCADE, redirect_uri text NOT NULL,
 challenge text NOT NULL, expires timestamptz NOT NULL DEFAULT now()+interval '2 minutes'
);
CREATE TABLE IF NOT EXISTS connect_tokens (
 digest text PRIMARY KEY, client_id text NOT NULL REFERENCES connect_clients ON DELETE CASCADE,
 owner integer NOT NULL REFERENCES accounts ON DELETE CASCADE, expires timestamptz NOT NULL DEFAULT now()+interval '1 hour'
);
CREATE TABLE IF NOT EXISTS connect_consent (
 digest text PRIMARY KEY, owner integer NOT NULL REFERENCES accounts ON DELETE CASCADE,
 client_id text NOT NULL REFERENCES connect_clients ON DELETE CASCADE, redirect_uri text NOT NULL,
 challenge text NOT NULL, state text NOT NULL, expires timestamptz NOT NULL DEFAULT now()+interval '5 minutes'
);
'''

@app.on_event('startup')
def connect_init():
    with db(write=True) as conn:
        conn.execute(CONNECT_SCHEMA)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def same_origin(request):
    origin = urlsplit(request.headers.get('origin',''))
    if origin.scheme not in ('http','https') or origin.netloc != request.headers.get('host'):
        raise HTTPException(403,'Ungültige Anfrage.')

def admin_owner(conn, request):
    owner, _ = identity(conn, request)
    token = digest(request.cookies.get('sal_chat',''))
    if not conn.execute('SELECT 1 FROM sessions WHERE token=%s AND account_id=%s AND chat_admin=true AND expires>now()', (token,owner)).fetchone():
        raise HTTPException(403,'Keine Adminrechte.')
    return owner

class ConnectClient(BaseModel):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,80}$')
    name: str = Field(min_length=1,max_length=100)
    redirect_uri: str = Field(max_length=1000)
    enabled: bool = True

@app.get('/v1/connect/admin/clients')
def connect_clients(request: Request):
    with db() as conn:
        admin_owner(conn,request)
        return conn.execute('SELECT * FROM connect_clients ORDER BY id').fetchall()

@app.post('/v1/connect/admin/clients')
def connect_client_save(data: ConnectClient, request: Request):
    same_origin(request)
    u=urlsplit(data.redirect_uri)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.fragment or u.query:
        raise HTTPException(400,'HTTPS-Callback ohne Query oder Fragment erforderlich.')
    with db(write=True) as conn:
        admin_owner(conn,request)
        conn.execute('INSERT INTO connect_clients(id,name,redirect_uri,enabled) VALUES (%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET name=excluded.name,redirect_uri=excluded.redirect_uri,enabled=excluded.enabled',(data.id,data.name,data.redirect_uri,data.enabled))
        conn.execute('DELETE FROM connect_tokens WHERE client_id=%s',(data.id,))
        conn.execute('DELETE FROM connect_codes WHERE client_id=%s',(data.id,))
        conn.execute('DELETE FROM connect_consent WHERE client_id=%s',(data.id,))
    return {'ok':True}

@app.get('/oauth/authorize',response_class=HTMLResponse)
def authorize(request: Request, client_id: str, redirect_uri: str, state: str, code_challenge: str, response_type: str='code', code_challenge_method: str='S256', scope: str='profile.read'):
    if response_type!='code' or code_challenge_method!='S256' or scope!='profile.read' or not re.fullmatch(r'[A-Za-z0-9_-]{43}',code_challenge) or not 16<=len(state)<=512:
        raise HTTPException(400,'Ungültige OAuth-Parameter.')
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        client=conn.execute('SELECT * FROM connect_clients WHERE id=%s AND enabled AND redirect_uri=%s',(client_id,redirect_uri)).fetchone()
        if not client: raise HTTPException(400,'Unbekannte Anwendung oder Callback.')
        nonce=secrets.token_urlsafe(32)
        conn.execute('INSERT INTO connect_consent(digest,owner,client_id,redirect_uri,challenge,state) VALUES (%s,%s,%s,%s,%s,%s)',(digest(nonce),owner,client_id,redirect_uri,code_challenge,state))
    return HTMLResponse('<!doctype html><html lang="de"><meta charset="utf-8"><title>SAL Connect</title><h1>SAL Connect</h1><p>'+html.escape(client['name'])+' möchte deine SAL-Chat-Konto-ID und deinen Namen abrufen.</p><form method="post" action="consent"><input type="hidden" name="nonce" value="'+nonce+'"><button name="decision" value="allow">Zugriff erlauben</button> <button name="decision" value="deny">Ablehnen</button></form></html>',headers={'Content-Security-Policy':"default-src 'none'; form-action 'self'; frame-ancestors 'none'",'Referrer-Policy':'same-origin'})

async def urlform(request):
    if request.headers.get('content-type','').split(';')[0]!='application/x-www-form-urlencoded': raise HTTPException(415)
    raw=await request.body()
    if len(raw)>8192: raise HTTPException(413)
    pairs=parse_qsl(raw.decode(),keep_blank_values=True,max_num_fields=20)
    if len(dict(pairs))!=len(pairs): raise HTTPException(400)
    return dict(pairs)

@app.post('/oauth/consent')
async def consent(request: Request):
    same_origin(request)
    form=await urlform(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        row=conn.execute('DELETE FROM connect_consent WHERE digest=%s AND owner=%s AND expires>now() RETURNING *',(digest(form.get('nonce','')),owner)).fetchone()
        if not row: raise HTTPException(400,'Freigabe abgelaufen.')
        if form.get('decision')=='allow':
            code=secrets.token_urlsafe(32)
            conn.execute('INSERT INTO connect_codes(digest,client_id,owner,redirect_uri,challenge) VALUES (%s,%s,%s,%s,%s)',(digest(code),row['client_id'],owner,row['redirect_uri'],row['challenge']))
            params={'code':code,'state':row['state']}
        else: params={'error':'access_denied','state':row['state']}
    return RedirectResponse(row['redirect_uri']+'?'+urlencode(params),status_code=303)

@app.post('/oauth/token')
async def exchange(request: Request):
    f=await urlform(request)
    verifier=f.get('code_verifier','')
    if f.get('grant_type')!='authorization_code' or not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}',verifier): raise HTTPException(400,'invalid_grant')
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    with db(write=True) as conn:
        row=conn.execute('DELETE FROM connect_codes WHERE digest=%s AND client_id=%s AND redirect_uri=%s AND challenge=%s AND expires>now() AND client_id IN (SELECT id FROM connect_clients WHERE enabled) RETURNING *',(digest(f.get('code','')),f.get('client_id',''),f.get('redirect_uri',''),challenge)).fetchone()
        if not row: raise HTTPException(400,'invalid_grant')
        token=secrets.token_urlsafe(32)
        conn.execute('INSERT INTO connect_tokens(digest,client_id,owner) VALUES (%s,%s,%s)',(digest(token),row['client_id'],row['owner']))
    return {'access_token':token,'token_type':'Bearer','expires_in':3600,'scope':'profile.read'}

@app.get('/oauth/userinfo')
def userinfo(request: Request):
    auth=request.headers.get('authorization','')
    if not auth.startswith('Bearer '): raise HTTPException(401)
    with db() as conn:
        row=conn.execute('SELECT a.id AS sub,coalesce(a.suite_name,a.name) AS name FROM connect_tokens t JOIN accounts a ON a.id=t.owner JOIN connect_clients c ON c.id=t.client_id WHERE t.digest=%s AND t.expires>now() AND c.enabled',(digest(auth[7:]),)).fetchone()
        if not row: raise HTTPException(401)
        return row

@app.get('/v1/connect/grants')
def grants(request: Request):
    with db() as conn:
        owner,_=identity(conn,request)
        return conn.execute('SELECT DISTINCT c.id,c.name FROM connect_tokens t JOIN connect_clients c ON c.id=t.client_id WHERE t.owner=%s AND t.expires>now() AND c.enabled',(owner,)).fetchall()

@app.delete('/v1/connect/grants/{client_id}')
def revoke(client_id: str,request: Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        for table in ('connect_tokens','connect_codes','connect_consent'):
            conn.execute('DELETE FROM '+table+' WHERE owner=%s AND client_id=%s',(owner,client_id))
    return {'ok':True}

# Same-origin management UI; no external scripts or credentials in browser storage.
@app.get('/connect', response_class=HTMLResponse)
def connect_panel(request: Request):
    with db() as conn:
        try:
            owner, _ = identity(conn, request)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            return HTMLResponse('<!doctype html><html lang="de"><meta charset="utf-8"><h1>SAL Connect</h1><p>Bitte zuerst in SAL Chat anmelden. Danach den Verknüpfungsbutton erneut öffnen.</p><a href="/SALChat/">SAL Chat öffnen</a></html>', status_code=401)
        is_admin = bool(conn.execute('SELECT 1 FROM sessions WHERE token=%s AND account_id=%s AND chat_admin=true AND expires>now()', (digest(request.cookies.get('sal_chat','')),owner)).fetchone())
    page = '''<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SAL Connect</title><style>*{box-sizing:border-box}body{font:16px system-ui;background:#edf3ef;color:#173b36;max-width:760px;margin:40px auto;padding:20px}section{background:white;padding:26px;margin:18px 0;border-radius:18px;border:1px solid #dce7e1;box-shadow:0 6px 24px #173b360b}h1{font-size:32px;margin:0}h2{font-size:21px;margin:0 0 16px}p{line-height:1.55}input,select,button{font:inherit;padding:12px;border-radius:9px;border:1px solid #c5d6cf}input:not([type=checkbox]),select{width:100%;margin:7px 0 16px;background:#f7faf8;color:#173b36}button{background:#2a69c6;color:white;cursor:pointer;margin:6px 0;border:0}button:disabled{opacity:.45;cursor:not-allowed}label{display:block;font-weight:600}a{color:#2a69c6}li{margin:12px 0}li button{margin-left:10px;background:#e8efeb;color:#173b36}#status{color:#2a69c6;font-weight:600}#pairbutton{width:100%} [hidden]{display:none!important}</style><h1>SAL Connect</h1><p>Verwalte deine erteilten Kontoberechtigungen.</p><section><h2>Autorisierte Anwendungen</h2><ul id="grants"></ul></section><section id="admin" hidden><h2>API-Anwendungen</h2><ul id="clients"></ul><form id="form"><label>Client-ID<input name="id" required pattern="[a-zA-Z0-9_-]{1,80}"></label><label>Name<input name="name" required maxlength="100"></label><label>HTTPS Callback-URL<input name="redirect_uri" type="url" required maxlength="1000"></label><label><input name="enabled" type="checkbox" checked> Aktiv</label><p>Speichern widerruft bestehende Tokens dieser Anwendung.</p><button>Speichern</button></form></section><section><h2>Channel und Fanpage</h2><p>Verknüpfe deine bereits autorisierten Profile.</p><p id="selection" role="status"></p><button id="authorizeprofile" hidden>Profilzugriff erlauben</button><p id="adminlink" hidden><a href="connect?admin=1">API-Verwaltung (Admin)</a></p><p><a id="back" href="/SALChat/">Zurück</a></p><form id="pairform"><label>Channel<select id="video" required></select></label><label>Fanpage<select id="social" required></select></label><button id="pairbutton">Verknüpfen</button></form><ul id="pairs"></ul></section><section><h2>SAL Music – Artist oder Label verknüpfen</h2><p>Wähle dein bereits autorisiertes Artist- oder Labelprofil und einen Channel oder eine Fanpage. Bestehende Channel-Fanpage-Paare werden gemeinsam angezeigt.</p><button id="loadLabels" type="button">Meine Labels aus SAL Music laden</button><div id="labelChoices"></div><form id="artistform"><label>Artist oder Label<select id="artist" required></select></label><label>Channel oder Fanpage<select id="target" required></select></label><button id="artistbutton">Profil verknüpfen</button></form><ul id="artistlinks"></ul></section><section><h2>Persönliches Profil verbinden</h2><p>Verbinde nur Profile, die öffentlich als deine persönliche Identität erscheinen sollen. Bereits anderweitig verknüpfte Profile zuerst trennen.</p><form id="personalform"><label>Autorisiertes Profil<select id="personalTarget" required></select></label><button id="personalButton">Mit persönlichem Profil verbinden</button></form><ul id="personalLinks"></ul></section><p id="status" role="status"></p><script nonce="NONCE">
const base=new URL('./',location.href);const $=id=>document.getElementById(id);const status=$('status');const query=new URLSearchParams(location.search);const platform=query.get('platform');const returnBase=RETURN_BASE; if(returnBase)$('back').href=returnBase; if(ADMIN && true)$('adminlink').hidden=false;
async function api(path,opts={}){const r=await fetch(new URL(path,base),{...opts,credentials:'same-origin',headers:{'Content-Type':'application/json'}});if(!r.ok)throw Error('Anfrage fehlgeschlagen: '+r.status);return r.json()}
function row(list,text,label,action){const li=document.createElement('li');li.append(document.createTextNode(text+' '));const b=document.createElement('button');b.textContent=label;b.onclick=async()=>{try{await action()}catch(e){status.textContent=e.message}};li.append(b);list.append(li)}
async function load(){const grants=await api('v1/connect/grants');$('grants').replaceChildren();if(!grants.length)$('grants').textContent='Keine aktiven Berechtigungen.';for(const g of grants)row($('grants'),g.name,'Widerrufen',async()=>{if(confirm('Zugriff widerrufen?')){await api('v1/connect/grants/'+encodeURIComponent(g.id),{method:'DELETE'});await load()}});if(ADMIN && new URLSearchParams(location.search).get('admin')==='1'){$('admin').hidden=false;const clients=await api('v1/connect/admin/clients');$('clients').replaceChildren();for(const c of clients)row($('clients'),c.name+' · '+c.id+' · '+(c.enabled?'aktiv':'deaktiviert'),'Bearbeiten',()=>{for(const k of ['id','name','redirect_uri'])$('form').elements[k].value=c[k];$('form').elements.enabled.checked=c.enabled})}}
$('form').onsubmit=async e=>{e.preventDefault();const f=e.target.elements;if(!confirm('Anwendung speichern und bestehende Tokens widerrufen?'))return;try{await api('v1/connect/admin/clients',{method:'POST',body:JSON.stringify({id:f.id.value,name:f.name.value,redirect_uri:f.redirect_uri.value,enabled:f.enabled.checked})});status.textContent='Gespeichert.';await load()}catch(e){status.textContent=e.message}};load().catch(e=>status.textContent=e.message);
async function loadPairs(){const d=await api('v1/connect/profile-pairs');for(const p of ['video','social']){const el=$(p);el.replaceChildren();for(const c of d.choices.filter(c=>c.external_platform===p)){const o=document.createElement('option');o.value=c.id;o.textContent=c.name;el.append(o)}}const q=new URLSearchParams(location.search);const platform=q.get('platform'), external=q.get('external_id');let missing=false;if(['video','social'].includes(platform)&&external){const match=d.choices.find(c=>c.external_platform===platform&&String(c.external_id)===external);if(match){$(platform).value=String(match.id);$(platform).disabled=true;$('selection').textContent='Ausgewähltes Profil: '+match.name;}else{missing=true;$(platform).selectedIndex=-1;$('selection').textContent='Dieses Profil ist noch nicht autorisiert. Erlaube den Zugriff, um es zu verknüpfen.';$('authorizeprofile').hidden=false;$('authorizeprofile').onclick=async()=>{if(!confirm('SAL Chat Zugriff auf dieses Profil erlauben?'))return;try{await api('v1/connect/authorize-profile',{method:'POST',body:JSON.stringify({platform,external_id:Number(external)})});location.reload()}catch(e){status.textContent=e.message}};}}$('pairbutton').disabled=missing||!$('video').value||!$('social').value;$('pairs').replaceChildren();const name=id=>d.choices.find(c=>c.id===id)?.name||String(id);for(const p of d.pairs)row($('pairs'),name(p.video_id)+' ↔ '+name(p.social_id),'Trennen',async()=>{if(confirm('Verknüpfung entfernen?')){await api('v1/connect/profile-pairs/'+p.video_id,{method:'DELETE'});await loadPairs()}})}
$('pairform').onsubmit=async e=>{e.preventDefault();try{await api('v1/connect/profile-pairs',{method:'POST',body:JSON.stringify({video_id:Number($('video').value),social_id:Number($('social').value)})});if(returnBase){const u=new URL(returnBase);u.searchParams.set('sal_connect','linked');u.searchParams.set('sal_profile',query.get('external_id')||'');location.assign(u.href);return}status.textContent='Verknüpfung gespeichert.';await loadPairs()}catch(e){status.textContent=e.message}};loadPairs().catch(e=>status.textContent=e.message);
$('loadLabels').onclick=async()=>{try{const labels=await api('v1/connect/music-labels');$('labelChoices').replaceChildren();for(const l of labels){const b=document.createElement('button');b.textContent=l.name+' · Zugriff erlauben';b.onclick=async()=>{try{await api('v1/connect/music-labels',{method:'POST',body:JSON.stringify({external_id:l.id})});await loadArtists();await loadPersonal();b.disabled=true;status.textContent='Label autorisiert.'}catch(e){status.textContent=e.message}};$('labelChoices').append(b)}if(!labels.length)status.textContent='Keine berechtigten Labels gefunden.'}catch(e){status.textContent=e.message}};
async function loadArtists(){const d=await api('v1/connect/profile-pairs');for(const [id,filter] of [['artist',c=>['music','music_label'].includes(c.external_platform)],['target',c=>['video','social'].includes(c.external_platform)]]){const el=$(id);el.replaceChildren();for(const c of d.choices.filter(filter)){const o=document.createElement('option');o.value=c.id;o.textContent=c.name+' · '+({music:'Artist',music_label:'Label',video:'Channel',social:'Fanpage'}[c.external_platform]);el.append(o)}}$('artistbutton').disabled=!$('artist').value||!$('target').value;$('artistlinks').replaceChildren();const name=id=>d.choices.find(c=>c.id===id)?.name||String(id);for(const l of d.artists)row($('artistlinks'),name(l.artist_id)+' ↔ '+name(l.target_id),'Trennen',async()=>{if(confirm('Artist-Verknüpfung trennen?')){await api('v1/connect/artist-links/'+l.artist_id,{method:'DELETE'});await loadArtists()}})}
$('artistform').onsubmit=async e=>{e.preventDefault();try{await api('v1/connect/artist-links',{method:'POST',body:JSON.stringify({artist_id:Number($('artist').value),target_id:Number($('target').value)})});status.textContent='Music-Profil verknüpft.';await loadArtists()}catch(e){status.textContent=e.message}};loadArtists().catch(e=>status.textContent=e.message);
async function loadPersonal(){const d=await api('v1/connect/profile-pairs');const used=new Set([...d.personal.map(x=>x.target_id),...d.pairs.flatMap(x=>[x.video_id,x.social_id]),...d.artists.flatMap(x=>[x.artist_id,x.target_id])]);$('personalTarget').replaceChildren();if(!$('socialPersonalConnect')){const b=document.createElement('button');b.id='socialPersonalConnect';b.type='button';b.textContent='Persönliches SAL Social Profil verbinden';b.onclick=async()=>{try{await api('v1/connect/social-personal',{method:'POST',body:'{}'});await loadPersonal()}catch(e){status.textContent=e.message}};$('personalTarget').before(b)}for(const c of d.choices.filter(x=>!used.has(x.id))){const o=document.createElement('option');o.value=c.id;o.textContent=c.name+' · '+({video:'Channel',social:'Fanpage',music:'Artist',music_label:'Label',social_user:'SAL Social Benutzer'}[c.external_platform]);$('personalTarget').append(o)}$('personalButton').disabled=!$('personalTarget').value;$('personalLinks').replaceChildren();for(const l of d.personal)row($('personalLinks'),d.choices.find(c=>c.id===l.target_id)?.name||String(l.target_id),'Trennen',async()=>{if(confirm('Persönliche Verknüpfung trennen?')){await api('v1/connect/personal-links/'+l.target_id,{method:'DELETE'});await loadPersonal()}})}
$('personalform').onsubmit=async e=>{e.preventDefault();if(!confirm('Dieses Profil mit deinem persönlichen Posteingang verbinden?'))return;try{await api('v1/connect/personal-links',{method:'POST',body:JSON.stringify({target_id:Number($('personalTarget').value)})});await loadPersonal();status.textContent='Persönliches Profil verbunden.'}catch(e){status.textContent=e.message}};loadPersonal().catch(e=>status.textContent=e.message);
</script></html>'''
    platform=request.query_params.get('platform','')
    return_base=''
    if platform in ('video','social'):
        with db() as conn:
            setting=conn.execute('SELECT value FROM chat_settings WHERE key=%s',('platform_'+platform+'_url',)).fetchone()
        if setting:
            base_url=setting['value'].rstrip('/')
            parsed=urlsplit(base_url)
            if parsed.scheme=='https' and parsed.hostname and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment:
                return_base=base_url+('/channels/manage' if platform=='video' else '/seiten')
    nonce=secrets.token_urlsafe(24)
    return HTMLResponse(page.replace('RETURN_BASE',json.dumps(return_base).replace('<','\\u003c')).replace('NONCE',nonce).replace('ADMIN &&',('true' if is_admin else 'false')+' &&'),headers={'Content-Security-Policy':f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",'Referrer-Policy':'same-origin'})

# Profile-link preview: does not merge inboxes or confer access.
LINK_SCHEMA = '''
CREATE TABLE IF NOT EXISTS connect_profile_pairs (
 video_id integer PRIMARY KEY REFERENCES accounts ON DELETE CASCADE,
 social_id integer UNIQUE NOT NULL REFERENCES accounts ON DELETE CASCADE,
 created_by integer NOT NULL REFERENCES accounts ON DELETE CASCADE,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK(video_id <> social_id)
);
CREATE TABLE IF NOT EXISTS connect_artist_links (
 artist_id integer PRIMARY KEY REFERENCES accounts ON DELETE CASCADE,
 target_id integer UNIQUE NOT NULL REFERENCES accounts ON DELETE CASCADE,
 created_by integer NOT NULL REFERENCES accounts ON DELETE CASCADE,
 CHECK(artist_id <> target_id)
);
CREATE TABLE IF NOT EXISTS connect_personal_links (
 owner_id integer NOT NULL REFERENCES accounts ON DELETE CASCADE,
 target_id integer PRIMARY KEY REFERENCES accounts ON DELETE CASCADE,
 CHECK(owner_id <> target_id)
);
'''
@app.on_event('startup')
def profile_pairs_init():
    with db(write=True) as conn:
        conn.execute(LINK_SCHEMA)

def pair_choices(conn, owner):
    return conn.execute("""SELECT a.id, coalesce(a.suite_name,a.name) AS name,a.external_platform,a.external_id
        FROM accounts a JOIN chat_identity_access x ON x.identity=a.id
        WHERE x.owner=%s AND a.external_platform IN ('video','social','music','music_label','social_user') ORDER BY a.external_platform,a.id""",(owner,)).fetchall()

def pair_list(conn, owner):
    return conn.execute('''SELECT p.video_id,p.social_id,p.created_at FROM connect_profile_pairs p
        WHERE EXISTS (SELECT 1 FROM chat_identity_access x WHERE x.owner=%s AND x.identity=p.video_id)
        AND EXISTS (SELECT 1 FROM chat_identity_access x WHERE x.owner=%s AND x.identity=p.social_id)''',(owner,owner)).fetchall()

class ProfilePair(BaseModel):
    video_id: int = Field(gt=0)
    social_id: int = Field(gt=0)

@app.get('/v1/connect/profile-pairs')
def profile_pairs(request: Request):
    with db() as conn:
        owner,_=identity(conn,request)
        return {'choices':pair_choices(conn,owner),'pairs':pair_list(conn,owner),'artists':artist_links(conn,owner),'personal':personal_links(conn,owner)}

@app.post('/v1/connect/profile-pairs',status_code=201)
def profile_pair_create(data: ProfilePair,request: Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        if conn.execute('SELECT 1 FROM connect_personal_links WHERE target_id=ANY(%s)',([data.video_id,data.social_id],)).fetchone(): raise HTTPException(409,'Zuerst persönliche Verknüpfung trennen.')
        allowed={(r['external_platform'],r['id']) for r in pair_choices(conn,owner)}
        if ('video',data.video_id) not in allowed or ('social',data.social_id) not in allowed:
            raise HTTPException(403,'Beide Profile müssen bereits autorisiert sein.')
        if conn.execute('SELECT count(*) AS n FROM connect_artist_links WHERE target_id=ANY(%s)',([data.video_id,data.social_id],)).fetchone()['n']>1: raise HTTPException(409,'Zuerst eine Artist-Verknüpfung trennen.')
        row=conn.execute('INSERT INTO connect_profile_pairs(video_id,social_id,created_by) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING video_id,social_id',(data.video_id,data.social_id,owner)).fetchone()
        if not row: raise HTTPException(409,'Ein Profil ist bereits verknüpft.')
        return row

@app.delete('/v1/connect/profile-pairs/{video_id}')
def profile_pair_remove(video_id:int,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        row=conn.execute('DELETE FROM connect_profile_pairs WHERE video_id=%s AND created_by=%s RETURNING video_id',(video_id,owner)).fetchone()
        if not row: raise HTTPException(404,'Eigene Verknüpfung nicht gefunden.')
    return {'ok':True}


# First-party SAL Suite ownership verification; not a cross-account OAuth flow.
import json
from urllib.request import Request as URLRequest, build_opener, HTTPRedirectHandler
class NoProfileRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class ProfileAuthorization(BaseModel):
    platform: str
    external_id: int = Field(gt=0)

@app.post('/v1/connect/authorize-profile')
def authorize_profile(data: ProfileAuthorization, request: Request):
    same_origin(request)
    if data.platform not in ('video','social'):
        raise HTTPException(400,'Ungültige Plattform.')
    with db() as conn:
        owner,_=identity(conn,request)
        subject=conn.execute('SELECT suite_subject FROM accounts WHERE id=%s',(owner,)).fetchone()['suite_subject']
        settings={r['key']:r['value'] for r in conn.execute('SELECT key,value FROM chat_settings').fetchall()}
    if not subject or not str(subject).isdigit():
        raise HTTPException(403,'SAL Suite Anmeldung erforderlich.')
    prefix='platform_'+data.platform+'_'
    key=settings.get(prefix+'key','')
    base=settings.get(prefix+'url','').rstrip('/')
    if not key or urlsplit(base).scheme!='https' or not urlsplit(base).hostname:
        raise HTTPException(503,'HTTPS Plattform-URL und API-Key im SAL Chat Admin konfigurieren.')
    try:
        req=URLRequest(base+'/internal/chat/owned-profiles/'+str(int(subject)),headers={'Authorization':'Bearer '+key,'Accept':'application/json'})
        with build_opener(NoProfileRedirect()).open(req,timeout=8) as response:
            profiles=json.loads(response.read(1000000))['profiles']
        match=next((r for r in profiles if type(r['id']) is int and r['id']==data.external_id),None)
    except Exception:
        raise HTTPException(502,'Eigentümerprüfung der Plattform fehlgeschlagen.')
    if not match or not isinstance(match.get('name'),str) or not match['name'].strip():
        raise HTTPException(403,'Dieses Profil gehört nicht deinem SAL Suite Konto.')
    with db(write=True) as conn:
        current,_=identity(conn,request)
        if current!=owner: raise HTTPException(403)
        row=conn.execute("INSERT INTO accounts(name,password_hash,suite_name,external_platform,external_id) VALUES (%s,'!',%s,%s,%s) ON CONFLICT(external_platform,external_id) DO UPDATE SET suite_name=excluded.suite_name RETURNING id",('identity:'+data.platform+':'+str(data.external_id),match['name'][:150],data.platform,data.external_id)).fetchone()
        conn.execute('INSERT INTO chat_identity_access(owner,identity) VALUES (%s,%s) ON CONFLICT DO NOTHING',(owner,row['id']))
    return {'ok':True,'id':row['id']}


def artist_links(conn,owner):
    return conn.execute("""SELECT artist_id,target_id FROM connect_artist_links l WHERE EXISTS (SELECT 1 FROM chat_identity_access WHERE owner=%s AND identity=l.artist_id) AND EXISTS (SELECT 1 FROM chat_identity_access WHERE owner=%s AND identity=l.target_id)""",(owner,owner)).fetchall()

class ArtistLink(BaseModel):
    artist_id:int = Field(gt=0)
    target_id:int = Field(gt=0)

@app.post('/v1/connect/artist-links',status_code=201)
def artist_link_create(data:ArtistLink,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        allowed={r['id']:r['external_platform'] for r in pair_choices(conn,owner)}
        if allowed.get(data.artist_id) not in ('music','music_label') or allowed.get(data.target_id) not in ('video','social'):
            raise HTTPException(403,'Nur eigene autorisierte Profile sind erlaubt.')
        if conn.execute('SELECT 1 FROM connect_personal_links WHERE target_id=ANY(%s)',([data.artist_id,data.target_id],)).fetchone(): raise HTTPException(409,'Zuerst persönliche Verknüpfung trennen.')
        targets=contact_group(conn,data.target_id)
        if any(t not in allowed for t in targets): raise HTTPException(403,'Alle Profile der Gruppe müssen autorisiert sein.')
        if conn.execute('SELECT 1 FROM connect_artist_links WHERE artist_id=%s OR target_id=ANY(%s)',(data.artist_id,targets)).fetchone():
            raise HTTPException(409,'Music-Profil oder Ziel bereits verknüpft.')
        conn.execute('INSERT INTO connect_artist_links(artist_id,target_id,created_by) VALUES (%s,%s,%s)',(data.artist_id,data.target_id,owner))
    return {'ok':True}

@app.delete('/v1/connect/artist-links/{artist_id}')
def artist_link_remove(artist_id:int,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        if not conn.execute('DELETE FROM connect_artist_links WHERE artist_id=%s AND created_by=%s RETURNING artist_id',(artist_id,owner)).fetchone(): raise HTTPException(404,'Eigene Verknüpfung nicht gefunden.')
    return {'ok':True}

def personal_links(conn,owner):
    return conn.execute("SELECT target_id FROM connect_personal_links WHERE owner_id=%s ORDER BY target_id",(owner,)).fetchall()

class PersonalLink(BaseModel):
    target_id:int = Field(gt=0)

@app.post('/v1/connect/personal-links',status_code=201)
def personal_link_create(data:PersonalLink,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        allowed={r['id'] for r in pair_choices(conn,owner)}
        if data.target_id not in allowed: raise HTTPException(403,'Profil nicht autorisiert.')
        members=contact_group(conn,data.target_id)
        if len(members)!=1 or any(m not in allowed for m in members): raise HTTPException(409,'Profil bereits anderweitig verbunden oder nicht autorisiert.')
        for m in members:
            if not conn.execute('INSERT INTO connect_personal_links(owner_id,target_id) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING target_id',(owner,m)).fetchone(): raise HTTPException(409,'Profil bereits verbunden.')
    return {'ok':True}

@app.delete('/v1/connect/personal-links/{target_id}')
def personal_link_remove(target_id:int,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        if not conn.execute('DELETE FROM connect_personal_links WHERE owner_id=%s AND target_id=%s RETURNING target_id',(owner,target_id)).fetchone(): raise HTTPException(404,'Verknüpfung nicht gefunden.')
    return {'ok':True}

# Phase 3a: non-destructive grouped inbox, scoped to the current account.
def grouped_profiles(conn, owner):
    rows=conn.execute('SELECT id,coalesce(suite_name,name) AS name,external_platform FROM accounts WHERE id=%s OR id IN (SELECT identity FROM chat_identity_access WHERE owner=%s) ORDER BY id',(owner,owner)).fetchall()
    profiles={r['id']:{**r,'members':[r['id']],'types':[r['external_platform'] or 'personal']} for r in rows}
    for p in pair_list(conn,owner):
        v,s=p['video_id'],p['social_id']
        if v in profiles and s in profiles:
            profiles[v]['members'].append(s); profiles[v]['types'].append('social'); del profiles[s]
    for link in artist_links(conn,owner):
        a,t=link['artist_id'],link['target_id']
        group=next((p for p in profiles.values() if t in p['members']),None)
        if group and a in profiles:
            group['members'].append(a); group['types'].extend(profiles[a]['types']); del profiles[a]
    for link in personal_links(conn,owner):
        t=link['target_id']
        if t in profiles and t!=owner:
            profiles[owner]['members'].extend(profiles[t]['members']); profiles[owner]['types'].extend(profiles[t]['types']); del profiles[t]
    return list(profiles.values())

def selected_group(conn,request,profile):
    owner,_=identity(conn,request)
    group=next((p for p in grouped_profiles(conn,owner) if profile in p['members']),None)
    if not group: raise HTTPException(403,'Profil nicht berechtigt.')
    return owner,group

@app.get('/v1/connect/chat/profiles')
def grouped_me(request:Request):
    with db() as conn:
        owner,active=identity(conn,request)
        admin=conn.execute('SELECT chat_admin FROM sessions WHERE token=%s',(digest(request.cookies['sal_chat']),)).fetchone()['chat_admin']
        return {'profiles':grouped_profiles(conn,owner),'active':active,'admin':admin,'owner':owner}

def contact_group(conn, peer):
    row=conn.execute('SELECT id FROM accounts WHERE id=%s',(peer,)).fetchone()
    if not row: raise HTTPException(404,'Kontakt nicht gefunden.')
    personal=conn.execute('SELECT owner_id FROM connect_personal_links WHERE target_id=%s',(peer,)).fetchone()
    principal=personal['owner_id'] if personal else peer
    linked=conn.execute('SELECT l.target_id FROM connect_personal_links l JOIN chat_identity_access x ON x.owner=l.owner_id AND x.identity=l.target_id WHERE l.owner_id=%s ORDER BY l.target_id',(principal,)).fetchall()
    if linked and (not personal or peer in [r['target_id'] for r in linked]): return [principal]+[r['target_id'] for r in linked]
    pair=conn.execute('SELECT video_id,social_id FROM connect_profile_pairs WHERE video_id=%s OR social_id=%s',(peer,peer)).fetchone()
    artist=conn.execute('SELECT target_id FROM connect_artist_links WHERE artist_id=%s',(peer,)).fetchone()
    if artist:
        peer=artist['target_id']
        pair=conn.execute('SELECT video_id,social_id FROM connect_profile_pairs WHERE video_id=%s OR social_id=%s',(peer,peer)).fetchone()
    ids=[pair['video_id'],pair['social_id']] if pair else [peer]
    ids.extend(r['artist_id'] for r in conn.execute('SELECT artist_id FROM connect_artist_links WHERE target_id=ANY(%s) ORDER BY artist_id',(ids,)).fetchall())
    return ids

@app.get('/v1/connect/chat/contacts')
def grouped_contacts(request:Request,profile:int,directory:bool=False):
    with db() as conn:
        _,g=selected_group(conn,request,profile)
        rows=conn.execute('''SELECT a.id,coalesce(a.suite_name,a.name) AS name,a.external_platform,
            p.social_id FROM accounts a LEFT JOIN connect_profile_pairs p ON p.video_id=a.id
            WHERE NOT EXISTS (SELECT 1 FROM connect_profile_pairs q WHERE q.social_id=a.id)
            AND NOT EXISTS (SELECT 1 FROM connect_artist_links l WHERE l.artist_id=a.id)
            AND NOT EXISTS (SELECT 1 FROM connect_personal_links l JOIN chat_identity_access x ON x.owner=l.owner_id AND x.identity=l.target_id WHERE l.target_id=a.id)
            AND NOT (a.id=ANY(%s)) AND NOT (coalesce(p.social_id,a.id)=ANY(%s))
            ORDER BY coalesce(a.suite_name,a.name),a.id LIMIT 500''',(g['members'],g['members'])).fetchall()
        for r in rows:
            members=contact_group(conn,r['id'])
            r['members']=members
            r['types']=[r['external_platform'] or 'personal']+(['social'] if r['social_id'] else [])
            r['types']=list(dict.fromkeys(x['external_platform'] or 'personal' for x in conn.execute('SELECT external_platform FROM accounts WHERE id=ANY(%s) ORDER BY id',(members,)).fetchall()))
        if not directory:
            partners=conn.execute('SELECT DISTINCT CASE WHEN sender=ANY(%s) THEN recipient ELSE sender END AS id FROM messages WHERE sender=ANY(%s) OR recipient=ANY(%s)',(g['members'],g['members'],g['members'])).fetchall()
            ids={r['id'] for r in partners}
            rows=[r for r in rows if ids.intersection(r['members'])]
        return rows

def message_metadata(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS message_origins (message_id BIGINT PRIMARY KEY, platform TEXT NOT NULL)")

def decorate_message(conn, row):
    members=contact_group(conn,row['sender'])
    origin=conn.execute('SELECT platform FROM message_origins WHERE message_id=%s',(row['id'],)).fetchone()
    row['source_platform']=origin['platform'] if origin else 'unknown'
    row['types']=list(dict.fromkeys(r['external_platform'] or 'personal' for r in conn.execute('SELECT external_platform FROM accounts WHERE id=ANY(%s)',(members,)).fetchall()))
    return row

@app.get('/v1/connect/chat/history/{peer}')
def grouped_history(peer:int,request:Request,profile:int):
    with db(write=True) as conn:
        _,g=selected_group(conn,request,profile)
        ids=g['members']; peers=contact_group(conn,peer)
        if set(ids)&set(peers): raise HTTPException(400,'Eigenes Profil.')
        rows=conn.execute('SELECT id,sender,recipient,body,sent_at FROM messages WHERE (sender=ANY(%s) AND recipient=ANY(%s)) OR (recipient=ANY(%s) AND sender=ANY(%s)) ORDER BY id DESC LIMIT 100',(ids,peers,ids,peers)).fetchall()
        conn.execute('CREATE TABLE IF NOT EXISTS video_client_reads (identity_id BIGINT NOT NULL, message_id BIGINT NOT NULL, PRIMARY KEY(identity_id,message_id))')
        for r in rows:
            if r['recipient'] in ids: conn.execute('INSERT INTO video_client_reads VALUES (%s,%s) ON CONFLICT DO NOTHING',(r['recipient'],r['id']))
        message_metadata(conn)
        return [with_attachment(conn,decorate_message(conn,r)) for r in reversed(rows)]

@app.post('/v1/connect/chat/history/{peer}',status_code=201)
def grouped_send(peer:int,data:MessageInput,request:Request,profile:int):
    same_origin(request)
    body=data.body if data.code else data.body.strip()
    if not body or len(body.encode())>16000: raise HTTPException(400,'Nachricht leer oder zu lang.')
    with db(write=True) as conn:
        owner,g=selected_group(conn,request,profile)
        peers=contact_group(conn,peer)
        if set(peers)&set(g['members']): raise HTTPException(400,'Eigenes Profil.')
        if conn.execute('SELECT 1 FROM accounts a JOIN chat_groups g ON g.id=a.group_id WHERE a.id=%s AND NOT g.can_send',(owner,)).fetchone(): raise HTTPException(403,'Deine Gruppe darf nur lesen.')
        if data.reply_to: interaction_message(conn,request,profile,peer,data.reply_to,True)
        message_metadata(conn)
        row=conn.execute('INSERT INTO messages(sender,recipient,body) VALUES (%s,%s,%s) RETURNING id',(g['id'],peers[0],body)).fetchone()
        conn.execute('INSERT INTO message_origins VALUES (%s,%s)',(row['id'],'chat'))
        if data.reply_to or data.code: conn.execute("INSERT INTO chat_message_extra(message_id,reply_to,is_code) VALUES (%s,%s,%s)",(row['id'],data.reply_to,data.code))
        return row

@app.get('/v1/connect/chat/avatar/{profile}')
def grouped_avatar(profile:int,request:Request):
    from fastapi.responses import Response
    with db() as conn:
        identity(conn,request)
        members=contact_group(conn,profile)
        r=conn.execute("SELECT mime,content FROM chat_images WHERE account_id=ANY(%s) AND slot='avatar' ORDER BY (account_id=%s) DESC, account_id LIMIT 1",(members,profile)).fetchone()
    if not r or r['mime'] not in ('image/png','image/jpeg','image/webp','image/gif'): raise HTTPException(404)
    try: content=base64.b64decode(r['content'],validate=True)
    except ValueError: raise HTTPException(404)
    return Response(content,media_type=r['mime'],headers={'X-Content-Type-Options':'nosniff'})

@app.get('/',response_class=HTMLResponse)
@app.get('/v1/connect/chat',response_class=HTMLResponse)
def chat_preview(request:Request):
    try:
        with db() as conn: identity(conn,request)
    except HTTPException as exc:
        if exc.status_code != 401: raise
        return HTMLResponse('<!doctype html><html lang="de"><meta charset="utf-8"><title>SAL Chat Anmeldung</title><body style="font:16px system-ui;background:#edf3ef;padding:40px;color:#2a69c6"><h1>SAL Chat</h1><p>Bitte melde dich an oder öffne den Chat erneut, falls du über einen externen Link gekommen bist.</p><p><a href="">Erneut versuchen</a></p><p><a href="/SALChat/index.html">Zur bisherigen Anmeldung</a></p></body></html>',status_code=401)
    nonce=secrets.token_urlsafe(24)
    page='''<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SAL Chat</title><style>
*{box-sizing:border-box}body{margin:0;font:15px system-ui;color:#173b36;background:#f0f4f0}header{height:64px;background:#2a69c6;color:white;display:flex;align-items:center;justify-content:space-between;padding:0 20px}button,input{font:inherit;border:1px solid #ccd9d2;border-radius:9px;padding:10px;background:white;color:#173b36}button{cursor:pointer}button:disabled{opacity:.5;cursor:default}#profileButton{display:flex;align-items:center;justify-content:center;width:44px;height:44px;padding:0;border:0;border-radius:50%;background:transparent;box-shadow:none;color:#173b36}#profileButton:focus-visible{outline:2px solid white;outline-offset:3px}#initials{display:inline-flex;width:38px;height:38px;border-radius:50%;background:#d5eadf;align-items:center;justify-content:center;font-weight:bold;vertical-align:middle}#initials[hidden],#avatar[hidden]{display:none}#avatar{width:38px;height:38px;border-radius:50%;object-fit:cover;vertical-align:middle}#menu{position:absolute;right:12px;top:60px;background:white;color:#173b36;padding:14px;width:min(320px,95vw);box-shadow:0 8px 30px #0003;border-radius:14px;z-index:2}#menu button,#menu a{display:block;width:100%;text-align:left;margin:5px 0;padding:10px}small{display:block;color:#56746a}main{display:grid;grid-template-columns:64px minmax(150px,300px) 1fr;height:calc(100dvh - 64px)}nav,aside{background:white;border-right:1px solid #dce5df;padding:10px;overflow:auto}nav{background:#dce8e2}nav button{width:100%;margin-bottom:10px;padding:8px}aside button{display:block;width:100%;text-align:left;margin:6px 0}aside input{width:100%}section{display:flex;flex-direction:column;min-width:0;padding:16px}#messages{flex:1;overflow:auto;display:flex;flex-direction:column;gap:8px}.bubble{white-space:pre-wrap;overflow-wrap:anywhere;background:white;border-radius:12px;padding:12px;max-width:85%;align-self:flex-start}.mine{background:#d5eadf;align-self:flex-end}.msgrow{display:flex;gap:8px;align-items:flex-start;max-width:90%;align-self:flex-start}.msgrow.own{align-self:flex-end;flex-direction:row-reverse}.msgrow .bubble{max-width:100%;border-radius:16px 16px 16px 4px}.msgrow.own .bubble{border-radius:16px 16px 4px 16px}.msgavatar{width:36px;height:36px;border-radius:50%;object-fit:cover}.msginitial{width:36px;height:36px;border-radius:50%;background:#d5eadf;display:grid;place-items:center;flex-shrink:0}.msgmeta{font-size:12px;margin-bottom:4px}.msgtag{display:inline-block;background:#e2ebe6;padding:2px 5px;border-radius:5px;margin:2px}.compact .msgavatar,.compact .msginitial,.compact .msgmeta{display:none}.compact .bubble{padding:7px}.listlayout .msgrow{align-self:stretch;flex-direction:row;max-width:100%}.listlayout .bubble{background:transparent;border-radius:0}form{display:flex;gap:8px}form input{flex:1;min-width:0}#status{color:#8c4028}a{color:#2a69c6}@media(max-width:650px){main{grid-template-columns:44px 120px 1fr}nav,aside,section{padding:5px}header{padding:0 8px}}

body{font-size:17px}header{font-size:20px}main{grid-template-columns:66px minmax(260px,340px) minmax(0,1fr)}main.details{grid-template-columns:66px minmax(260px,340px) minmax(0,1fr) 320px}section{min-width:0}#messages{justify-content:flex-start;gap:14px;min-height:0} .msgrow{max-width:min(85%,760px);flex-shrink:0}.msgrow .bubble{font-size:var(--chat-font,17px);line-height:1.5;overflow-wrap:anywhere}.msgmeta{font-size:14px}.msgavatar,.msginitial{width:44px;height:44px}.msgrow>div{min-width:0}#menu{width:min(390px,95vw);max-height:85dvh;overflow:auto;z-index:10}#menu a,#menu button{border:1px solid #ccd9d2;border-radius:10px;text-decoration:none;padding:13px;font-size:16px}#contacts button{padding:14px;text-align:left}#details{background:white;border-left:1px solid #ccd9d2;padding:18px;overflow:auto}#details[hidden],dialog [hidden]{display:none!important}#chatHead{display:flex;align-items:center;justify-content:space-between;gap:10px}dialog{border:1px solid #ccd9d2;border-radius:18px;color:#173b36;width:min(900px,95vw);max-height:90dvh;padding:24px}dialog::backdrop{background:#102d2780}.settingsgrid{display:grid;grid-template-columns:220px 1fr;gap:24px}.settingsnav button{display:block;width:100%;margin-bottom:8px;text-align:left}.layoutcards{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}.layoutcards button{white-space:normal}.sample{display:flex;flex-direction:column;background:#edf3ef;padding:8px;gap:8px;border-radius:8px;margin-bottom:8px}.sample span{background:white;border-radius:10px;padding:5px;text-align:left;font-size:12px}.sample span:nth-child(2){background:#d5eadf;align-self:flex-end}.sample.list span{background:transparent;align-self:stretch}.sample.compact{gap:2px}.emojiGrid{display:grid;grid-template-columns:repeat(8,1fr);gap:4px}.emojiGrid button{font-size:24px;padding:5px}#emojiPanel{position:absolute;bottom:80px;left:12px;background:white;padding:12px;border:1px solid #ccd9d2;border-radius:12px;z-index:4;max-width:95%}section{position:relative}#emojiPanel[hidden]{display:none}#messages{overflow:auto} .profileHero{background:#2a69c6;height:100px;border-radius:12px;display:grid;place-items:center;color:white}.profileHero img{width:70px;height:70px;border-radius:50%;object-fit:cover} @media(max-width:1050px){main.details{grid-template-columns:54px 240px minmax(0,1fr)}#details{position:fixed;right:0;top:64px;bottom:0;width:min(320px,90vw);z-index:5;box-shadow:0 0 20px #0002}}@media(max-width:650px){main,main.details{grid-template-columns:44px 120px minmax(0,1fr)}.settingsgrid{grid-template-columns:1fr}.layoutcards{grid-template-columns:1fr}.msgrow{max-width:100%}.msgavatar,.msginitial{width:28px;height:28px}}
#settings{width:min(980px,94vw);max-height:90vh;border:0;border-radius:22px;padding:28px;box-shadow:0 24px 80px #17365c44;color:#24354b}#settings::backdrop{background:#152c4b88}#settingsTitle{font-size:26px;margin:0 0 24px}#closeSettings{float:right}#settings .settingsgrid{grid-template-columns:220px minmax(0,1fr);gap:28px}#settingsNav{background:#f2f6fc;padding:12px;border-radius:14px}#settingsNav button{border:0;background:transparent;text-align:left;padding:13px;color:#40536d}#settingsNav button.selected{background:#dceaff;color:#245eb1;font-weight:700}#settingsContent{min-width:0}#settingsContent label{display:block;margin:14px 0;color:#40536d}#settingsContent textarea,#settingsContent select{display:block;width:100%;padding:12px;border:1px solid #d5dfed;border-radius:10px;font:inherit;background:#f8faff}#settingsContent button{background:#2a69c6;color:white;border:0;margin:6px 6px 6px 0}#settingsContent input[type=checkbox]{accent-color:#2a69c6;margin-right:8px}.editHero{background:linear-gradient(120deg,#dceaff,#edf4ff);border-radius:16px;padding:20px;display:flex;align-items:center;gap:16px;margin-bottom:20px}.editHero img{width:72px;height:72px;border-radius:50%;object-fit:cover}.editHero strong{font-size:22px}.syncPreview{background:#f2f6fc;border-radius:12px;padding:14px;white-space:pre-wrap}@media(max-width:650px){#settings .settingsgrid{grid-template-columns:1fr}#settingsNav{display:flex;overflow:auto}#settingsNav button{white-space:nowrap}}#profileTools{display:flex;align-items:center;gap:12px;min-width:0}#quickProfiles{display:flex;gap:8px;overflow-x:auto;max-width:min(65vw,600px);padding:5px}#quickProfiles button{position:relative;flex:0 0 42px;width:42px;height:42px;border-radius:50%;padding:0;display:grid;place-items:center;background:#e5efff;border:2px solid transparent;font-size:13px;font-weight:700;overflow:hidden}#quickProfiles button.active{border-color:#a7f3d0;box-shadow:0 0 0 2px white}#quickProfiles img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}#messages .msgrow{max-width:var(--bubble-width,85%)}#messages .bubble,.liveSample .bubble{font-family:var(--chat-family,system-ui);font-size:var(--chat-font,17px);font-weight:var(--chat-weight,400);padding:var(--bubble-padding,12px)}#messages .bubble small{font-weight:400;font-size:12px}#messages.listlayout .msgrow{max-width:100%}.liveSample{background:#edf3f8;border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:12px}.liveSample .bubble{max-width:var(--bubble-width,85%)}#settingsContent input[type=range]{display:block;width:100%;accent-color:#2a69c6}#profileButton{flex-shrink:0}@media(max-width:650px){#quickProfiles{max-width:48vw}#profileTools{gap:4px}#quickProfiles button{flex-basis:34px;width:34px;height:34px}}
#cover{height:115px;background:#2a69c6;border-radius:12px;overflow:hidden}#coverImage{width:100%;height:100%;object-fit:cover}#detailAvatar{display:block;width:76px;height:76px;border:4px solid white;border-radius:50%;object-fit:cover;background:#dceaff;margin:-38px auto 0;position:relative}#detailName,#detailTypes{text-align:center}#attachMenu{position:absolute;bottom:65px;right:85px;background:white;padding:10px;box-shadow:0 4px 20px #0003;z-index:6;border-radius:12px}#attachMenu button{display:block;width:100%;margin:4px 0}#fileInput[hidden],#attachMenu[hidden]{display:none}#filePreview iframe{width:100%;height:420px;border:0}.bubble audio,.bubble video,.bubble img{max-width:100%;width:280px}.bubble img{height:auto}#threadView{overflow-wrap:anywhere}#threadView input{margin-top:8px}main{grid-template-columns:66px var(--left-width,300px) minmax(0,1fr)}main.details{grid-template-columns:66px var(--left-width,300px) minmax(0,1fr) var(--right-width,320px)}main>aside{position:relative} .resizeGrip{position:absolute;top:0;bottom:0;width:9px;cursor:col-resize;touch-action:none;z-index:20;background:transparent}.resizeGrip:hover,.resizeGrip:focus{background:#2a69c655}#chatPlus{display:inline-block;width:auto;float:right;padding:2px 9px;margin:0}#chatTools button{font-size:14px}#contacts details summary{cursor:pointer;font-weight:600;padding:8px 0}#contacts .contactRow{display:flex;align-items:center;gap:4px}#contacts .contactRow>button:first-child{flex:1;min-width:0;overflow-wrap:anywhere}#contacts .contactRow>button:last-child{width:auto;padding:5px} @media(max-width:650px){main{grid-template-columns:44px minmax(100px,28vw) minmax(0,1fr)}main.details{grid-template-columns:44px minmax(100px,28vw) minmax(0,1fr) min(45vw,320px)}.resizeGrip{display:none}}.reactionPicker{position:absolute;bottom:100%;z-index:20;background:white;border:1px solid #d5dce5;border-radius:16px;padding:8px;box-shadow:0 6px 24px #0002;max-width:280px}.reactionPicker[hidden]{display:none}.reactionPicker button{display:inline-block;padding:5px;border:0;background:transparent;font-size:19px}.reactionPicker input{width:100%;margin:5px 0}.msgrow>div{position:relative}.receiptRead{color:#1687df}</style><header><strong>SAL Chat</strong><div id="profileTools"><div id="quickProfiles" aria-label="Profilwechsel"></div><button id="profileButton" type="button" aria-label="Profilmenü öffnen" aria-controls="menu" aria-expanded="false"><span id="initials" aria-hidden="true">?</span><img id="avatar" hidden alt="Profilbild"></button></div><div id="menu" hidden></div></header><main><nav><button title="SAL Chat">SAL</button><button disabled title="Noch nicht verbunden">WA</button><button disabled title="Noch nicht verbunden">FB</button><button disabled title="Noch nicht verbunden">IG</button></nav><aside><h3>Chats <span id="unreadTotal"></span><button id="chatPlus" type="button" title="Chat-Menü">＋</button></h3><div id="chatTools" hidden></div><button id="notify" type="button">Browser-Benachrichtigungen</button><input id="search" placeholder="Kontakte suchen"><div id="contacts"></div></aside><section><div id="chatHead"><h3 id="peerName">Kontakt auswählen</h3><button id="info" type="button" disabled>ⓘ Informationen</button></div><p id="status" role="status"></p><div id="messages"></div><div id="emojiPanel" hidden><div id="emojiCats"></div><div class="emojiGrid" id="emojiGrid"></div></div><form id="send"><button id="emoji" type="button" aria-label="Emojis">😊</button><input id="body" maxlength="16000" placeholder="Nachricht schreiben" required disabled><button id="attach" type="button" title="Datei anhängen">📎</button><button id="mic" type="button" title="Sprachnachricht">🎙</button><button id="submit" disabled>Senden</button><div id="attachMenu" hidden></div><input id="fileInput" type="file" hidden></form></section><aside id="details" hidden><button id="closeDetails">Schließen ×</button><div id="cover"><img id="coverImage" alt=""></div><img id="detailAvatar" alt=""><h2 id="detailName"></h2><p id="detailTypes"></p><h3>Threads</h3><button id="newThread">+ Neuer Thread</button><div id="threads"></div><div id="threadView"></div><div id="filePreview"></div></aside></main><dialog id="settings"><button id="closeSettings" type="button">Schließen ×</button><h2 id="settingsTitle">Einstellungen</h2><div class="settingsgrid"><div class="settingsnav" id="settingsNav"></div><div id="settingsContent"></div></div></dialog><script nonce="NONCE">
const $=id=>document.getElementById(id);const root='/SALChat/v1/connect/chat';let profileStorageKey=null;let profiles=[],active=null,peer=null,contacts=[],epoch=0,busy=false;const types={video:'Channel',social:'Fanpage',music:'Artist',music_label:'Label',personal:'Benutzer'};async function api(path='',opts={}){const r=await fetch(root+path,{...opts,headers:{'Content-Type':'application/json'}});const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'Anfrage fehlgeschlagen');return d}function err(e){$('status').textContent=e.message}function button(parent,label,fn,sub){const b=document.createElement('button');b.textContent=label;if(sub){const s=document.createElement('small');s.textContent=sub;b.append(s)}b.onclick=fn;parent.append(b)}function link(label,url){const a=document.createElement('a');a.textContent=label;a.href=url;$('menu').append(a)}function closeMenu(){$('menu').hidden=true;$('profileButton').setAttribute('aria-expanded','false')}document.addEventListener('click',e=>{if(!$('menu').contains(e.target)&&!$('profileButton').contains(e.target)&&!$('quickProfiles').contains(e.target))closeMenu()});document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeMenu();$('profileButton').focus()}});let unreadMap={},noticeSeen={},noticeProfile=null;function navState(){try{return JSON.parse(localStorage.getItem('sal-nav-'+active.id)||'{}')}catch{return {}}}function saveNav(d){localStorage.setItem('sal-nav-'+active.id,JSON.stringify(d));renderContacts()}function renderContacts(){const host=$('contacts');host.replaceChildren();if(!active)return;const d=navState(), cats=d.categories||[], tags=d.tags||{}, fav=d.favorites||[];const query=$('search').value.toLowerCase();const rows=contacts.filter(c=>c.name.toLowerCase().includes(query));function section(name,items){const el=document.createElement('details');el.open=(d.closed||[]).indexOf(name)<0;const sum=document.createElement('summary');sum.textContent=name+' ('+items.length+')';el.append(sum);el.ontoggle=()=>{const n=navState();n.closed=(n.closed||[]).filter(x=>x!==name);if(!el.open)n.closed.push(name);localStorage.setItem('sal-nav-'+active.id,JSON.stringify(n))};for(const c of items){const row=document.createElement('div');row.className='contactRow';el.append(row);button(row,c.name+(unreadMap[c.id]?' · '+unreadMap[c.id]+' neu':''),()=>{peer=c;epoch++;$('messages').replaceChildren();delete $('messages').dataset.signature;$('peerName').textContent=c.name;updateDetails();$('body').disabled=$('submit').disabled=false;refresh().catch(err)},(c.types||[]).map(t=>types[t]||'Benutzer').join(' · '));button(row,'⋯',()=>{const n=navState();const v=prompt('F = Favorit umschalten; Kategorie eingeben; leer = Kategorie entfernen', (n.tags||{})[c.id]||'');if(v===null)return;if(v.toLowerCase()==='f'){n.favorites=n.favorites||[];n.favorites=n.favorites.includes(c.id)?n.favorites.filter(x=>x!==c.id):[...n.favorites,c.id]}else{n.tags=n.tags||{};if(v&&!((n.categories||[]).includes(v)))return alert('Kategorie zuerst erstellen');n.tags[c.id]=v}saveNav(n)})}host.append(el)}section('Favoriten',rows.filter(c=>fav.includes(c.id)));for(const cat of cats)section(cat,rows.filter(c=>tags[c.id]===cat));section('Alle Chats',rows)}
function renderQuickProfiles(){const q=$('quickProfiles');q.replaceChildren();for(const p of profiles){const b=document.createElement('button');b.type='button';b.title=p.name;b.setAttribute('aria-label','Profil: '+p.name);b.setAttribute('aria-pressed',String(active?.id===p.id));b.classList.toggle('active',active?.id===p.id);b.textContent=p.name.slice(0,2).toUpperCase();const img=document.createElement('img');img.alt='';img.onerror=()=>img.remove();img.src=root+'/avatar/'+p.id;b.append(img);b.onclick=()=>active?.id===p.id?$('profileButton').click():choose(p).catch(err);q.append(b)}}async function choose(p){if(!p)return;active=p;peer=null;contacts=[];unreadMap={};$('body').value='';renderQuickProfiles();epoch++;const e=epoch;$('profileButton').setAttribute('aria-label','Profilmenü: '+p.name);$('profileButton').title=p.name;$('initials').textContent=p.name.slice(0,2).toUpperCase();$('initials').hidden=false;$('avatar').hidden=true;$('avatar').src=root+'/avatar/'+p.id;$('menu').hidden=true;$('profileButton').setAttribute('aria-expanded','false');$('messages').replaceChildren();delete $('messages').dataset.signature;$('contacts').replaceChildren();$('peerName').textContent='Kontakt auswählen';updateDetails();$('body').disabled=$('submit').disabled=true;const c=await api('/contacts?profile='+p.id);if(e===epoch){contacts=c;renderContacts();if(profileStorageKey)localStorage.setItem(profileStorageKey,String(p.id))}}$('avatar').onload=()=>{$('avatar').hidden=false;$('initials').hidden=true};$('avatar').onerror=()=>{$('avatar').hidden=true;$('initials').hidden=false};$('search').oninput=renderContacts;$('profileButton').onclick=()=>{ $('menu').hidden=!$('menu').hidden;$('profileButton').setAttribute('aria-expanded',String(!$('menu').hidden))};async function refresh(){if(!peer||!active||busy)return;busy=true;const e=epoch;try{const rows=await api('/history/'+peer.id+'?profile='+active.id);if(e!==epoch)return;const m=$('messages');const signature=JSON.stringify(rows);if(m.dataset.signature===signature){ackVisible(rows);return;}const bottom=m.scrollHeight-m.scrollTop-m.clientHeight<100;m.dataset.signature=signature;m.replaceChildren();for(const r of rows){const own=active.members.includes(r.sender),p=own?active:peer;const row=document.createElement('div');row.className='msgrow'+(own?' own':'');row.id='message-'+r.id;const av=document.createElement('img');av.className='msgavatar';av.alt=p.name;const fallback=document.createElement('span');fallback.className='msginitial';fallback.textContent=p.name.slice(0,2).toUpperCase();av.onerror=()=>av.replaceWith(fallback);av.src=root+'/avatar/'+p.id;row.append(av);const wrap=document.createElement('div'),meta=document.createElement('div');meta.className='msgmeta';const name=document.createElement('strong');name.textContent=p.name;meta.append(name,document.createElement('br'));for(const t of r.types||p.types||[]){const tag=document.createElement('span');tag.className='msgtag';tag.textContent=types[t]||t;meta.append(tag)}const source=document.createElement('small');source.textContent='Gesendet über '+({video:'SAL Videos',social:'SAL Social',chat:'SAL Chat',music:'SAL Music'}[r.source_platform]||'Unbekannt');meta.append(source);const b=document.createElement('div');b.className='bubble'+(own?' mine':'');b.textContent=r.body;if(r.attachment){b.textContent='';renderAttachment(b,r.attachment)}const s=document.createElement('small');s.textContent=new Date(r.sent_at).toLocaleString('de-DE');if(own){const mark=document.createElement('span');mark.textContent=r.receipt?.delivered_at?' ✓✓':' ✓';mark.title=r.receipt?.read_at?'Gelesen':r.receipt?.delivered_at?'Zugestellt':'Gesendet';if(r.receipt?.read_at)mark.className='receiptRead';s.append(mark)}b.append(s);wrap.append(meta,b);messageActions(wrap,b,r,rows);row.append(wrap);m.append(row)}if(bottom)m.scrollTop=m.scrollHeight;ackVisible(rows)}finally{busy=false}}$('send').onsubmit=async e=>{e.preventDefault();if(!peer||!active)return;const current=epoch;const body=$('body').value;$('submit').disabled=true;try{await api('/history/'+peer.id+'?profile='+active.id,{method:'POST',body:JSON.stringify({body,reply_to:replyTarget,code:codeMode})});if(current===epoch){$('body').value='';clearCompose();await refresh()}}catch(e){err(e)}finally{if(current===epoch)$('submit').disabled=false}};async function init(){const d=await api('/profiles');profiles=d.profiles;profileStorageKey='sal-chat-active-'+d.owner;for(const p of profiles)button($('menu'),p.name,()=>choose(p).catch(err),p.types.map(t=>types[t]||t).join(' · '));applyPrefs();button($('menu'),'Profil bearbeiten',()=>openSettings('profile'));button($('menu'),'Chat-Einstellungen',()=>openSettings('layout'));link('SAL Connect','/SALChat/connect');if(d.admin)link('Administration','/SALChat/admin.html#users');button($('menu'),'Abmelden',async()=>{try{const r=await fetch('/SALChat/api.php?action=logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});if(!r.ok)throw Error('Abmeldung fehlgeschlagen');location.assign('/SALChat/index.html')}catch(e){err(e)}});const q=new URLSearchParams(location.search);if(q.get('source')==='video'){const entry=await api('/video-entry?channel='+encodeURIComponent(q.get('channel')||'0')+'&target='+encodeURIComponent(q.get('target')||'0'));const p=profiles.find(p=>p.id===entry.profile);if(!p)throw Error('Profil nicht berechtigt');await choose(p);if(entry.peer){const c=contacts.find(c=>c.id===entry.peer);if(!c)throw Error('Kontakt nicht verfügbar');peer=c;epoch++;$('peerName').textContent=c.name;updateDetails();$('body').disabled=$('submit').disabled=false;await refresh()}}else{await choose(profiles.find(p=>String(p.id)===localStorage.getItem(profileStorageKey))||profiles.find(p=>p.members.includes(d.active))||profiles[0])}}$('notify').onclick=async()=>{if(!('Notification' in window)){err(Error('Browser unterstützt keine Benachrichtigungen'));return;}const p=await Notification.requestPermission();$('notify').textContent=p==='granted'?'Benachrichtigungen aktiv':'Benachrichtigungen nicht erlaubt'};async function pollUnread(){if(!active)return;const id=active.id;const rows=await api('/unread?profile='+id);if(!active||active.id!==id)return;const first=noticeProfile!==id;noticeProfile=id;unreadMap={};let total=0;for(const r of rows){total+=Number(r.n);const c=contacts.find(c=>c.id===r.sender||(c.members||[]).includes(r.sender));if(c)unreadMap[c.id]=(unreadMap[c.id]||0)+Number(r.n);const k=id+':'+r.sender;if(!first&&Number(r.latest)>(noticeSeen[k]||0)&&document.hidden&&'Notification' in window&&Notification.permission==='granted'){try{new Notification('SAL Chat',{body:'Neue Nachricht für '+active.name,tag:'sal-chat-'+id})}catch(e){}}noticeSeen[k]=Number(r.latest)}$('unreadTotal').textContent=total?'('+total+')':'';document.title=total?'('+total+') SAL Chat':'SAL Chat';renderContacts()}
function updateDetails(){ $('info').disabled=!peer;$('detailName').textContent=peer?peer.name:'';$('detailTypes').textContent=peer?(peer.types||[]).map(t=>types[t]||t).join(' · '):'';if(!peer)toggleDetails(false);else{toggleDetails(true);loadDetails().catch(err)}}function toggleDetails(on){$('details').hidden=!on;document.querySelector('main').classList.toggle('details',on)}$('info').onclick=()=>toggleDetails($('details').hidden);$('closeDetails').onclick=()=>toggleDetails(false);
const prefs={layout:localStorage.getItem('sal-chat-layout')||'bubbles',font:localStorage.getItem('sal-chat-font')||'17',gap:localStorage.getItem('sal-chat-gap')||'14',width:localStorage.getItem('sal-chat-width')||'85',padding:localStorage.getItem('sal-chat-padding')||'12',family:localStorage.getItem('sal-chat-family')||'system-ui',weight:localStorage.getItem('sal-chat-weight')||'400'};function applyPrefs(){ $('messages').className=prefs.layout;$('messages').style.gap=prefs.gap+'px';document.documentElement.style.setProperty('--chat-font',prefs.font+'px');for(const [k,v] of Object.entries({'--bubble-width':prefs.width+'%','--bubble-padding':prefs.padding+'px','--chat-family':prefs.family,'--chat-weight':prefs.weight}))document.documentElement.style.setProperty(k,v);for(const [k,v] of Object.entries(prefs))localStorage.setItem('sal-chat-'+k,v)}
function openSettings(kind){closeMenu();$('settingsTitle').textContent=kind==='profile'?'Profil bearbeiten':'Chat-Einstellungen';$('settingsNav').replaceChildren();const entries=kind==='profile'?['Allgemein','Profilbild & Banner','Beschreibung','Kontaktdaten','Webseiten','Verknüpfungen','Synchronisation','Sicherheit','Privatsphäre']:['Nachrichtenlayout','Schrift & Abstände','Benachrichtigungen','Adressbücher'];for(const n of entries)button($('settingsNav'),n,()=>showSetting(n));showSetting(entries[0]);$('settings').showModal()}
function showSetting(n){for(const b of $('settingsNav').querySelectorAll('button'))b.classList.toggle('selected',b.textContent===n);const c=$('settingsContent');c.replaceChildren();const h=document.createElement('h3');h.textContent=n;c.append(h);if(n==='Nachrichtenlayout'){const grid=document.createElement('div');grid.className='layoutcards';for(const [v,t] of [['bubbles','Sprechblasen'],['compact','Kompakt'],['listlayout','Matrix-Stil']]){const b=document.createElement('button');const sample=document.createElement('div');sample.className='sample '+(v==='listlayout'?'list':v);for(const text of ['Hallo!','Alles gut 😊']){const span=document.createElement('span');span.textContent=text;sample.append(span)}b.append(sample,document.createTextNode(t+(prefs.layout===v?' ✓':'')));b.onclick=()=>{prefs.layout=v;applyPrefs();showSetting(n)};grid.append(b)}c.append(grid)}else if(n==='Schrift & Abstände'){const preview=document.createElement('div');preview.className='liveSample';for(const [txt,own] of [['Hallo! Wie geht es dir?',false],['Danke, mir geht es gut 😊',true]]){const bubble=document.createElement('div');bubble.className='bubble'+(own?' mine':'');bubble.textContent=txt;preview.append(bubble)}c.append(preview);for(const [k,label,min,max,unit] of [['font','Schriftgröße',12,40,' px'],['gap','Nachrichtenabstand',4,48,' px'],['width','Maximale Sprechblasenbreite',35,100,'%'],['padding','Sprechblasengröße (Innenabstand)',4,36,' px']]){const l=document.createElement('label'),out=document.createElement('span');l.textContent=label+': ';out.textContent=prefs[k]+unit;l.append(out);const input=document.createElement('input');input.type='range';input.min=min;input.max=max;input.value=prefs[k];input.oninput=()=>{prefs[k]=input.value;out.textContent=input.value+unit;applyPrefs()};l.append(input);c.append(l)}const label=document.createElement('label');label.textContent='Schriftart';const select=document.createElement('select');for(const f of ['system-ui','Arial','Verdana','Tahoma','Georgia','Times New Roman','Courier New'])select.add(new Option(f,f));select.value=prefs.family;select.onchange=()=>{prefs.family=select.value;applyPrefs()};label.append(select);c.append(label);const bold=document.createElement('label'),check=document.createElement('input');check.type='checkbox';check.checked=prefs.weight==='700';check.onchange=()=>{prefs.weight=check.checked?'700':'400';applyPrefs()};bold.append(check,document.createTextNode('Nachrichtentext fett anzeigen'));c.append(bold);button(c,'Standard wiederherstellen',()=>{Object.assign(prefs,{font:'17',gap:'14',width:'85',padding:'12',family:'system-ui',weight:'400'});applyPrefs();showSetting(n)})}else if(n==='Adressbücher'){addressSettings(c).catch(err)}else if(n==='Benachrichtigungen'){button(c,'Browser-Benachrichtigungen aktivieren',()=>$('notify').click())}else if(['Allgemein','Profilbild & Banner','Beschreibung','Kontaktdaten','Webseiten','Synchronisation'].includes(n)){editProfile(n,c).catch(err)}else{if(n==='Allgemein'||n==='Profilbild & Banner'){const hero=document.createElement('div');hero.className='profileHero';hero.textContent=active.name;const img=document.createElement('img');img.src=root+'/avatar/'+active.id;img.alt=active.name;img.onerror=()=>img.remove();hero.append(img);c.append(hero)}const p=document.createElement('p');p.textContent=n==='Verknüpfungen'?(active.types||[]).map(t=>types[t]||t).join(' · '):'Profilinformationen werden derzeit auf der Ursprungsplattform verwaltet.';c.append(p);const a=document.createElement('a');a.href=n==='Verknüpfungen'?'/SALChat/connect':'/SALChat/index.html';a.textContent=n==='Verknüpfungen'?'SAL Connect öffnen':'Bisherige Profilverwaltung öffnen';c.append(a)}}$('closeSettings').onclick=()=>$('settings').close();
async function editProfile(n,c){const id=active.id,d=await api('/edit-profile/'+id);if(!c.isConnected||active.id!==id)return;if(n==='Allgemein'){const hero=document.createElement('div');hero.className='editHero';const img=document.createElement('img');img.src=root+'/avatar/'+id;img.onerror=()=>img.remove();const name=document.createElement('strong');name.textContent=active.name;hero.append(img,name);c.append(hero)}const fields={'Allgemein':['title'],'Beschreibung':['short_description','about'],'Kontaktdaten':['contact_email','phone'],'Webseiten':['links','social_links']};const labels={title:'Anzeigename / Titel',short_description:'Kurzbeschreibung',about:'Über mich',contact_email:'Kontakt-E-Mail',phone:'Telefon',links:'Webseiten (eine URL pro Zeile)',social_links:'Social Media (eine URL pro Zeile)'};const status=document.createElement('p');const save=async data=>{try{await api('/edit-profile/'+id,{method:'POST',body:JSON.stringify(data)});status.textContent='Gespeichert';$('avatar').src=root+'/avatar/'+id+'?t='+Date.now();renderQuickProfiles()}catch(e){status.textContent=e.message}};if(fields[n]){const inputs={};for(const k of fields[n]){const l=document.createElement('label');l.textContent=labels[k];const i=document.createElement('textarea');i.style.width='100%';i.rows=k==='about'?5:2;i.value=Array.isArray(d[k])?d[k].join('\\n'):(d[k]||'');l.append(i);c.append(l);inputs[k]=i}button(c,'Speichern',()=>save({fields:Object.fromEntries(Object.entries(inputs).map(([k,i])=>[k,k.endsWith('links')?i.value.split('\\n').map(x=>x.trim()).filter(Boolean):i.value]))}))}else if(n==='Profilbild & Banner'){for(const slot of ['avatar','banner']){const l=document.createElement('label');l.textContent=slot==='avatar'?'Profilbild':'Banner';const img=document.createElement('img');img.style.cssText='display:block;max-width:100%;max-height:160px';img.src=root+'/edit-image/'+id+'/'+slot;img.onerror=()=>img.hidden=true;const i=document.createElement('input');i.type='file';i.accept='image/png,image/jpeg,image/webp';l.append(img,i);c.append(l);button(c,'Bild speichern',async()=>{const f=i.files[0];if(!f||f.size>26214400){status.textContent='Bild bis 25 MiB auswählen';return}const reader=new FileReader();reader.onload=()=>save({slot,image:reader.result.split(',')[1],mime:f.type});reader.readAsDataURL(f)});button(c,'Bild entfernen',()=>save({slot,remove:true}))}}else{const select=document.createElement('select');for(const m of d.sources)select.add(new Option(m.name+' · '+(types[m.external_platform]||'Benutzer'),m.id));c.append(select);const preview=document.createElement('div');preview.className='syncPreview';c.append(preview);const checks={};let available=[];const apply=button(c,'Auswahl übernehmen',async()=>{try{const copy=Object.keys(checks).filter(k=>checks[k].checked);if(!copy.length)return;await api('/live-import/'+id,{method:'POST',body:JSON.stringify({source:Number(select.value),copy})});status.textContent='Aktuelle Daten übernommen';$('avatar').src=root+'/avatar/'+id+'?t='+Date.now();renderQuickProfiles()}catch(e){status.textContent=e.message}});const load=async()=>{preview.replaceChildren();available=[];for(const k in checks){checks[k].disabled=true;checks[k].checked=false}try{const source=select.value;const result=await api('/live-import/'+id+'/'+source);if(select.value!==source)return;available=Object.keys(result);for(const k of available){if(!checks[k])continue;checks[k].disabled=false;const line=document.createElement('div');line.textContent=(labels[k]||k)+': '+(k==='avatar'||k==='banner'?'Bild verfügbar':String(result[k]));preview.append(line)}if(!available.length)preview.textContent='Keine importierbaren Daten verfügbar.'}catch(e){preview.textContent=e.message}};for(const k of ['avatar','banner','title','short_description','about','links','social_links']){const l=document.createElement('label'),i=document.createElement('input');i.type='checkbox';i.disabled=true;l.append(i,document.createTextNode(' '+(labels[k]||({avatar:'Profilbild',banner:'Titelbild'}[k])||k)));c.insertBefore(l,preview);checks[k]=i}select.onchange=load;button(c,'Aktuelle Daten abrufen',load);if(select.value)load();else preview.textContent='Keine verknüpften Plattformprofile.'}c.append(status)}

const emojis={Gesichter:'😀 😃 😄 😁 😂 🤣 😊 🥰 😍 😘 😎 🤔 😅 😢 😭 😴 🙃 😉 😇 😜 🤩 🥳',Herzen:'❤️ 🩷 🧡 💛 💚 💙 💜 🖤 🤍 💔 💕 💞',Gesten:'👍 👎 👏 🙌 🤝 ✌️ 👋 🙏 💪 👌 🫶 🤗',Tiere:'🐶 🐱 🐭 🐰 🦊 🐻 🐼 🦁 🦋',Symbole:'🌈 ✨ ⭐ 🔥 🎵 🎶 🎉 🎁 💯 ✅ ❌ 💬 🎤 🎧 🚀'};function emojiCategory(n){$('emojiGrid').replaceChildren();for(const e of emojis[n].split(' '))button($('emojiGrid'),e,()=>{const i=$('body');if(i.disabled)return;const pos=i.selectionStart??i.value.length;i.setRangeText(e,pos,i.selectionEnd??pos,'end');i.focus()})}for(const n of Object.keys(emojis))button($('emojiCats'),n,()=>emojiCategory(n));emojiCategory('Gesichter');$('emoji').onclick=()=>{$('emojiPanel').hidden=!$('emojiPanel').hidden};
let threadId=null,recorder=null;let replyTarget=null,codeMode=false;async function loadDetails(){clearCompose();const e=epoch;threadId=null;$('threadView').replaceChildren();$('filePreview').replaceChildren();$('detailAvatar').src=root+'/avatar/'+peer.id;$('coverImage').hidden=false;$('coverImage').onerror=()=>$('coverImage').hidden=true;$('coverImage').src=root+'/banner/'+peer.id;await loadThreads(e)}function chatPath(){return '?profile='+active.id+'&peer='+peer.id}async function loadThreads(e=epoch){const rows=await api('/threads'+chatPath());if(e!==epoch)return;$('threads').replaceChildren();for(const t of rows)button($('threads'),t.title,()=>openThread(t.id).catch(err))}async function openThread(id){const e=epoch;threadId=id;const d=await api('/threads/'+id+chatPath());if(e!==epoch||threadId!==id)return;const v=$('threadView');v.replaceChildren();const h=document.createElement('h4');h.textContent=d.title;v.append(h);for(const r of d.messages){const p=document.createElement('p');p.textContent=r.name+': '+r.body;v.append(p)}const i=document.createElement('input');i.placeholder='Antwort schreiben';v.append(i);button(v,'Antworten',async()=>{if(!i.value.trim())return;await api('/threads/'+id+chatPath(),{method:'POST',body:JSON.stringify({body:i.value})});await openThread(id)})}$('newThread').onclick=async()=>{if(!peer)return;const title=prompt('Titel des Threads');if(!title?.trim())return;try{const t=await api('/threads'+chatPath(),{method:'POST',body:JSON.stringify({title})});await loadThreads();await openThread(t.id)}catch(e){err(e)}};for(const [label,accept] of [['Bilder','image/*'],['Videos','video/*'],['Musik & Audio','audio/*'],['PDF','application/pdf'],['Text & Dateien','*/*']])button($('attachMenu'),label,()=>{$('fileInput').accept=accept;$('attachMenu').hidden=true;$('fileInput').click()});$('attach').onclick=()=>{if(peer)$('attachMenu').hidden=!$('attachMenu').hidden};async function uploadFile(f){if(!peer||!active)return;if(f.size>104857600)throw Error('Datei größer als 100 MiB');const e=epoch;const r=await fetch(root+'/files'+chatPath()+'&name='+encodeURIComponent(f.name),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});if(!r.ok){const d=await r.json();throw Error(d.detail||'Upload fehlgeschlagen')}if(e===epoch)await refresh()}$('fileInput').onchange=()=>{const f=$('fileInput').files[0];if(f)uploadFile(f).catch(err);$('fileInput').value=''};$('mic').onclick=async()=>{try{if(recorder&&recorder.state==='recording'){recorder.stop();return}if(!peer)return;const e=epoch;const stream=await navigator.mediaDevices.getUserMedia({audio:true});if(e!==epoch){stream.getTracks().forEach(t=>t.stop());return}const chunks=[];recorder=new MediaRecorder(stream);recorder.ondataavailable=x=>chunks.push(x.data);recorder.onstop=()=>{stream.getTracks().forEach(t=>t.stop());$('mic').textContent='🎙';if(e!==epoch)return;const ext=recorder.mimeType.includes('mp4')?'m4a':recorder.mimeType.includes('ogg')?'ogg':'webm';if(confirm('Sprachnachricht senden?'))uploadFile(new File(chunks,'Sprachnachricht.'+ext,{type:recorder.mimeType})).catch(err)};recorder.start();$('mic').textContent='⏹';setTimeout(()=>{if(recorder?.state==='recording'&&e===epoch)recorder.stop()},300000)}catch(e){err(e)}};function renderAttachment(b,a){const url=root+'/files/'+a.id+'?profile='+active.id;const link=document.createElement('a');link.href=url+'&download=1';link.textContent=a.name+' ('+Math.ceil(a.size/1024)+' KiB)';b.append(link);if(a.mime.startsWith('audio/')||a.mime.startsWith('video/')){const el=document.createElement(a.mime.startsWith('audio/')?'audio':'video');el.controls=true;el.preload='none';el.src=url;b.append(el)}else if(a.mime.startsWith('image/')){const el=document.createElement('img');el.src=url;el.alt=a.name;b.append(el)}else if(a.mime==='application/pdf')button(b,'PDF ansehen',()=>{toggleDetails(true);const f=document.createElement('iframe');f.src=url;f.title=a.name;$('filePreview').replaceChildren(f)});else if(a.mime==='text/plain')button(b,'Text ansehen',async()=>{const r=await fetch(url);if(!r.ok)return;const pre=document.createElement('pre');pre.textContent=(await r.text()).slice(0,100000);toggleDetails(true);$('filePreview').replaceChildren(pre)})}function clearCompose(){replyTarget=null;codeMode=false;const x=$('composeMode');if(x)x.hidden=true;}
const mode=document.createElement('button');mode.type='button';mode.id='composeMode';mode.hidden=true;mode.onclick=clearCompose;$('send').before(mode);const cb=document.createElement('button');cb.type='button';cb.textContent='</>';cb.title='Code senden';cb.onclick=()=>{codeMode=!codeMode;mode.hidden=!codeMode&&!replyTarget;mode.textContent='Code-Modus · ×';$('body').focus()};$('attach').before(cb);$('newThread').hidden=true;
let receiptBusy=false;async function ackVisible(rows){if(receiptBusy||!peer||!active)return;const incoming=rows.filter(r=>!active.members.includes(r.sender));const bounds=$('messages').getBoundingClientRect();const read=document.visibilityState==='visible'&&document.hasFocus()?incoming.filter(r=>{const el=$('message-'+r.id);if(!el)return false;const b=el.getBoundingClientRect();return b.bottom>bounds.top&&b.top<bounds.bottom}).map(r=>r.id):[];const delivered=incoming.filter(r=>!r.receipt?.delivered_at).map(r=>r.id);const unread=read.filter(id=>!incoming.find(r=>r.id===id)?.receipt?.read_at);if(!delivered.length&&!unread.length)return;receiptBusy=true;try{await api('/receipts'+chatPath(),{method:'POST',body:JSON.stringify({delivered,read:unread})})}catch(e){console.warn(e)}finally{receiptBusy=false}}
function messageActions(w,b,r,rows){if(r.extra?.is_code){b.replaceChildren();const pre=document.createElement('pre');pre.textContent=r.body;pre.style.whiteSpace='pre-wrap';pre.style.overflowWrap='anywhere';b.append(pre);button(b,'Kopieren',()=>navigator.clipboard.writeText(r.body).catch(err));}if(r.extra?.reply_to){const q=rows.find(x=>x.id===r.extra.reply_to);const quote=document.createElement('button');quote.type='button';quote.textContent='↪ '+(q?.body||'Nachricht #'+r.extra.reply_to).slice(0,160);quote.onclick=()=>$('message-'+r.extra.reply_to)?.scrollIntoView({block:'center'});b.prepend(quote)}const a=document.createElement('div');a.style.cssText='display:flex;flex-wrap:wrap;gap:4px';const react=async emoji=>{try{await api('/message/'+r.id+'/reaction'+chatPath(),{method:'POST',body:JSON.stringify({emoji})});await refresh()}catch(e){err(e)}};for(const n of r.reactions||[])button(a,n.emoji+' '+n.n,()=>react(n.emoji));const picker=document.createElement('div');picker.className='reactionPicker';picker.hidden=true;const smile=button(a,'☺',()=>{picker.hidden=!picker.hidden});const quick=document.createElement('div');picker.append(quick);for(const emoji of ['👍','❤️','😂','😮','😢','🙏'])button(quick,emoji,()=>{picker.hidden=true;react(emoji)});button(quick,'+',()=>{full.hidden=!full.hidden});const full=document.createElement('div');full.hidden=true;const search=document.createElement('input');search.placeholder='Emoji suchen';full.append(search);const grid=document.createElement('div');full.append(grid);const items=["👍", "❤️", "😂", "😮", "😢", "🙏", "🎉", "🔥", "👏", "😍", "🥰", "🤔", "😡", "👎", "💯", "😊", "😀", "😎", "😭", "💙", "🤝", "👋", "🙈", "😁", "🤣", "😅", "😉", "😴", "🤩", "😇", "💔", "✨", "🚀", "✅"];const names=['daumen','herz','lachen','überrascht','traurig','danke','party','feuer','applaus','liebe','liebe','denken','wut','daumen','hundert','lächeln'];function draw(){grid.replaceChildren();items.forEach((emoji,i)=>{if(!search.value||emoji.includes(search.value)||(names[i]||'').includes(search.value.toLowerCase()))button(grid,emoji,()=>{picker.hidden=true;react(emoji)})})}search.oninput=draw;draw();picker.append(full);a.append(picker);button(a,'↩',()=>{replyTarget=r.id;mode.hidden=false;mode.textContent='Antwort: '+r.body.slice(0,80)+' ×';$('body').focus()});button(a,'Thread'+(r.thread_count?' ('+r.thread_count+')':''),()=>openMessageThread(r.id).catch(err));w.append(a)}
async function openMessageThread(id){const e=epoch;const d=await api('/message/'+id+'/thread'+chatPath());if(e!==epoch)return;toggleDetails(true);const v=$('threadView');v.replaceChildren();$('filePreview').replaceChildren();button(v,'Thread schließen',()=>v.replaceChildren());const h=document.createElement('h4');h.textContent=d.root.body;v.append(h);for(const r of d.messages){const p=document.createElement('p');p.textContent=r.name+': '+r.body;v.append(p)}const i=document.createElement('textarea');i.placeholder='Im Thread antworten';v.append(i);button(v,'Antworten',async()=>{if(!i.value.trim()||e!==epoch)return;try{await api('/message/'+id+'/thread'+chatPath(),{method:'POST',body:JSON.stringify({body:i.value})});await openMessageThread(id);await refresh()}catch(e){err(e)}})}
init().then(pollUnread).catch(err);setInterval(()=>{refresh().catch(err);pollUnread().catch(err)},3000);


async function agencyBooks(){const d=await api('/addressbook-principal');if(!d.principal)throw Error('Kein SAL-Agency-Konto verknüpft.');const base='/SALCalendar/'+d.principal+'/';const r=await fetch(base,{method:'PROPFIND',credentials:'same-origin',headers:{Depth:'1','Content-Type':'application/xml'},body:'<d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>'});if(!r.ok)throw Error('SAL Agency: HTTP '+r.status+' – bitte im Backend anmelden.');const doc=new DOMParser().parseFromString(await r.text(),'application/xml');return Array.from(doc.getElementsByTagNameNS('DAV:','response')).filter(n=>n.getElementsByTagNameNS('urn:ietf:params:xml:ns:carddav','addressbook').length).map(n=>({url:new URL(n.getElementsByTagNameNS('DAV:','href')[0].textContent,location.origin).pathname,name:n.getElementsByTagNameNS('DAV:','displayname')[0]?.textContent||'Adressbuch'})).filter(b=>b.url.startsWith(base)&&b.url.endsWith('/'));}
function bookKey(){return 'sal-books-'+profileStorageKey}function bookPrefs(){try{return JSON.parse(localStorage.getItem(bookKey())||'{}')}catch{return {}}}
async function addressSettings(c){const books=await agencyBooks();const prefs=bookPrefs();for(const b of books){const l=document.createElement('label'),i=document.createElement('input');i.type='checkbox';i.checked=prefs[b.url]!==false;i.onchange=()=>{const p=bookPrefs();p[b.url]=i.checked;localStorage.setItem(bookKey(),JSON.stringify(p))};l.append(i,document.createTextNode(b.name));c.append(l)}if(!books.length)c.append(document.createTextNode('Keine Adressbücher vorhanden.'));}
function startContact(c){if(!contacts.some(x=>x.id===c.id))contacts.push(c);peer=c;epoch++;$('messages').replaceChildren();delete $('messages').dataset.signature;$('peerName').textContent=c.name;updateDetails();$('body').disabled=$('submit').disabled=false;renderContacts();refresh().catch(err)}
async function newChat(){const id=active.id;const dialog=document.createElement('dialog');dialog.style.cssText='width:min(580px,94vw);max-height:85vh;overflow:auto;border:0;border-radius:16px;padding:24px';document.body.append(dialog);dialog.onclose=()=>dialog.remove();button(dialog,'Schließen',()=>dialog.close());const h=document.createElement('h2');h.textContent='Neuer Chat';dialog.append(h);const q=document.createElement('input');q.placeholder='Name, E-Mail oder Telefonnummer';q.style.width='100%';dialog.append(q);const status=document.createElement('p'),list=document.createElement('div');dialog.append(status,list);dialog.showModal();const directory=await api('/contacts?directory=true&profile='+id);let books=[];try{books=(await agencyBooks()).filter(b=>bookPrefs()[b.url]!==false)}catch(e){status.textContent=e.message}let seq=0;async function draw(){const n=++seq;const term=q.value.trim();list.replaceChildren();for(const c of directory.filter(c=>c.name.toLowerCase().includes(term.toLowerCase()))){button(list,c.name,()=>{if(active.id!==id)return;dialog.close();startContact(c)})}for(const b of books){try{const r=await fetch('/agency/contacts/cache?'+new URLSearchParams({book:b.url,query:term,page:'1'}),{credentials:'same-origin'});if(!r.ok)throw Error('Adressbuch HTTP '+r.status);const d=await r.json();if(n!==seq||!dialog.open)return;const title=document.createElement('h3');title.textContent=b.name+' ('+d.total+')';list.append(title);for(const c of d.contacts){const row=document.createElement('div');row.style.cssText='display:flex;align-items:center;gap:8px;padding:8px;border-bottom:1px solid #ddd';const name=document.createElement('span');name.textContent=c.name;name.style.flex='1';row.append(name);button(row,'Link teilen',async()=>{const url=location.origin+'/SALChat/v1/connect/chat';if(navigator.share){try{await navigator.share({title:'SAL Chat',text:'Komm zu SAL Chat!',url})}catch(e){if(e.name!=='AbortError')err(e)}}else{await navigator.clipboard.writeText(url);status.textContent='Einladungslink kopiert.'}});list.append(row)}if(d.pages>1){const p=document.createElement('small');p.textContent='Weitere Kontakte über die Suche finden.';list.append(p)}}catch(e){status.textContent=e.message}}}q.oninput=()=>draw().catch(err);await draw();}

function installSidebars(){const main=document.querySelector('main');for(const [el,side] of [[main.querySelector('aside'),'left'],[$('details'),'right']]){const key='sal-width-'+side;const apply=v=>{const max=Math.max(180,Math.min(700,main.clientWidth-450));v=Math.max(180,Math.min(max,v));main.style.setProperty('--'+side+'-width',v+'px');return v};const saved=Number(localStorage.getItem(key));if(saved)apply(saved);const g=document.createElement('div');g.className='resizeGrip';g.style[side==='left'?'right':'left']='0';g.tabIndex=0;g.setAttribute('role','separator');g.setAttribute('aria-label','Seitenleistenbreite');g.onpointerdown=e=>{e.preventDefault();g.setPointerCapture(e.pointerId);const x=e.clientX,w=el.getBoundingClientRect().width;g.onpointermove=m=>localStorage.setItem(key,String(apply(w+(m.clientX-x)*(side==='left'?1:-1))));g.onpointerup=g.onpointercancel=()=>{g.onpointermove=null}};g.onkeydown=e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();localStorage.setItem(key,String(apply(el.getBoundingClientRect().width+(e.key==='ArrowRight'?10:-10)*(side==='left'?1:-1))))}};el.append(g)}}installSidebars();$('chatPlus').onclick=()=>{$('chatTools').hidden=!$('chatTools').hidden};button($('chatTools'),'Neuer Chat / Adressbuch',()=>{$('chatTools').hidden=true;newChat().catch(err)});button($('chatTools'),'Neue Kategorie',()=>{if(!active)return;const v=prompt('Name der Kategorie');if(!v||!v.trim())return;const d=navState();d.categories=d.categories||[];if(!d.categories.includes(v.trim()))d.categories.push(v.trim());saveNav(d)});button($('chatTools'),'Notiz an mich selbst (lokal)',()=>{if(!active)return;const k='sal-note-'+active.id;const v=prompt('Private Notiz auf diesem Browser',localStorage.getItem(k)||'');if(v!==null)localStorage.setItem(k,v)});
</script></html>'''
    return HTMLResponse(page.replace('NONCE',nonce),headers={'Content-Security-Policy':f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; media-src 'self'; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})


def owned_music_labels(conn, owner):
    subject=conn.execute('SELECT suite_subject FROM accounts WHERE id=%s',(owner,)).fetchone()['suite_subject']
    settings={r['key']:r['value'] for r in conn.execute('SELECT key,value FROM chat_settings').fetchall()}
    if not subject or not str(subject).isdigit(): raise HTTPException(403,'SAL Suite Anmeldung erforderlich.')
    base=settings.get('platform_music_url','').rstrip('/')
    key=settings.get('platform_music_key','')
    if not key or urlsplit(base).scheme!='https' or not urlsplit(base).hostname: raise HTTPException(503,'SAL Music API konfigurieren.')
    try:
        req=URLRequest(base+'/api/profile/v1/'+str(int(subject)),headers={'Authorization':'Bearer '+key,'Accept':'application/json'})
        with build_opener(NoProfileRedirect()).open(req,timeout=8) as response:
            labels=json.loads(response.read(1000000))['labels']
        return [{'id':r['id'],'name':r['name']} for r in labels if type(r['id']) is int and r['id']>0 and isinstance(r['name'],str) and r['name'].strip()]
    except Exception: raise HTTPException(502,'Labelprüfung in SAL Music fehlgeschlagen.')

@app.get('/v1/connect/music-labels')
def music_labels(request:Request):
    with db() as conn:
        owner,_=identity(conn,request)
        return owned_music_labels(conn,owner)

class LabelAuthorization(BaseModel):
    external_id:int=Field(gt=0)

@app.post('/v1/connect/music-labels')
def authorize_music_label(data:LabelAuthorization,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        owner,_=identity(conn,request)
        match=next((r for r in owned_music_labels(conn,owner) if r['id']==data.external_id),None)
        if not match: raise HTTPException(403,'Label nicht berechtigt.')
        row=conn.execute("INSERT INTO accounts(name,password_hash,suite_name,external_platform,external_id) VALUES (%s,'!',%s,'music_label',%s) ON CONFLICT(external_platform,external_id) DO UPDATE SET suite_name=excluded.suite_name RETURNING id",('identity:music_label:'+str(data.external_id),match['name'][:150],data.external_id)).fetchone()
        conn.execute('INSERT INTO chat_identity_access(owner,identity) VALUES (%s,%s) ON CONFLICT DO NOTHING',(owner,row['id']))
    return {'ok':True,'id':row['id']}

# Python identity administration. External credentials remain at their source.
from psycopg.errors import UniqueViolation, ForeignKeyViolation

ADMIN_LINKS = {'pair': ('connect_profile_pairs','video_id','social_id'), 'music': ('connect_artist_links','artist_id','target_id'), 'personal': ('connect_personal_links','target_id','owner_id')}

@app.get('/v1/connect/admin/identities/data')
def admin_identities_data(request: Request):
    with db() as conn:
        admin_owner(conn,request)
        rows=conn.execute('SELECT id,name,coalesce(suite_name,name) AS display,email,external_platform,suite_subject IS NOT NULL AS sso,password_hash <> %s AS has_password FROM accounts ORDER BY id',('!',)).fetchall()
        links=[]
        for kind,(table,a,b) in ADMIN_LINKS.items():
            links.extend(dict(r,kind=kind) for r in conn.execute(f'SELECT {a} AS a,{b} AS b FROM {table}').fetchall())
        return {'accounts':rows,'links':links}

class AdminEdit(BaseModel):
    name:str = Field(min_length=3,max_length=32)
    email:str = Field(default='',max_length=254)
    password:str = Field(default='',max_length=72)

@app.post('/v1/connect/admin/identities/account/{target}')
def admin_identity_edit(target:int,data:AdminEdit,request:Request):
    same_origin(request)
    try:
        with db(write=True) as conn:
            admin_owner(conn,request)
            row=conn.execute('SELECT * FROM accounts WHERE id=%s FOR UPDATE',(target,)).fetchone()
            if not row: raise HTTPException(404,'Konto nicht gefunden.')
            if row['external_platform'] or row['suite_subject'] or row['password_hash']=='!': raise HTTPException(409,'Dieses Konto wird auf seiner Ursprungsplattform verwaltet.')
            name=data.name.strip().lower(); email=data.email.strip().lower() or None
            if not re.fullmatch(r'[a-z0-9._-]{3,32}',name) or (email and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email)): raise HTTPException(400,'Benutzername oder E-Mail ungültig.')
            changed=email!=row['email']
            conn.execute('UPDATE accounts SET name=%s,email=%s,verified=CASE WHEN %s THEN false ELSE verified END WHERE id=%s',(name,email,changed,target))
            if changed: conn.execute('DELETE FROM chat_mail_tokens WHERE account_id=%s',(target,))
            if data.password:
                if len(data.password)<12 or len(data.password.encode())>72 or '\x00' in data.password: raise HTTPException(400,'Passwort: mindestens 12 Zeichen, maximal 72 Bytes.')
                import crypt
                hashed=crypt.crypt(data.password,crypt.mksalt(crypt.METHOD_BLOWFISH))
                if not hashed or not hashed.startswith('$2'): raise HTTPException(500,'Passwort konnte nicht sicher gespeichert werden.')
                conn.execute('UPDATE accounts SET password_hash=%s WHERE id=%s',(hashed,target))
                conn.execute('DELETE FROM chat_mail_tokens WHERE account_id=%s',(target,))
            if changed or data.password: conn.execute('DELETE FROM sessions WHERE account_id=%s',(target,))
    except UniqueViolation: raise HTTPException(409,'Benutzername oder E-Mail bereits vergeben.')
    return {'ok':True}

@app.delete('/v1/connect/admin/identities/link/{kind}/{target}')
def admin_identity_unlink(kind:str,target:int,request:Request):
    same_origin(request)
    if kind not in ADMIN_LINKS: raise HTTPException(404,'Verknüpfung unbekannt.')
    table,a,_=ADMIN_LINKS[kind]
    with db(write=True) as conn:
        admin_owner(conn,request)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        if not conn.execute(f'DELETE FROM {table} WHERE {a}=%s RETURNING {a}',(target,)).fetchone(): raise HTTPException(404,'Verknüpfung nicht gefunden.')
    return {'ok':True}

@app.delete('/v1/connect/admin/identities/account/{target}')
def admin_identity_delete(target:int,request:Request):
    same_origin(request)
    try:
        with db(write=True) as conn:
            owner=admin_owner(conn,request)
            if owner==target: raise HTTPException(409,'Eigenes Administratorkonto kann hier nicht gelöscht werden.')
            conn.execute('SELECT pg_advisory_xact_lock(739120)')
            row=conn.execute('SELECT id FROM accounts WHERE id=%s FOR UPDATE',(target,)).fetchone()
            if not row: raise HTTPException(404,'Konto nicht gefunden.')
            if conn.execute('SELECT 1 FROM messages WHERE sender=%s OR recipient=%s LIMIT 1',(target,target)).fetchone(): raise HTTPException(409,'Konto besitzt Nachrichten. Löschung zum Schutz der Verläufe gesperrt.')
            if conn.execute('SELECT 1 FROM sessions WHERE account_id=%s AND chat_admin=true AND expires>now()',(target,)).fetchone(): raise HTTPException(409,'Aktives Administratorkonto geschützt.')
            conn.execute('DELETE FROM accounts WHERE id=%s',(target,))
    except ForeignKeyViolation: raise HTTPException(409,'Konto besitzt weitere abhängige Daten.')
    return {'ok':True}

@app.get('/v1/connect/admin/identities',response_class=HTMLResponse)
def admin_identity_page(request:Request):
    with db() as conn: admin_owner(conn,request)
    nonce=secrets.token_urlsafe(24)
    page='''<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SAL Chat – Benutzerverwaltung</title><style>
body{font:15px system-ui;background:#edf3ef;color:#173b36;margin:0}header{background:#2a69c6;color:white;padding:20px}main{max-width:1200px;margin:auto;padding:24px}a{color:inherit}button,input{font:inherit;padding:9px;border:1px solid #cbd9d1;border-radius:8px;background:white;color:#173b36}button{cursor:pointer}table{width:100%;border-collapse:collapse;background:white}td,th{text-align:left;padding:14px;border-bottom:1px solid #dce5df;vertical-align:top}small{display:block;color:#56746a}td button{margin:3px;display:block}#status{white-space:pre-wrap}dialog{border:0;border-radius:12px;padding:24px;max-width:90vw}label{display:block;margin:10px 0}label input{display:block;width:95%}.scroll{overflow:auto}.danger{color:#a12727} #cover{height:115px;background:#2a69c6;border-radius:12px;overflow:hidden}#coverImage{width:100%;height:100%;object-fit:cover}#detailAvatar{display:block;width:76px;height:76px;border:4px solid white;border-radius:50%;object-fit:cover;background:#dceaff;margin:-38px auto 0;position:relative}#detailName,#detailTypes{text-align:center}#attachMenu{position:absolute;bottom:65px;right:85px;background:white;padding:10px;box-shadow:0 4px 20px #0003;z-index:6;border-radius:12px}#attachMenu button{display:block;width:100%;margin:4px 0}#fileInput[hidden],#attachMenu[hidden]{display:none}#filePreview iframe{width:100%;height:420px;border:0}.bubble audio,.bubble video,.bubble img{max-width:100%;width:280px}.bubble img{height:auto}#threadView{overflow-wrap:anywhere}#threadView input{margin-top:8px}</style><header><strong>SAL Chat · Administration</strong></header><main><p><a href="/SALChat/">Chat</a> · <a href="/SALChat/admin.html#general">Allgemeine Einstellungen</a> · <a href="/SALChat/admin.html#groups">Gruppenverwaltung</a> · <a href="/SALChat/admin.html#rights">Rechteverwaltung</a> · <a href="/SALChat/admin.html#portals">Portale und APIs</a> · <a href="/SALChat/admin.html#social">Social Login / SSO</a></p><h1>Benutzerverwaltung</h1><p>Verknüpfte Identitäten werden gemeinsam angezeigt. Änderungen betreffen nur SAL Chat.</p><input id="search" placeholder="Benutzer oder Profil suchen"><p id="status" role="status"></p><div class="scroll"><table><thead><tr><th>Identität</th><th>Profile und Konten</th><th>Verknüpfungen</th></tr></thead><tbody id="rows"></tbody></table></div></main><dialog id="edit"><form id="form"><h2>Lokales Konto bearbeiten</h2><label>Benutzername<input id="name" required></label><label>E-Mail<input id="email" type="email"></label><label>Neues Passwort (optional)<input id="password" type="password" autocomplete="new-password" minlength="12"></label><p>E-Mail-Änderungen erfordern erneute Bestätigung.</p><button>Speichern</button> <button type="button" id="cancel">Abbrechen</button></form></dialog><script nonce="NONCE">
const $=id=>document.getElementById(id),root='/SALChat/v1/connect/admin/identities';let data,editing;const types={video:'Channel',social:'Fanpage',music:'Artist',music_label:'Label'};function el(tag,text,parent){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n}function btn(parent,text,fn){const b=el('button',text,parent);b.onclick=()=>Promise.resolve().then(fn).catch(error);return b}function error(e){$('status').textContent=e.message}async function api(path,method='GET',body){const r=await fetch(root+path,{method,headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'Anfrage fehlgeschlagen');return d}async function load(){data=await api('/data');render()}function render(){const rows=$('rows');rows.replaceChildren();const map=new Map(data.accounts.map(a=>[a.id,a])),seen=new Set();for(const a of data.accounts){if(seen.has(a.id))continue;const ids=new Set([a.id]);let changed=true;while(changed){changed=false;for(const l of data.links)if(ids.has(l.a)||ids.has(l.b)){for(const id of [l.a,l.b])if(!ids.has(id)){ids.add(id);changed=true}}}for(const id of ids)seen.add(id);const members=[...ids].map(id=>map.get(id)).filter(Boolean);if(!members.some(m=>(m.display+' '+m.name+' '+(m.email||'')).toLowerCase().includes($('search').value.toLowerCase())))continue;const tr=el('tr','',rows),title=el('td','',tr),profiles=el('td','',tr),links=el('td','',tr);el('strong',(members.find(m=>!m.external_platform)||members.find(m=>m.external_platform==='video')||a).display,title);el('small',members.length+' Profil(e)',title);for(const m of members){el('strong',m.display+' · '+(types[m.external_platform]||'Benutzer'),profiles);el('small','#'+m.id+(m.email?' · '+m.email:''),profiles);if(!m.external_platform&&!m.sso&&m.has_password)btn(profiles,'Bearbeiten',()=>{editing=m.id;$('name').value=m.name;$('email').value=m.email||'';$('password').value='';$('edit').showModal()});else el('small','Zugangsdaten auf Ursprungsplattform verwalten',profiles);btn(profiles,'Löschen',async()=>{if(confirm('SAL-Chat-Identität '+m.display+' löschen? Verknüpfungen können entfallen.')){await api('/account/'+m.id,'DELETE');await load()}}).className='danger'}for(const l of data.links.filter(l=>ids.has(l.a)&&ids.has(l.b))){el('small',(map.get(l.a)?.display||l.a)+' ('+(types[map.get(l.a)?.external_platform]||'Benutzer')+') ↔ '+(map.get(l.b)?.display||l.b)+' ('+(types[map.get(l.b)?.external_platform]||'Benutzer')+')',links);btn(links,'Trennen',async()=>{if(confirm('Diese Verknüpfung trennen? Nachrichten bleiben erhalten.')){await api('/link/'+l.kind+'/'+l.a,'DELETE');await load()}})}}} $('search').oninput=render;$('cancel').onclick=()=>$('edit').close();$('form').onsubmit=async e=>{e.preventDefault();try{await api('/account/'+editing,'POST',{name:$('name').value,email:$('email').value,password:$('password').value});$('edit').close();await load()}catch(e){error(e);alert(e.message)}};load().catch(error);
</script></html>'''
    return HTMLResponse(page.replace('NONCE',nonce),headers={'Content-Security-Policy':f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"})


@app.get('/v1/connect/chat/video-entry')
def video_entry(request: Request, channel: int = Query(0, ge=0), target: int = Query(0, ge=0)):
    with db() as conn:
        owner, active = identity(conn, request)
        profiles = grouped_profiles(conn, owner)
        if not channel:
            raise HTTPException(400, 'Bitte zuerst einen Channel in SAL Videos auswählen.')
        row = conn.execute("SELECT id FROM accounts WHERE external_platform='video' AND external_id=%s", (channel,)).fetchone()
        group = next((p for p in profiles if row and row['id'] in p['members']), None)
        if not group:
            raise HTTPException(403, 'Channel zuerst über SAL Connect autorisieren.')
        peer = None
        if target:
            row = conn.execute("SELECT id FROM accounts WHERE external_platform='video' AND external_id=%s", (target,)).fetchone()
            if not row:
                raise HTTPException(404, 'Empfänger ist noch nicht in SAL Chat registriert.')
            peer = contact_group(conn, row['id'])[0]
            if peer in group['members']:
                raise HTTPException(400, 'Eigenes Profil.')
        return {'profile':group['id'], 'peer':peer}


# Trusted server-to-server Video client. Never expose the platform key to browsers.
class VideoChatInput(BaseModel):
    subject: int = Field(gt=0)
    channel: int = Field(gt=0)
    peer: int = Field(default=0, ge=0)
    body: str = Field(default='', max_length=2000)
    personal: bool = False
    peer_subject: int = Field(default=0, ge=0)

@app.post('/internal/client/{platform}/{operation}')
def video_client(platform: str, operation: str, data: VideoChatInput, request: Request):
    if platform not in ('video','social'): raise HTTPException(404)
    import hmac
    with db(write=True) as conn:
        setting=conn.execute("SELECT value FROM chat_settings WHERE key=%s",('platform_'+platform+'_key',)).fetchone()
        key=setting['value'] if setting else ''
        if not key or not hmac.compare_digest(request.headers.get('authorization',''), 'Bearer '+key):
            raise HTTPException(401,'Video API-Key ungültig.')
        owner=conn.execute('SELECT id FROM accounts WHERE suite_subject=%s',(str(data.subject),)).fetchone()
        source=conn.execute("SELECT id FROM accounts WHERE external_platform=%s AND external_id=%s",(platform,data.channel)).fetchone()
        if platform=='social' and data.personal: source=owner
        if not owner or not source: raise HTTPException(403,'Channel zuerst in SAL Connect autorisieren.')
        owner=owner['id']
        g=next((x for x in grouped_profiles(conn,owner) if source['id'] in x['members']),None)
        if not g: raise HTTPException(403,'Channel nicht autorisiert.')
        ids=g['members']
        conn.execute('CREATE TABLE IF NOT EXISTS video_client_reads (identity_id BIGINT NOT NULL, message_id BIGINT NOT NULL, PRIMARY KEY(identity_id,message_id))')
        def thread(peers):
            return conn.execute('SELECT id,sender,recipient,body,sent_at FROM messages WHERE (sender=ANY(%s) AND recipient=ANY(%s)) OR (recipient=ANY(%s) AND sender=ANY(%s)) ORDER BY id DESC LIMIT 200',(ids,peers,ids,peers)).fetchall()
        message_metadata(conn)
        def message(r):
            from datetime import timezone
            dt=r['sent_at']; dt=dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            meta=decorate_message(conn,r)
            return {'id':r['id'],'is_mine':r['sender'] in ids,'body':r['body'],'time_label':dt.strftime('%H:%M'),'sent_at':dt.isoformat(),'source_platform':meta['source_platform'],'types':meta['types']}
        if operation=='contacts':
            result=[]
            for row in conn.execute("SELECT id,external_id FROM accounts WHERE external_platform=%s AND external_id IS NOT NULL ORDER BY id",(platform,)).fetchall():
                peers=contact_group(conn,row['id'])
                if set(ids)&set(peers): continue
                rows=thread(peers); last=message(rows[0]) if rows else None
                unread=conn.execute('SELECT count(*) AS n FROM messages m WHERE m.sender=ANY(%s) AND m.recipient=ANY(%s) AND NOT EXISTS (SELECT 1 FROM video_client_reads r WHERE r.identity_id=ANY(%s) AND r.message_id=m.id)',(peers,ids,ids)).fetchone()['n']
                result.append({'id':row['external_id'],'last':last,'unread_count':unread})
            if platform=='social':
                for row in conn.execute('SELECT id,suite_subject FROM accounts WHERE suite_subject IS NOT NULL').fetchall():
                    if not str(row['suite_subject']).isdigit(): continue
                    peers=contact_group(conn,row['id'])
                    if set(ids)&set(peers): continue
                    rows=thread(peers)
                    unread=conn.execute('SELECT count(*) AS n FROM messages m WHERE m.sender=ANY(%s) AND m.recipient=ANY(%s) AND NOT EXISTS (SELECT 1 FROM video_client_reads r WHERE r.identity_id=ANY(%s) AND r.message_id=m.id)',(peers,ids,ids)).fetchone()['n']
                    result.append({'subject':int(row['suite_subject']),'last':message(rows[0]) if rows else None,'unread_count':unread})
            return {'channels':result}
        target=conn.execute("SELECT id FROM accounts WHERE external_platform=%s AND external_id=%s",(platform,data.peer)).fetchone()
        if platform=='social' and data.peer_subject:
            target=conn.execute('SELECT id FROM accounts WHERE suite_subject=%s',(str(data.peer_subject),)).fetchone()
        if not target: raise HTTPException(404,'Zielprofil noch nicht autorisiert.')
        peers=contact_group(conn,target['id'])
        if set(ids)&set(peers): raise HTTPException(400,'Eigenes Profil.')
        if operation=='history':
            rows=thread(peers)
            for r in rows:
                if r['recipient'] in ids:
                    conn.execute('INSERT INTO video_client_reads(identity_id,message_id) VALUES (%s,%s) ON CONFLICT DO NOTHING',(r['recipient'],r['id']))
            return {'ok':True,'messages':[message(r) for r in reversed(rows)]}
        if operation=='send':
            if not data.body.strip(): raise HTTPException(400,'Nachricht leer.')
            if conn.execute('SELECT 1 FROM accounts a JOIN chat_groups g ON g.id=a.group_id WHERE a.id=%s AND NOT g.can_send',(owner,)).fetchone(): raise HTTPException(403,'Deine Gruppe darf nur lesen.')
            r=conn.execute('INSERT INTO messages(sender,recipient,body) VALUES (%s,%s,%s) RETURNING id,sender,recipient,body,sent_at',(g['id'],peers[0],data.body.strip())).fetchone()
            conn.execute('INSERT INTO message_origins VALUES (%s,%s)',(r['id'],platform))
            return {'ok':True,'message':message(r)}
        raise HTTPException(404)

@app.get('/v1/connect/chat/unread')
def web_unread(request:Request,profile:int):
    with db(write=True) as conn:
        _,g=selected_group(conn,request,profile)
        conn.execute('CREATE TABLE IF NOT EXISTS video_client_reads (identity_id BIGINT NOT NULL, message_id BIGINT NOT NULL, PRIMARY KEY(identity_id,message_id))')
        rows=conn.execute('SELECT sender,count(*) AS n,max(id) AS latest FROM messages m WHERE recipient=ANY(%s) AND NOT sender=ANY(%s) AND NOT EXISTS (SELECT 1 FROM video_client_reads r WHERE r.identity_id=ANY(%s) AND r.message_id=m.id) GROUP BY sender',(g['members'],g['members'],g['members'])).fetchall()
        return rows

class ProfileEditInput(BaseModel):
    fields: dict = Field(default_factory=dict)
    slot: str = ''
    image: str = Field(default='',max_length=34952536)
    mime: str = ''
    remove: bool = False
    source: int = 0
    copy: list[str] = Field(default_factory=list)

PROFILE_FIELDS={'title','short_description','about','contact_email','phone','links','social_links'}
@app.get('/v1/connect/chat/edit-profile/{profile}')
def edit_profile_get(profile:int,request:Request):
    with db() as conn:
        _,g=selected_group(conn,request,profile)
        r=conn.execute('SELECT channel FROM accounts WHERE id=%s',(g['id'],)).fetchone()
        c=r['channel'] or {}; out={k:c[k] for k in PROFILE_FIELDS if k in c}
        out.setdefault('title',g['name'])
        out['sources']=conn.execute('SELECT id,coalesce(suite_name,name) AS name,external_platform FROM accounts WHERE id=ANY(%s) AND external_platform IS NOT NULL',(g['members'],)).fetchall()
        return out

@app.get('/v1/connect/chat/edit-image/{profile}/{slot}')
def edit_image(profile:int,slot:str,request:Request):
    from fastapi.responses import Response
    if slot not in ('avatar','banner'): raise HTTPException(400)
    with db() as conn:
        _,g=selected_group(conn,request,profile)
        r=conn.execute('SELECT mime,content FROM chat_images WHERE account_id=%s AND slot=%s',(g['id'],slot)).fetchone()
    if not r or r['mime'] not in ('image/jpeg','image/png','image/webp'): raise HTTPException(404)
    return Response(base64.b64decode(r['content']),media_type=r['mime'],headers={'X-Content-Type-Options':'nosniff'})

@app.post('/v1/connect/chat/edit-profile/{profile}')
def edit_profile_save(profile:int,data:ProfileEditInput,request:Request):
    same_origin(request)
    with db(write=True) as conn:
        _,g=selected_group(conn,request,profile); target=g['id']; fields=dict(data.fields)
        if data.source:
            if data.source not in g['members'] or data.source==target: raise HTTPException(403)
            src=conn.execute('SELECT channel,coalesce(suite_name,name) AS name FROM accounts WHERE id=%s',(data.source,)).fetchone(); c=src['channel'] or {}
            for k in data.copy:
                if k in PROFILE_FIELDS and k in c: fields[k]=c[k]
                elif k=='title': fields[k]=src['name']
                elif k in ('avatar','banner'):
                    conn.execute('INSERT INTO chat_images(account_id,slot,mime,content) SELECT %s,slot,mime,content FROM chat_images WHERE account_id=%s AND slot=%s ON CONFLICT(account_id,slot) DO UPDATE SET mime=excluded.mime,content=excluded.content',(target,data.source,k))
        for k,v in fields.items():
            if k not in PROFILE_FIELDS: raise HTTPException(400,'Unbekanntes Feld')
            if k in ('links','social_links'):
                if not isinstance(v,list) or len(v)>8 or any(not isinstance(x,str) or len(x)>2000 or urlsplit(x).scheme not in ('http','https') or not urlsplit(x).hostname for x in v): raise HTTPException(400,'Ungültige Links')
            elif not isinstance(v,str) or len(v)> (5000 if k=='about' else 500): raise HTTPException(400,'Ungültiger Text')
        if fields: conn.execute("UPDATE accounts SET channel=coalesce(channel,'{}'::jsonb)||%s::jsonb WHERE id=%s",(json.dumps(fields),target))
        if data.slot:
            if data.slot not in ('avatar','banner'): raise HTTPException(400)
            if data.remove: conn.execute('DELETE FROM chat_images WHERE account_id=%s AND slot=%s',(target,data.slot))
            else:
                try: raw=base64.b64decode(data.image,validate=True)
                except ValueError: raise HTTPException(400,'Ungültiges Bild')
                valid=(data.mime=='image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or (data.mime=='image/jpeg' and raw.startswith(b'\xff\xd8\xff')) or (data.mime=='image/webp' and raw[:4]==b'RIFF' and raw[8:12]==b'WEBP')
                if not valid or len(raw)>26214400: raise HTTPException(400,'Ungültiges Bild oder größer als 25 MiB')
                conn.execute('INSERT INTO chat_images(account_id,slot,mime,content) VALUES (%s,%s,%s,%s) ON CONFLICT(account_id,slot) DO UPDATE SET mime=excluded.mime,content=excluded.content',(target,data.slot,data.mime,data.image))
    return {'ok':True}


# Live import uses only administrator-configured HTTPS origins and verified owned profiles.
def live_source(profile,source,request):
    with db() as conn:
        owner,g=selected_group(conn,request,profile)
        if source not in g['members']: raise HTTPException(403)
        row=conn.execute('SELECT external_platform,external_id FROM accounts WHERE id=%s',(source,)).fetchone()
        subject=conn.execute('SELECT suite_subject FROM accounts WHERE id=%s',(owner,)).fetchone()['suite_subject']
        settings={r['key']:r['value'] for r in conn.execute('SELECT key,value FROM chat_settings').fetchall()}
    platform=row['external_platform']; external=int(row['external_id'])
    if platform not in ('music','music_label','video','social','social_user') or not str(subject).isdigit(): raise HTTPException(403)
    service={'music_label':'music','social_user':'social'}.get(platform,platform)
    base=settings.get('platform_'+service+'_url','').rstrip('/'); key=settings.get('platform_'+service+'_key','')
    if not key or urlsplit(base).scheme!='https' or not urlsplit(base).hostname: raise HTTPException(503,'Plattform-API konfigurieren.')
    try:
        req=URLRequest(base+'/api/profile/v1/'+str(int(subject)),headers={'Authorization':'Bearer '+key,'Accept':'application/json'})
        with build_opener(NoProfileRedirect()).open(req,timeout=8) as response: payload=json.loads(response.read(1000000))
        entry=payload.get('personal') if platform=='social_user' else next((x for x in payload[{'music':'artists','music_label':'labels','video':'channels','social':'pages'}[platform]] if x['id']==external),None)
    except Exception: raise HTTPException(502,'Profil-API nicht erreichbar oder ungültig.')
    if not entry or entry.get('id')!=external: raise HTTPException(403,'Profil nicht mehr autorisiert.')
    out={}; images={}
    for k in PROFILE_FIELDS:
        v=entry.get(k)
        if k=='title': v=entry.get('title') or entry.get('name')
        if isinstance(v,str) and k not in ('links','social_links') and len(v)<=(5000 if k=='about' else 500): out[k]=v
        elif k in ('links','social_links') and isinstance(v,list) and len(v)<=8 and all(isinstance(x,str) and len(x)<=2000 and urlsplit(x).scheme in ('http','https') and urlsplit(x).hostname for x in v): out[k]=v
    for slot in ('avatar','banner'):
        if service=='video':
            if entry.get(slot): images[slot]=base.removesuffix('/SALVideos')+'/SALVideos/channels/'+str(external)+'/'+slot
        else:
            filename=entry.get(('profile_image_filename' if slot=='avatar' else 'banner_image_filename') if service=='music' else slot)
            if isinstance(filename,str) and re.fullmatch(r'[A-Za-z0-9_-]+\.(?:png|jpg|jpeg|webp)',filename,re.I): images[slot]=base+('/media/' if service=='music' else '/static/uploads/')+filename
    return out,images

@app.get('/v1/connect/chat/live-import/{profile}/{source}')
def live_preview(profile:int,source:int,request:Request):
    fields,images=live_source(profile,source,request)
    return {**fields,**{k:True for k in images}}

@app.post('/v1/connect/chat/live-import/{profile}')
def live_import(profile:int,data:ProfileEditInput,request:Request):
    same_origin(request)
    fields,images=live_source(profile,data.source,request)
    if not data.copy or any(k not in fields and k not in images for k in data.copy): raise HTTPException(400,'Feld nicht verfügbar.')
    downloaded={}
    for slot in set(data.copy)&images.keys():
        try:
            with build_opener(NoProfileRedirect()).open(URLRequest(images[slot],headers={'Accept':'image/png,image/jpeg,image/webp','User-Agent':'SAL-Chat/0.4'}),timeout=30) as response: raw=response.read(26214401)
            mime='image/png' if raw.startswith(bytes.fromhex('89504e470d0a1a0a')) else 'image/jpeg' if raw.startswith(bytes.fromhex('ffd8ff')) else 'image/webp' if raw[:4]==b'RIFF' and raw[8:12]==b'WEBP' else ''
            if len(raw)>26214400: raise HTTPException(413,'Bild größer als 25 MiB.')
            if not mime: raise HTTPException(415,'Bildformat nicht unterstützt oder Bildadresse liefert kein Bild.')
            downloaded[slot]=(mime,base64.b64encode(raw).decode())
        except HTTPException: raise
        except Exception as exc:
            from urllib.error import HTTPError
            if isinstance(exc, HTTPError): raise HTTPException(502,f'Bildserver meldet HTTP {exc.code}. Bitte Plattform-URL prüfen.')
            raise HTTPException(502,'Bildserver nicht erreichbar oder Zeitlimit überschritten.')
    with db(write=True) as conn:
        _,g=selected_group(conn,request,profile)
        if data.source not in g['members']: raise HTTPException(403)
        target=g['id']; chosen={k:fields[k] for k in data.copy if k in fields}
        if chosen: conn.execute("UPDATE accounts SET channel=coalesce(channel,'{}'::jsonb)||%s::jsonb WHERE id=%s",(json.dumps(chosen),target))
        for slot,(mime,content) in downloaded.items(): conn.execute('INSERT INTO chat_images(account_id,slot,mime,content) VALUES (%s,%s,%s,%s) ON CONFLICT(account_id,slot) DO UPDATE SET mime=excluded.mime,content=excluded.content',(target,slot,mime,content))
    return {'ok':True}

# Phase 5: private attachments and conversation threads.
from pathlib import Path
from uuid import uuid4
from fastapi.responses import FileResponse, Response
import mimetypes

@app.on_event('startup')
def multimedia_init():
    with db(write=True) as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS chat_files(id TEXT PRIMARY KEY,message_id BIGINT UNIQUE NOT NULL,name TEXT NOT NULL,mime TEXT NOT NULL,size BIGINT NOT NULL,content BYTEA NOT NULL);
        CREATE TABLE IF NOT EXISTS chat_threads(id BIGSERIAL PRIMARY KEY,a BIGINT NOT NULL,b BIGINT NOT NULL,title TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chat_thread_messages(id BIGSERIAL PRIMARY KEY,thread_id BIGINT NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,sender BIGINT NOT NULL,body TEXT NOT NULL,sent_at TIMESTAMPTZ DEFAULT now())''')

def with_attachment(conn,row):
    row['attachment']=conn.execute('SELECT id,name,mime,size FROM chat_files WHERE message_id=%s',(row['id'],)).fetchone()
    row['extra']=conn.execute('SELECT reply_to,is_code FROM chat_message_extra WHERE message_id=%s',(row['id'],)).fetchone()
    row['reactions']=conn.execute('SELECT emoji,count(*) AS n,array_agg(actor) AS actors FROM chat_reactions WHERE message_id=%s GROUP BY emoji ORDER BY emoji',(row['id'],)).fetchall()
    row['receipt']=conn.execute('SELECT delivered_at,read_at FROM chat_receipts WHERE message_id=%s',(row['id'],)).fetchone()
    row['thread_count']=conn.execute('SELECT count(*) AS n FROM chat_message_replies WHERE message_id=%s',(row['id'],)).fetchone()['n']
    return row

def conversation(conn,request,profile,peer,write=False):
    owner,g=selected_group(conn,request,profile); peers=contact_group(conn,peer)
    if set(g['members'])&set(peers): raise HTTPException(400,'Eigenes Profil.')
    if write and conn.execute('SELECT 1 FROM accounts a JOIN chat_groups g ON g.id=a.group_id WHERE a.id=%s AND NOT g.can_send',(owner,)).fetchone(): raise HTTPException(403,'Nur Lesen erlaubt.')
    return g,peers

@app.get('/v1/connect/chat/banner/{profile}')
def peer_banner(profile:int,request:Request):
    with db() as conn:
        identity(conn,request); members=contact_group(conn,profile)
        r=conn.execute("SELECT mime,content FROM chat_images WHERE account_id=ANY(%s) AND slot='banner' ORDER BY (account_id=%s) DESC LIMIT 1",(members,profile)).fetchone()
    if not r or r['mime'] not in ('image/png','image/jpeg','image/webp','image/gif'): raise HTTPException(404)
    return Response(base64.b64decode(r['content']),media_type=r['mime'],headers={'X-Content-Type-Options':'nosniff'})

@app.post('/v1/connect/chat/files')
async def upload_attachment(request:Request,profile:int,peer:int,name:str=Query(max_length=255)):
    same_origin(request)
    with db() as conn: conversation(conn,request,profile,peer,True)
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>104857600: raise HTTPException(413,'Datei größer als 100 MiB.')
        raw.extend(chunk)
    if not raw: raise HTTPException(400,'Leere Datei.')
    name=Path(name.replace(chr(92),'/')).name
    if not name or any(ord(c)<32 for c in name): raise HTTPException(400,'Ungültiger Dateiname.')
    ext=Path(name).suffix.lower(); mime={'.mp3':'audio/mpeg','.wav':'audio/wav','.ogg':'audio/ogg','.m4a':'audio/mp4','.webm':'audio/webm' if name.startswith('Sprachnachricht.') else 'video/webm','.mp4':'video/mp4','.pdf':'application/pdf','.txt':'text/plain','.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.gif':'image/gif'}.get(ext,'application/octet-stream')
    fid=uuid4().hex
    with db(write=True) as conn:
        g,peers=conversation(conn,request,profile,peer,True); message_metadata(conn)
        r=conn.execute('INSERT INTO messages(sender,recipient,body) VALUES (%s,%s,%s) RETURNING id',(g['id'],peers[0],'Datei: '+name)).fetchone()
        conn.execute('INSERT INTO message_origins VALUES (%s,%s)',(r['id'],'chat'))
        conn.execute('INSERT INTO chat_files VALUES (%s,%s,%s,%s,%s,%s)',(fid,r['id'],name,mime,len(raw),bytes(raw)))
    return {'id':fid}

@app.get('/v1/connect/chat/files/{fid}')
def get_attachment(fid:str,request:Request,profile:int,download:bool=False):
    from urllib.parse import quote
    with db() as conn:
        _,g=selected_group(conn,request,profile)
        r=conn.execute('SELECT f.* FROM chat_files f JOIN messages m ON m.id=f.message_id WHERE f.id=%s AND (m.sender=ANY(%s) OR m.recipient=ANY(%s))',(fid,g['members'],g['members'])).fetchone()
    if not r: raise HTTPException(404)
    raw=bytes(r['content']); headers={'X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'; sandbox",'Content-Disposition':('attachment' if download or r['mime']=='application/octet-stream' else 'inline')+"; filename*=UTF-8''"+quote(r['name']),'Accept-Ranges':'bytes'}
    rng=request.headers.get('range',''); match=re.fullmatch(r'bytes=(\d*)-(\d*)',rng)
    if match:
        a,b=match.groups(); start=int(a) if a else max(0,len(raw)-int(b or 0)); end=min(len(raw)-1,int(b)) if a and b else len(raw)-1
        if start>end: return Response(status_code=416,headers={'Content-Range':f'bytes */{len(raw)}'})
        headers['Content-Range']=f'bytes {start}-{end}/{len(raw)}'; return Response(raw[start:end+1],206,headers,media_type=r['mime'])
    return Response(raw,media_type=r['mime'],headers=headers)

class ThreadTitle(BaseModel):
    title:str=Field(min_length=1,max_length=150)

def thread_access(conn,request,profile,peer,tid,write=False):
    g,peers=conversation(conn,request,profile,peer,write)
    r=conn.execute('SELECT * FROM chat_threads WHERE id=%s AND ((a=ANY(%s) AND b=ANY(%s)) OR (b=ANY(%s) AND a=ANY(%s)))',(tid,g['members'],peers,g['members'],peers)).fetchone()
    if not r: raise HTTPException(404)
    return g,r

@app.get('/v1/connect/chat/threads')
def list_threads(request:Request,profile:int,peer:int):
    with db() as conn:
        g,peers=conversation(conn,request,profile,peer)
        return conn.execute('SELECT id,title FROM chat_threads WHERE (a=ANY(%s) AND b=ANY(%s)) OR (b=ANY(%s) AND a=ANY(%s)) ORDER BY id DESC LIMIT 100',(g['members'],peers,g['members'],peers)).fetchall()

@app.post('/v1/connect/chat/threads')
def create_thread(data:ThreadTitle,request:Request,profile:int,peer:int):
    same_origin(request)
    if not data.title.strip(): raise HTTPException(400,'Titel fehlt.')
    with db(write=True) as conn:
        g,peers=conversation(conn,request,profile,peer,True)
        return conn.execute('INSERT INTO chat_threads(a,b,title) VALUES (%s,%s,%s) RETURNING id',(g['id'],peers[0],data.title.strip())).fetchone()

@app.get('/v1/connect/chat/threads/{tid}')
def read_thread(tid:int,request:Request,profile:int,peer:int):
    with db() as conn:
        _,r=thread_access(conn,request,profile,peer,tid)
        rows=conn.execute('SELECT m.*,coalesce(a.suite_name,a.name) AS name FROM chat_thread_messages m JOIN accounts a ON a.id=m.sender WHERE thread_id=%s ORDER BY m.id DESC LIMIT 100',(tid,)).fetchall()
        return {'title':r['title'],'messages':list(reversed(rows))}

@app.post('/v1/connect/chat/threads/{tid}')
def reply_thread(tid:int,data:MessageInput,request:Request,profile:int,peer:int):
    same_origin(request)
    if not data.body.strip() or len(data.body.encode())>16000: raise HTTPException(400,'Nachricht leer oder zu lang.')
    with db(write=True) as conn:
        g,_=thread_access(conn,request,profile,peer,tid,True)
        conn.execute('INSERT INTO chat_thread_messages(thread_id,sender,body) VALUES (%s,%s,%s)',(tid,g['id'],data.body.strip()))
    return {'ok':True}

@app.post('/v1/connect/social-personal')
def connect_social_personal(request:Request):
    same_origin(request)
    with db() as conn:
        owner,_=identity(conn,request); subject=conn.execute('SELECT suite_subject FROM accounts WHERE id=%s',(owner,)).fetchone()['suite_subject']; settings={r['key']:r['value'] for r in conn.execute('SELECT key,value FROM chat_settings').fetchall()}
    base=settings.get('platform_social_url','').rstrip('/'); key=settings.get('platform_social_key','')
    if not str(subject).isdigit() or not key or urlsplit(base).scheme!='https': raise HTTPException(403,'SAL Suite und Social API erforderlich.')
    try:
        with build_opener(NoProfileRedirect()).open(URLRequest(base+'/api/profile/v1/'+str(int(subject)),headers={'Authorization':'Bearer '+key}),timeout=8) as response: entry=json.loads(response.read(1000000)).get('personal')
    except Exception: raise HTTPException(502,'Social API nicht erreichbar.')
    if not entry or type(entry.get('id')) is not int: raise HTTPException(404,'Kein persönliches SAL Social Profil verknüpft.')
    with db(write=True) as conn:
        current,_=identity(conn,request)
        if current!=owner: raise HTTPException(403)
        conn.execute('SELECT pg_advisory_xact_lock(739120)')
        r=conn.execute("INSERT INTO accounts(name,password_hash,suite_name,external_platform,external_id) VALUES (%s,'!',%s,'social_user',%s) ON CONFLICT(external_platform,external_id) DO UPDATE SET suite_name=excluded.suite_name RETURNING id",('identity:social_user:'+str(entry['id']),str(entry.get('name') or 'SAL Social')[:150],entry['id'])).fetchone()
        existing=conn.execute('SELECT owner_id FROM connect_personal_links WHERE target_id=%s',(r['id'],)).fetchone()
        if existing and existing['owner_id']!=owner: raise HTTPException(409,'Profil bereits verbunden.')
        conn.execute('INSERT INTO chat_identity_access(owner,identity) VALUES (%s,%s) ON CONFLICT DO NOTHING',(owner,r['id']))
        conn.execute('INSERT INTO connect_personal_links(owner_id,target_id) VALUES (%s,%s) ON CONFLICT DO NOTHING',(owner,r['id']))
    return {'ok':True}

@app.on_event('startup')
def interactions_init():
    with db(write=True) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS chat_message_extra(message_id BIGINT PRIMARY KEY,reply_to BIGINT,is_code BOOLEAN NOT NULL DEFAULT false);
        CREATE TABLE IF NOT EXISTS chat_reactions(message_id BIGINT NOT NULL,actor BIGINT NOT NULL,emoji TEXT NOT NULL,PRIMARY KEY(message_id,actor,emoji));
        CREATE TABLE IF NOT EXISTS chat_message_replies(id BIGSERIAL PRIMARY KEY,message_id BIGINT NOT NULL,sender BIGINT NOT NULL,body TEXT NOT NULL,sent_at TIMESTAMPTZ DEFAULT now());
        CREATE INDEX IF NOT EXISTS chat_message_replies_root ON chat_message_replies(message_id,id)""")

def interaction_message(conn,request,profile,peer,mid,write=False):
    g,peers=conversation(conn,request,profile,peer,write)
    r=conn.execute('SELECT id,sender,body FROM messages WHERE id=%s AND ((sender=ANY(%s) AND recipient=ANY(%s)) OR (recipient=ANY(%s) AND sender=ANY(%s)))',(mid,g['members'],peers,g['members'],peers)).fetchone()
    if not r: raise HTTPException(404,'Nachricht nicht gefunden.')
    return g,r

class ReactionInput(BaseModel):
    emoji: str

@app.post('/v1/connect/chat/message/{mid}/reaction')
def react_message(mid:int,data:ReactionInput,request:Request,profile:int,peer:int):
    same_origin(request)
    if data.emoji not in ('👍', '❤️', '😂', '😮', '😢', '🙏', '🎉', '🔥', '👏', '😍', '🥰', '🤔', '😡', '👎', '💯', '😊', '😀', '😎', '😭', '💙', '🤝', '👋', '🙈', '😁', '🤣', '😅', '😉', '😴', '🤩', '😇', '💔', '✨', '🚀', '✅'): raise HTTPException(400,'Emoji unbekannt.')
    with db(write=True) as conn:
        g,_=interaction_message(conn,request,profile,peer,mid,True)
        conn.execute('SELECT pg_advisory_xact_lock(%s)',(mid,))
        if not conn.execute('DELETE FROM chat_reactions WHERE message_id=%s AND actor=%s AND emoji=%s RETURNING actor',(mid,g['id'],data.emoji)).fetchone():
            conn.execute('INSERT INTO chat_reactions VALUES (%s,%s,%s)',(mid,g['id'],data.emoji))
    return {'ok':True}

@app.get('/v1/connect/chat/message/{mid}/thread')
def message_thread(mid:int,request:Request,profile:int,peer:int):
    with db() as conn:
        _,r=interaction_message(conn,request,profile,peer,mid)
        rows=conn.execute('SELECT m.*,coalesce(a.suite_name,a.name) AS name FROM chat_message_replies m JOIN accounts a ON a.id=m.sender WHERE message_id=%s ORDER BY m.id DESC LIMIT 200',(mid,)).fetchall()
        return {'root':r,'messages':list(reversed(rows))}

@app.post('/v1/connect/chat/message/{mid}/thread')
def message_thread_reply(mid:int,data:MessageInput,request:Request,profile:int,peer:int):
    same_origin(request)
    if not data.body.strip(): raise HTTPException(400,'Nachricht leer.')
    with db(write=True) as conn:
        g,_=interaction_message(conn,request,profile,peer,mid,True)
        conn.execute('INSERT INTO chat_message_replies(message_id,sender,body) VALUES (%s,%s,%s)',(mid,g['id'],data.body))
    return {'ok':True}

@app.on_event('startup')
def receipt_init():
    with db(write=True) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS chat_receipts(message_id BIGINT PRIMARY KEY, delivered_at TIMESTAMPTZ NOT NULL DEFAULT now(), read_at TIMESTAMPTZ)')

class ReceiptInput(BaseModel):
    delivered: list[int] = Field(default_factory=list)
    read: list[int] = Field(default_factory=list)

@app.post('/v1/connect/chat/receipts')
def acknowledge_receipts(data:ReceiptInput,request:Request,profile:int,peer:int):
    same_origin(request)
    if len(data.delivered)+len(data.read)>200: raise HTTPException(400,'Zu viele Nachrichten')
    with db(write=True) as conn:
        g,peers=conversation(conn,request,profile,peer,True)
        for mid in set(data.delivered+data.read):
            if not conn.execute('SELECT 1 FROM messages WHERE id=%s AND recipient=ANY(%s) AND sender=ANY(%s)',(mid,g['members'],peers)).fetchone(): continue
            conn.execute('INSERT INTO chat_receipts(message_id,read_at) VALUES (%s,CASE WHEN %s THEN now() ELSE NULL END) ON CONFLICT(message_id) DO UPDATE SET read_at=coalesce(chat_receipts.read_at,excluded.read_at)',(mid,mid in data.read))
    return {'ok':True}

@app.get('/v1/connect/chat/addressbook-principal')
def addressbook_principal(request:Request):
    with db() as conn:
        owner,_=identity(conn,request)
        subject=conn.execute('SELECT suite_subject FROM accounts WHERE id=%s',(owner,)).fetchone()['suite_subject']
        return {'principal':'u'+str(subject) if subject is not None and str(subject).isdigit() else None}
