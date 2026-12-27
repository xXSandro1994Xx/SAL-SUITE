"""SAL Kommentar-Verwaltung — Eigene Kommentare & Admin-Vollzugriff (Bearbeiten & Löschen)."""
import html
import re
import time
from pathlib import Path
from typing import Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_comment_manage",
    "name": "SAL Kommentar-Verwaltung",
    "version": "1.0.0",
    "description": "Erlaubt Nutzern, eigene Kommentare direkt zu bearbeiten und zu löschen, und gibt Admins volle Bearbeitungs- und Löschrechte für alle Kommentare.",
    "route_prefixes": (
        "/api/comment-manage",
        "/comment-manage/",
    ),
}


class EditCommentPayload(BaseModel):
    body: str = Field(..., min_length=1, max_length=3000)


def _is_admin(request: Request, user) -> bool:
    if not user or request.session.get("impersonator_id"):
        return False
    return bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time())


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/comment-manage/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/comment-manage/commentmanage.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/comment-manage/commentmanage.css?v=2">'
        f'<script src="{html.escape(prefix, quote=True)}/comment-manage/commentmanage.js?v=2" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/comment-manage/commentmanage.css")
    def cm_css_asset():
        f = ASSET_DIR / "commentmanage.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/comment-manage/commentmanage.js")
    def cm_js_asset():
        f = ASSET_DIR / "commentmanage.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/comment-manage/{video_id}/permissions")
    def api_comment_permissions(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        if not user:
            return JSONResponse({"ok": True, "permissions": {}})
        uid = int(user["id"])
        admin_flag = _is_admin(request, user)
        perms: Dict[str, bool] = {}
        with database() as db:
            rows = db.execute(
                "SELECT id, user_id FROM video_comments WHERE video_id = ?",
                (video_id,),
            ).fetchall()
            for r in rows:
                cid = str(int(r["id"]))
                if admin_flag or int(r["user_id"]) == uid:
                    perms[cid] = True
        return JSONResponse({"ok": True, "permissions": perms}, headers={"Cache-Control": "no-store"})

    @router.put("/api/comment-manage/{video_id}/{comment_id}")
    def api_edit_comment(video_id: str, comment_id: int, request: Request, payload: EditCommentPayload):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        new_txt = payload.body.strip()
        if not new_txt:
            raise HTTPException(422, "Kommentar darf nicht leer sein.")
        uid = int(user["id"])
        admin_flag = _is_admin(request, user)
        with database() as db:
            row = db.execute(
                "SELECT id, user_id FROM video_comments WHERE id = ? AND video_id = ?",
                (comment_id, video_id),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Kommentar nicht gefunden.")
            if not (admin_flag or int(row["user_id"]) == uid):
                raise HTTPException(403, "Du darfst nur deine eigenen Kommentare bearbeiten.")
            db.execute("UPDATE video_comments SET body = ? WHERE id = ?", (new_txt, comment_id))
        return JSONResponse({"ok": True, "id": comment_id, "body": new_txt})

    @router.delete("/api/comment-manage/{video_id}/{comment_id}")
    def api_delete_comment(video_id: str, comment_id: int, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        uid = int(user["id"])
        admin_flag = _is_admin(request, user)
        with database() as db:
            row = db.execute(
                "SELECT id, user_id FROM video_comments WHERE id = ? AND video_id = ?",
                (comment_id, video_id),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Kommentar nicht gefunden.")
            if not (admin_flag or int(row["user_id"]) == uid):
                raise HTTPException(403, "Du darfst nur deine eigenen Kommentare löschen.")
            thread = """WITH RECURSIVE thread(id) AS (
                SELECT id FROM video_comments WHERE id = ? AND video_id = ?
                UNION SELECT c.id FROM video_comments c JOIN thread t ON c.parent_id = t.id
                WHERE c.video_id = ?
            ) """
            params = (comment_id, video_id, video_id)
            db.execute(thread + "DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM thread)", params)
            db.execute(thread + "DELETE FROM video_comments WHERE id IN (SELECT id FROM thread)", params)
        return JSONResponse({"ok": True, "id": comment_id})

    app.include_router(router)
