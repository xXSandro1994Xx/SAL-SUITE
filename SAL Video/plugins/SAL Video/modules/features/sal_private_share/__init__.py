"""SAL Private Share Link — Geheime Freigabe-Links für private & geplante Videos."""
from urllib.parse import quote
import html
import mimetypes
import os
import re
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, Response

ASSET_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SAL_VIDEO_DATA_DIR", "/data")).resolve()

FEATURE_META = {
    "id": "sal_private_share",
    "name": "SAL Private Share Link",
    "version": "1.2.2",
    "description": (
        "Erzeugt geheime Freigabe-Links (Token) für private und geplante/Premieren-Videos "
        "inkl. eigenem Media-Stream-Endpunkt für zuverlässige Wiedergabe vor Release."
    ),
    "route_prefixes": (
        "/api/private-share",
        "/private-share/",
    ),
}


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _ensure_tables(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_private_share_links (
            video_id TEXT PRIMARY KEY,
            token TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )


def _has_valid_share_token(db, video_id: str, token: str) -> bool:
    clean = (token or "").strip()
    if not clean or len(clean) < 12 or len(clean) > 128:
        return False
    _ensure_tables(db)
    row = db.execute(
        "SELECT 1 FROM sal_private_share_links WHERE video_id = ? AND token = ?",
        (video_id, clean),
    ).fetchone()
    return bool(row)


def shared_player(db, request, video_id, prefix):
    token = request.query_params.get("share_token") or request.query_params.get("ps")
    if not token:
        return None
    from module_manager import is_module_enabled
    if not is_module_enabled(db, FEATURE_META["id"]) or not _has_valid_share_token(db, video_id, token):
        raise HTTPException(403, "Dieser Freigabelink ist ungültig oder wurde widerrufen.")
    row = db.execute("SELECT title FROM videos WHERE id=?", (video_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    title = html.escape(row["title"])
    path_prefix = prefix if request.url.path.startswith(prefix + "/") else ""
    src = html.escape(f"{path_prefix}/api/private-share/media/{quote(video_id)}?share_token={quote(token, safe='')}")
    request.state.private_share_player = True
    return HTMLResponse(
        f'<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{title}</title><style>body{{margin:0;background:#101117;color:#fff;font:1rem system-ui}}'
        f'main{{max-width:64rem;margin:auto;padding:1rem}}video{{width:100%;max-height:78vh;background:#000}}</style>'
        f'<main><p>Private Videofreigabe</p><h1>{title}</h1><video controls playsinline preload="metadata" src="{src}"></video></main></html>',
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"},
    )


def _can_manage_video(db, request: Request, user, video_id: str) -> bool:
    if not user:
        return False
    if bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time()):
        return True
    row = db.execute(
        "SELECT c.user_id AS owner_id, v.channel_id FROM videos v JOIN channels c ON c.id = v.channel_id WHERE v.id = ?",
        (video_id,),
    ).fetchone()
    if not row:
        return False
    if int(row["owner_id"]) == int(user["id"]):
        return True
    try:
        m = db.execute(
            "SELECT 1 FROM channel_members WHERE channel_id = ? AND user_id = ?",
            (int(row["channel_id"]), int(user["id"])),
        ).fetchone()
        if m:
            return True
    except Exception:
        pass
    return False


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/private-share/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/private-share/privateshare.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/private-share/privateshare.css?v=1.2.2">'
        f'<script src="{html.escape(prefix, quote=True)}/private-share/privateshare.js?v=1.2.2" defer></script>'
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

    @router.get("/private-share/privateshare.css")
    def ps_css():
        f = ASSET_DIR / "privateshare.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/private-share/privateshare.js")
    def ps_js():
        f = ASSET_DIR / "privateshare.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/private-share/media/{video_id}")
    async def api_ps_media(video_id: str, request: Request, share_token: str = "", ps: str = ""):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        tok = (share_token or ps or "").strip()
        with database() as db:
            if not _has_valid_share_token(db, video_id, tok):
                raise HTTPException(403, "Ungültiger oder abgelaufener Freigabe-Link.")
            vrow = db.execute("SELECT filename, cloud_item_id FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not vrow:
            raise HTTPException(404)
        from app import serve_video_media
        return await serve_video_media(video_id, vrow, request)

    @router.get("/api/private-share/{video_id}")
    def api_ps_get(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung.")
            _ensure_tables(db)
            row = db.execute("SELECT token FROM sal_private_share_links WHERE video_id = ?", (video_id,)).fetchone()
        return JSONResponse({"ok": True, "token": str(row["token"]) if row else ""}, headers={"Cache-Control": "no-store"})

    @router.post("/api/private-share/{video_id}")
    def api_ps_create(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        tok = secrets.token_urlsafe(18)
        with database() as db:
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung.")
            _ensure_tables(db)
            db.execute(
                """INSERT INTO sal_private_share_links (video_id, token) VALUES (?, ?)
                   ON CONFLICT(video_id) DO UPDATE SET token = excluded.token""",
                (video_id, tok),
            )
        return JSONResponse({"ok": True, "token": tok})

    @router.delete("/api/private-share/{video_id}")
    def api_ps_delete(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung.")
            _ensure_tables(db)
            db.execute("DELETE FROM sal_private_share_links WHERE video_id = ?", (video_id,))
        return JSONResponse({"ok": True, "token": ""})

    app.include_router(router)
