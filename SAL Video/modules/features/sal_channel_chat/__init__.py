"""SAL ChannelChat — Facebook-Messenger-ähnliche Chat-Leiste für eingeloggte Channels auf allen Seiten außer Livestreams."""
import hashlib
import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

import asyncio
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_channel_chat",
    "name": "SAL ChannelChat",
    "version": "1.0.3",
    "description": (
        "Facebook-Messenger-ähnliche Chat-Leiste am rechten Bildschirmrand auf allen Seiten außer Livestreams. "
        "Jeder eingeloggte Channel kann jedem anderen Channel schreiben, inkl. Live-Suche und Ausblenden pro Login."
    ),
    "route_prefixes": ("/api/channel-chat", "/channel-chat/"),
}


class SendMessagePayload(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _ensure_table(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_channel_chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_channel_id INTEGER NOT NULL,
            recipient_channel_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            read_at TEXT NOT NULL DEFAULT ''
        )"""
    )


def _resolve_active_channel(db, request: Request, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    uid = int(user["id"])
    preferred_id = request.session.get("channel_id")
    row = db.execute(
        """SELECT c.id, c.name, c.title, c.avatar
           FROM channels c
           LEFT JOIN channel_members m ON m.channel_id = c.id AND m.user_id = ?
           WHERE (c.user_id = ? OR m.user_id = ?)
           ORDER BY CASE WHEN c.id = ? THEN 0 WHEN c.user_id = ? THEN 1 ELSE 2 END, c.id ASC
           LIMIT 1""",
        (uid, uid, uid, preferred_id or -1, uid),
    ).fetchone()
    return dict(row) if row else None


def _avatar_url(prefix: str, ch: Dict[str, Any]) -> str:
    av = str(ch.get("avatar") or "").strip()
    if not av:
        return ""
    if av.startswith(("http://", "https://", "/")):
        return av
    cid = ch.get("id")
    if cid is not None:
        return f"{prefix}/channels/{cid}/avatar"
    return ""


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/channel-chat/")):
        return True
    # Alle Livestream-Seiten ausschließen (/studio/live, /live/..., /@name/live, /@name/live/embed)
    if norm == "/studio/live" or norm.startswith("/studio/live/"):
        return True
    if norm == "/live" or norm.startswith("/live/"):
        return True
    if re.search(r"/live(?:/embed)?/?$", norm):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/channel-chat/chatbar.js" in html_text:
        return html_text
    import os
    chat_url = (os.environ.get("CHAT_PUBLIC_URL") or "https://example.local").strip().rstrip("/") + "/"
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/channel-chat/chatbar.css?v=2.3.0">'
        f'<script src="{html.escape(prefix, quote=True)}/channel-chat/chatbar.js?v=2.3.0" data-chat-url="{html.escape(chat_url, quote=True)}" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_table(db)
    except Exception:
        pass

    @router.get("/channel-chat/chatbar.css")
    def chatbar_css_asset():
        f = ASSET_DIR / "chatbar.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(
            content=f.read_text(encoding="utf-8"),
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @router.get("/channel-chat/chatbar.js")
    def chatbar_js_asset():
        f = ASSET_DIR / "chatbar.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(
            content=f.read_text(encoding="utf-8"),
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    def central(request, operation, peer=0, body=''):
        import os, httpx
        user=current(request)
        if not user or user['status']!='active' or request.session.get('impersonator_id'):
            raise HTTPException(401,'Bitte anmelden.')
        with database() as db:
            me=_resolve_active_channel(db,request,user)
            link=db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?',(user['id'],)).fetchone()
            if not me or not link: raise HTTPException(403,'SAL Suite Anmeldung erforderlich.')
            allowed=db.execute("SELECT 1 FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=? WHERE c.id=? AND (c.user_id=? OR m.role IN ('admin','manager'))",(user['id'],me['id'],user['id'])).fetchone()
            if not allowed: raise HTTPException(403,'Channel nicht berechtigt.')
            channels={int(c['id']):dict(c) for c in db.execute('SELECT id,name,title,avatar FROM channels').fetchall()} if operation=='contacts' else {}
        key=(os.environ.get('SAL_CHAT_VIDEO_KEY') or os.environ.get('SAL_MUSIC_API_KEY') or '').strip()
        if not key: raise HTTPException(503,'SAL_CHAT_VIDEO_KEY fehlt.')
        try:
            response=httpx.post('http://sal-chat-python:8000/internal/client/video/'+operation,headers={'Authorization':'Bearer '+key},json={'subject':int(link['agency_user_id']),'channel':int(me['id']),'peer':peer,'body':body},timeout=10)
            data=response.json()
        except (httpx.HTTPError,ValueError): raise HTTPException(502,'SAL Chat nicht erreichbar.')
        if response.status_code!=200: raise HTTPException(response.status_code if response.status_code in (400,401,403,404,503) else 502,data.get('detail','SAL Chat Fehler.'))
        return data,me,channels,user

    @router.get('/api/channel-chat/sso-token')
    def api_chat_sso_token(request: Request):
        import base64, hmac, json, os, time
        user = current(request)
        if not user or user.get('status') != 'active':
            return JSONResponse({'authenticated': False}, headers={'Cache-Control': 'no-store'})
        key = (os.environ.get('SAL_MUSIC_API_KEY') or os.environ.get('SAL_CHAT_VIDEO_KEY') or os.environ.get('SAL_SESSION_SECRET') or '').strip()
        if not key:
            return JSONResponse({'authenticated': False}, headers={'Cache-Control': 'no-store'})
        with database() as db:
            me = _resolve_active_channel(db, request, user)
            link = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (user['id'],)).fetchone()
        claims = {
            'platform': 'video',
            'suite_subject': str(link['agency_user_id']) if link else '',
            'username': str(user.get('username') or user.get('name') or f"video_{user['id']}"),
            'display_name': str(user.get('display_name') or user.get('username') or 'SAL Videos'),
            'external_id': int(me['id']) if me else 0,
            'external_name': str((me.get('title') or me.get('name')) if me else ''),
            'is_admin': str(user.get('role') or '') == 'admin',
            'exp': int(time.time()) + 90,
        }
        b64 = base64.urlsafe_b64encode(json.dumps(claims, separators=(',', ':')).encode('utf-8')).decode('ascii').rstrip('=')
        sig = hmac.new(key.encode('utf-8'), b64.encode('utf-8'), hashlib.sha256).hexdigest()
        return JSONResponse({'authenticated': True, 'token': f'{b64}.{sig}'}, headers={'Cache-Control': 'no-store'})

    @router.get('/api/channel-chat/bootstrap')
    def api_chat_bootstrap(request: Request):
        data,me,channels,user=central(request,'contacts')
        items=[]
        for row in data['channels']:
            ch=channels.get(int(row['id']))
            if not ch: continue
            last=row['last'] or {}
            items.append({'id':ch['id'],'name':ch['name'],'title':ch['title'],'avatar_url':_avatar_url(prefix,ch),'last_message':last.get('body','')[:80],'last_time':last.get('time_label',''),'last_is_mine':last.get('is_mine',False),'last_id':last.get('id',0),'unread_count':row['unread_count']})
        items.sort(key=lambda x:(-x['unread_count'],-x['last_id'],x['title'].lower()))
        return JSONResponse({'authenticated':True,'session_key':hashlib.sha256(f"{user['id']}:{request.cookies.get('sal_video_session','')}".encode()).hexdigest()[:16],'me':{**me,'avatar_url':_avatar_url(prefix,me)},'channels':items},headers={'Cache-Control':'no-store'})

    @router.get('/api/channel-chat/messages/{peer_channel_id}')
    def api_chat_messages(peer_channel_id:int,request:Request):
        return central(request,'history',peer_channel_id)[0]

    @router.post('/api/channel-chat/messages/{peer_channel_id}')
    def api_chat_send(peer_channel_id:int,request:Request,payload:SendMessagePayload):
        from urllib.parse import urlsplit
        origin=request.headers.get('origin','')
        if not origin or urlsplit(origin).netloc not in (request.headers.get('host'),request.headers.get('x-forwarded-host')) or request.headers.get('sec-fetch-site')=='cross-site':
            raise HTTPException(403,'Ungültige Anfrage.')
        return central(request,'send',peer_channel_id,payload.body)[0]

    app.include_router(router)
