"""Private conversations between SAL participants in one live room."""
import hashlib
import hmac
from html import escape

from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


def ensure_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS live_private_peers (
        room INTEGER NOT NULL, peer TEXT NOT NULL, uid INTEGER NOT NULL,
        name TEXT NOT NULL, avatar TEXT NOT NULL, PRIMARY KEY(room,peer))""")
    db.execute("""CREATE TABLE IF NOT EXISTS live_private_messages (
        id INTEGER PRIMARY KEY, room INTEGER NOT NULL, sender TEXT NOT NULL,
        recipient TEXT NOT NULL, body TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS live_private_to ON live_private_messages(room,recipient,sender,id)")
    db.execute("CREATE INDEX IF NOT EXISTS live_private_from ON live_private_messages(room,sender,recipient,id)")


def peer_key(secret, room, uid, cid, guest):
    identity = f"u:{uid}:c:{cid or 0}" if uid else f"g:{guest}" if guest else ""
    if not identity:
        return ""
    return hmac.new(secret.encode(), f"private-chat:{room}:{identity}".encode(), hashlib.sha256).hexdigest()[:32]


def presence(db, room, peer, uid, name, avatar):
    db.execute("""INSERT INTO live_private_peers(room,peer,uid,name,avatar) VALUES(?,?,?,?,?)
        ON CONFLICT(room,peer) DO UPDATE SET name=excluded.name,avatar=excluded.avatar
        WHERE live_private_peers.name<>excluded.name OR live_private_peers.avatar<>excluded.avatar""",
        (room,peer,uid,name,avatar))
    return [dict(row) for row in db.execute("""SELECT p.peer,p.name,MAX(m.id) AS latest
        FROM live_private_messages m JOIN live_private_peers p ON p.room=m.room AND p.peer=m.sender
        WHERE m.room=? AND m.recipient=? GROUP BY p.peer,p.name ORDER BY latest DESC LIMIT 50""",(room,peer))]


def install(app, database, current, active_channel, guest_identity, access, moderation, secret):
    @app.get("/live/chat/default-avatar.svg")
    def avatar():
        return Response('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><rect width="40" height="40" rx="20" fill="#394357"/><g fill="#e1e6ef"><circle cx="20" cy="14" r="7"/><path d="M7 34a13 13 0 0 1 26 0"/></g></svg>',media_type="image/svg+xml")

    def identities(db, room, peer, request, sending=False):
        access(room,request)
        user = current(request)
        uid = int(user["id"]) if user else 0
        channel = active_channel(request,user) if user else None
        guest = "" if user else guest_identity(request,create=False)[0]
        mine = peer_key(secret,room,uid,channel["id"] if channel else 0,guest)
        other = db.execute("SELECT * FROM live_private_peers WHERE room=? AND peer=?", (room,peer)).fetchone()
        if not mine or not other or mine == peer:
            raise HTTPException(404)
        restriction = moderation(db,room,uid,guest)
        if restriction and (sending or restriction["action"]=="stream_ban"):
            raise HTTPException(403)
        if uid and other["uid"] and db.execute("""SELECT 1 FROM direct_message_blocks WHERE
            (user_id=? AND blocked_user_id=?) OR (user_id=? AND blocked_user_id=?)""",(uid,other["uid"],other["uid"],uid)).fetchone():
            raise HTTPException(403)
        return mine, other

    @app.get("/live/{room}/private/{peer}")
    def thread(room:int, peer:str, request:Request, feed:bool=False):
        with database() as db:
            mine, other = identities(db,room,peer,request)
            if feed:
                rows = db.execute("""SELECT m.id,m.body,p.name,p.avatar FROM live_private_messages m
                    JOIN live_private_peers p ON p.room=m.room AND p.peer=m.sender WHERE m.room=?
                    AND ((m.sender=? AND m.recipient=?) OR (m.sender=? AND m.recipient=?))
                    ORDER BY m.id DESC LIMIT 100""",(room,mine,peer,peer,mine)).fetchall()
                return JSONResponse([dict(row) for row in reversed(rows)],headers=PRIVATE)
        request.state.private_live_chat = True
        return HTMLResponse(PRIVATE_PAGE.replace("PARTNER_NAME",escape(other["name"])),headers=PRIVATE)

    @app.post("/live/{room}/private/{peer}")
    def send(room:int, peer:str, request:Request, body:str=Form(...,max_length=500)):
        if not body.strip():
            raise HTTPException(422)
        with database() as db:
            mine,_ = identities(db,room,peer,request,True)
            db.execute("INSERT INTO live_private_messages(room,sender,recipient,body) VALUES(?,?,?,?)",(room,mine,peer,body.strip()))
        return JSONResponse({"ok":True},headers=PRIVATE)


PRIVATE_PAGE = """<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Privatchat · PARTNER_NAME</title><style>body{font:1rem system-ui;max-width:40rem;margin:auto;padding:1rem;color:#172135;background:#f6f7fa}main{background:white;border-radius:1rem;padding:1rem}ol{list-style:none;padding:0;max-height:58vh;overflow:auto}li{display:flex;align-items:flex-start;gap:.7rem;margin:.9rem 0}img{border-radius:50%;object-fit:cover}p{white-space:pre-wrap;overflow-wrap:anywhere;margin:.2rem 0}textarea{box-sizing:border-box;width:100%;font:inherit;padding:.6rem}button{padding:.6rem 1rem;margin-top:.4rem}</style>
<main><h1>Privatchat mit PARTNER_NAME</h1><ol></ol><form><textarea aria-label="Private Nachricht" name="body" maxlength="500" required></textarea><button>Senden</button></form><p role="status"></p></main>
<script>
const list=document.querySelector('ol'), form=document.querySelector('form'), statusText=document.querySelector('[role=status]');
const base=location.pathname.startsWith('/SALVideos/')?'/SALVideos':'';
const fallback=base+'/live/chat/default-avatar.svg';
let last=-1, busy=false;
async function refresh(){
 if(busy)return;busy=true;
 try{const u=new URL(location.href);u.searchParams.set('feed','1');const res=await fetch(u,{cache:'no-store'});
 if(!res.ok)throw Error();const rows=await res.json();const latest=rows.at(-1)?.id||0;
 if(latest!==last){const bottom=last<0||list.scrollHeight-list.scrollTop-list.clientHeight<50;last=latest;
 list.replaceChildren(...rows.map(row=>{const li=document.createElement('li'),img=new Image(32,32),box=document.createElement('div'),name=document.createElement('strong'),p=document.createElement('p');
 img.alt='';img.onerror=()=>{img.onerror=null;img.src=fallback};img.src=row.avatar?base+row.avatar:fallback;
 name.textContent=row.name;p.textContent=row.body;box.append(name,p);li.append(img,box);return li}));if(bottom)list.scrollTop=list.scrollHeight;}
 }catch{statusText.textContent='Privatchat derzeit nicht erreichbar.'}finally{busy=false}}
form.onsubmit=async e=>{e.preventDefault();const btn=form.querySelector('button');btn.disabled=true;try{const res=await fetch(location.href,{method:'POST',body:new FormData(form)});if(!res.ok)throw Error();form.reset();statusText.textContent='';await refresh()}catch{statusText.textContent='Nachricht nicht gesendet.'}finally{btn.disabled=false}};
refresh();setInterval(refresh,2000);
</script></html>"""
