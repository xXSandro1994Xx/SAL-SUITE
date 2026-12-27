"""SAL Video-Premieren — Geplante Veröffentlichungen mit gestuftem Countdown & Echtzeit-Livechat."""
import asyncio
import datetime as dt
import html
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

ASSET_DIR = Path(__file__).resolve().parent
BERLIN_TZ = ZoneInfo("Europe/Berlin")

FEATURE_META = {
    "id": "sal_premieres",
    "name": "SAL Video-Premieren",
    "version": "1.0.0",
    "description": (
        "Geplante Video-Veröffentlichungen (Premieren) im Uploader neben Öffentlich & Privat "
        "mit gestuftem Countdown im Video (Wochen → Tage → Stunden → Minuten → letzte Sekunde) und Echtzeit-Livechat."
    ),
    "route_prefixes": ("/api/premieres", "/premieres/"),
}


class SchedulePremierePayload(BaseModel):
    starts_at: str = Field(..., min_length=10, max_length=40)
    chat_enabled: bool = True


class PremiereChatPayload(BaseModel):
    body: str = Field(..., min_length=1, max_length=500)


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _ensure_tables(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_video_premieres (
            video_id TEXT PRIMARY KEY,
            starts_at INTEGER NOT NULL,
            chat_enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_premiere_chat (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            author TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )


def _can_manage_video(db, request: Request, user: Optional[Dict[str, Any]], video_id: str) -> bool:
    if not user or request.session.get("impersonator_id"):
        return False
    if bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time()):
        return True
    v = db.execute("SELECT channel_id FROM videos WHERE id = ?", (video_id,)).fetchone()
    if not v:
        return False
    ch = db.execute("SELECT user_id FROM channels WHERE id = ?", (v["channel_id"],)).fetchone()
    if ch and int(ch["user_id"]) == int(user["id"]):
        return True
    try:
        m = db.execute(
            "SELECT role FROM channel_members WHERE channel_id = ? AND user_id = ?",
            (v["channel_id"], user["id"]),
        ).fetchone()
        if m and str(m["role"] or "") in {"owner", "admin", "uploader"}:
            return True
    except Exception:
        pass
    return False


def _parse_berlin_dt(raw: str) -> int:
    try:
        parsed = dt.datetime.fromisoformat(raw.strip())
    except ValueError:
        raise HTTPException(422, "Ungültiges Datums-/Zeitformat.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BERLIN_TZ)
    return int(parsed.timestamp())


def _format_berlin_label(ts: int) -> str:
    d = dt.datetime.fromtimestamp(int(ts), BERLIN_TZ)
    return d.strftime("%d.%m.%Y um %H:%M Uhr (Berlin)")


def _format_berlin_input(ts: int) -> str:
    d = dt.datetime.fromtimestamp(int(ts), BERLIN_TZ)
    return d.strftime("%Y-%m-%dT%H:%M")


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/premieres/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/premieres/premieres.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/premieres/premieres.css?v=1.1.0">'
        f'<script src="{html.escape(prefix, quote=True)}/premieres/premieres.js?v=1.1.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_tables(db)
    except Exception:
        pass

    ws_rooms: Dict[str, set] = {}

    async def _broadcast(video_id: str, payload: Dict[str, Any]) -> None:
        conns = list(ws_rooms.get(video_id) or ())
        for ws in conns:
            try:
                await ws.send_json(payload)
            except Exception:
                ws_rooms.get(video_id, set()).discard(ws)

    @router.get("/premieres/premieres.css")
    def pr_css_asset():
        f = ASSET_DIR / "premieres.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/premieres/premieres.js")
    def pr_js_asset():
        f = ASSET_DIR / "premieres.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/premieres/{video_id}")
    def api_get_premiere(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        now_ts = int(time.time())
        with database() as db:
            _ensure_tables(db)
            row = db.execute("SELECT * FROM sal_video_premieres WHERE video_id = ?", (video_id,)).fetchone()
        if not row:
            return JSONResponse({"ok": True, "authenticated": bool(user), "server_now_ts": now_ts, "premiere": None})
        s_ts = int(row["starts_at"])
        return JSONResponse(
            {
                "ok": True,
                "authenticated": bool(user),
                "server_now_ts": now_ts,
                "premiere": {
                    "video_id": video_id,
                    "starts_at_ts": s_ts,
                    "starts_at_label": _format_berlin_label(s_ts),
                    "starts_at_local": _format_berlin_input(s_ts),
                    "chat_enabled": bool(row["chat_enabled"]),
                    "active": now_ts < s_ts,
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/premieres/{video_id}")
    def api_save_premiere(video_id: str, request: Request, payload: SchedulePremierePayload):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        s_ts = _parse_berlin_dt(payload.starts_at)
        now_str = dt.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        with database() as db:
            _ensure_tables(db)
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung für dieses Video.")
            db.execute(
                """INSERT INTO sal_video_premieres (video_id, starts_at, chat_enabled, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(video_id) DO UPDATE SET starts_at=excluded.starts_at, chat_enabled=excluded.chat_enabled""",
                (video_id, s_ts, 1 if payload.chat_enabled else 0, now_str),
            )
        return JSONResponse({"ok": True, "starts_at_ts": s_ts})

    @router.delete("/api/premieres/{video_id}")
    def api_delete_premiere(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            _ensure_tables(db)
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung für dieses Video.")
            db.execute("DELETE FROM sal_video_premieres WHERE video_id = ?", (video_id,))
        return JSONResponse({"ok": True})

    @router.get("/api/premieres/{video_id}/chat")
    def api_premiere_chat_list(video_id: str):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        with database() as db:
            _ensure_tables(db)
            rows = db.execute(
                "SELECT id, author, body, created_at FROM sal_premiere_chat WHERE video_id = ? ORDER BY id DESC LIMIT 120",
                (video_id,),
            ).fetchall()
        msgs = [
            {
                "id": int(r["id"]),
                "author": str(r["author"] or "Gast"),
                "body": str(r["body"] or ""),
                "time_label": str(r["created_at"] or "")[11:16],
            }
            for r in reversed(rows)
        ]
        return JSONResponse({"ok": True, "messages": msgs}, headers={"Cache-Control": "no-store"})

    @router.post("/api/premieres/{video_id}/chat")
    async def api_premiere_chat_send(video_id: str, request: Request, payload: PremiereChatPayload):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        body_txt = payload.body.strip()
        if not body_txt:
            raise HTTPException(422, "Nachricht darf nicht leer sein.")
        now_str = dt.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        author = str(user.get("username") or "Nutzer")
        with database() as db:
            _ensure_tables(db)
            try:
                ch = db.execute("SELECT title FROM channels WHERE user_id = ? ORDER BY id ASC LIMIT 1", (user["id"],)).fetchone()
                if ch and ch["title"]:
                    author = str(ch["title"])
            except Exception:
                pass
            cur = db.execute(
                "INSERT INTO sal_premiere_chat (video_id, user_id, author, body, created_at) VALUES (?, ?, ?, ?, ?)",
                (video_id, int(user["id"]), author, body_txt, now_str),
            )
            msg_id = getattr(cur, "lastrowid", None) or int(time.time() * 1000)

        msg_obj = {"id": msg_id, "author": author, "body": body_txt, "time_label": now_str[11:16]}
        await _broadcast(video_id, {"type": "chat", "message": msg_obj})
        return JSONResponse({"ok": True, "message": msg_obj})

    @router.websocket("/api/premieres/{video_id}/ws")
    async def ws_premiere_chat(websocket: WebSocket, video_id: str):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        ws_rooms.setdefault(video_id, set()).add(websocket)
        try:
            while True:
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            ws_rooms.get(video_id, set()).discard(websocket)

    app.include_router(router)
