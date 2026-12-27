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
    "version": "1.0.2",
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
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/channel-chat/chatbar.css?v=1.0.2">'
        f'<script src="{html.escape(prefix, quote=True)}/channel-chat/chatbar.js?v=1.0.2" defer></script>'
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

    @router.get("/api/channel-chat/bootstrap")
    def api_chat_bootstrap(request: Request):
        user = current(request)
        if not user:
            return JSONResponse({"authenticated": False})
        # Pro Login-Session eindeutiger Schlüssel (Cookie-Hash), damit Ausblenden beim Seitenwechsel
        # bleibt und erst beim nächsten Login automatisch wieder aufgeklappt wird.
        raw_cookie = request.cookies.get("sal_video_session", "")
        session_key = hashlib.sha256(f"{user['id']}:{raw_cookie}".encode()).hexdigest()[:16]

        with database() as db:
            _ensure_table(db)
            me = _resolve_active_channel(db, request, user)
            if not me:
                return JSONResponse({"authenticated": False})
            my_id = int(me["id"])

            all_channels = db.execute(
                "SELECT id, name, title, avatar FROM channels WHERE id != ? ORDER BY LOWER(title) ASC, id ASC",
                (my_id,),
            ).fetchall()

            msg_rows = db.execute(
                """SELECT id, sender_channel_id, recipient_channel_id, body, created_at, read_at
                   FROM sal_channel_chat_messages
                   WHERE sender_channel_id = ? OR recipient_channel_id = ?
                   ORDER BY id DESC""",
                (my_id, my_id),
            ).fetchall()

        last_by_peer: Dict[int, Dict[str, Any]] = {}
        unread_by_peer: Dict[int, int] = {}
        for m in msg_rows:
            s_id = int(m["sender_channel_id"])
            r_id = int(m["recipient_channel_id"])
            peer_id = r_id if s_id == my_id else s_id
            if peer_id not in last_by_peer:
                last_by_peer[peer_id] = {
                    "id": int(m["id"]),
                    "body": str(m["body"] or ""),
                    "created_at": str(m["created_at"] or ""),
                    "is_mine": s_id == my_id,
                }
            if r_id == my_id and not str(m["read_at"] or "").strip():
                unread_by_peer[peer_id] = unread_by_peer.get(peer_id, 0) + 1

        items = []
        for ch in all_channels:
            cid = int(ch["id"])
            last = last_by_peer.get(cid)
            items.append({
                "id": cid,
                "name": str(ch["name"] or ""),
                "title": str(ch["title"] or ch["name"] or f"Channel #{cid}"),
                "avatar_url": _avatar_url(prefix, dict(ch)),
                "last_message": (last["body"][:80] if last else ""),
                "last_time": (last["created_at"][11:16] if last and len(last["created_at"]) >= 16 else ""),
                "last_is_mine": bool(last["is_mine"]) if last else False,
                "last_id": int(last["id"]) if last else 0,
                "unread_count": int(unread_by_peer.get(cid, 0)),
            })

        items.sort(key=lambda x: (-x["unread_count"], -x["last_id"], x["title"].lower()))
        return JSONResponse(
            {
                "authenticated": True,
                "session_key": session_key,
                "me": {
                    "id": my_id,
                    "name": str(me["name"] or ""),
                    "title": str(me["title"] or me["name"] or ""),
                    "avatar_url": _avatar_url(prefix, me),
                },
                "channels": items,
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/channel-chat/messages/{peer_channel_id}")
    def api_chat_messages(peer_channel_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        with database() as db:
            _ensure_table(db)
            me = _resolve_active_channel(db, request, user)
            if not me:
                raise HTTPException(403, "Kein aktiver Channel gefunden.")
            my_id = int(me["id"])
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            db.execute(
                """UPDATE sal_channel_chat_messages
                   SET read_at = ?
                   WHERE sender_channel_id = ? AND recipient_channel_id = ? AND read_at = ''""",
                (now_str, peer_channel_id, my_id),
            )
            rows = db.execute(
                """SELECT id, sender_channel_id, body, created_at
                   FROM sal_channel_chat_messages
                   WHERE (sender_channel_id = ? AND recipient_channel_id = ?)
                      OR (sender_channel_id = ? AND recipient_channel_id = ?)
                   ORDER BY id ASC
                   LIMIT 200""",
                (my_id, peer_channel_id, peer_channel_id, my_id),
            ).fetchall()

        messages = [
            {
                "id": int(r["id"]),
                "is_mine": int(r["sender_channel_id"]) == my_id,
                "body": str(r["body"] or ""),
                "time_label": str(r["created_at"] or "")[11:16],
            }
            for r in rows
        ]
        return JSONResponse({"ok": True, "messages": messages}, headers={"Cache-Control": "no-store"})

    ws_clients: Dict[int, set] = {}

    async def _push_to_channel(channel_id: int, event_payload: Dict[str, Any]) -> None:
        conns = list(ws_clients.get(channel_id) or ())
        for ws in conns:
            try:
                await ws.send_json(event_payload)
            except Exception:
                ws_clients.get(channel_id, set()).discard(ws)

    @router.websocket("/api/channel-chat/ws")
    async def ws_channel_chat(websocket: WebSocket):
        user = current(websocket)
        if not user:
            await websocket.close(code=1008)
            return
        with database() as db:
            me = _resolve_active_channel(db, websocket, user)
        if not me:
            await websocket.close(code=1008)
            return
        my_id = int(me["id"])
        await websocket.accept()
        ws_clients.setdefault(my_id, set()).add(websocket)
        try:
            while True:
                # Keepalive / eingehende Pings abwarten
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            ws_clients.get(my_id, set()).discard(websocket)

    @router.post("/api/channel-chat/messages/{peer_channel_id}")
    async def api_chat_send(peer_channel_id: int, request: Request, payload: SendMessagePayload):
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        text_body = payload.body.strip()
        if not text_body:
            raise HTTPException(422, "Nachricht darf nicht leer sein.")
        with database() as db:
            _ensure_table(db)
            me = _resolve_active_channel(db, request, user)
            if not me:
                raise HTTPException(403, "Kein aktiver Channel gefunden.")
            my_id = int(me["id"])
            if my_id == peer_channel_id:
                raise HTTPException(422, "Du kannst dir nicht selbst schreiben.")
            peer = db.execute("SELECT id FROM channels WHERE id = ?", (peer_channel_id,)).fetchone()
            if not peer:
                raise HTTPException(404, "Ziel-Channel nicht gefunden.")
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = db.execute(
                """INSERT INTO sal_channel_chat_messages (sender_channel_id, recipient_channel_id, body, created_at, read_at)
                   VALUES (?, ?, ?, ?, '')""",
                (my_id, peer_channel_id, text_body, now_str),
            )
            msg_id = getattr(cur, "lastrowid", None) or int(datetime.now().timestamp() * 1000)

        time_label = now_str[11:16]
        push_event = {
            "type": "message",
            "id": msg_id,
            "sender_channel_id": my_id,
            "recipient_channel_id": peer_channel_id,
            "body": text_body,
            "time_label": time_label,
        }
        await asyncio.gather(
            _push_to_channel(peer_channel_id, push_event),
            _push_to_channel(my_id, push_event),
            return_exceptions=True,
        )
        return JSONResponse({
            "ok": True,
            "message": {
                "id": msg_id,
                "is_mine": True,
                "body": text_body,
                "time_label": time_label,
            },
        })

    app.include_router(router)
