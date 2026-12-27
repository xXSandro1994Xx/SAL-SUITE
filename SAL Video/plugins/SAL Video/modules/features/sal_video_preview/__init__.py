"""SAL Video-Vorschau Popup — Vorschau-Button in der Studio-Videoliste mit AJAX-Player-Popup."""
import html
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_video_preview",
    "name": "SAL Video-Vorschau Popup",
    "version": "1.0.0",
    "description": "Fügt in der Studio-Videoliste neben Bearbeiten / Löschen einen Vorschau-Button ein, der das Video per AJAX-Abruf in einem Popup-Player abspielt.",
    "route_prefixes": (
        "/api/video-preview",
        "/video-preview/",
    ),
}


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/video-preview/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/video-preview/preview.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/video-preview/preview.css?v=1.0.0">'
        f'<script src="{html.escape(prefix, quote=True)}/video-preview/preview.js?v=1.0.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/video-preview/preview.css")
    def vp_css_asset():
        f = ASSET_DIR / "preview.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/video-preview/preview.js")
    def vp_js_asset():
        f = ASSET_DIR / "preview.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/video-preview/{video_id}")
    def api_video_preview(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        with database() as db:
            row = db.execute(
                """SELECT v.id, v.title, v.description, v.visibility, v.thumbnail, v.channel_id,
                          COALESCE(v.view_boost, 0) + (SELECT COUNT(*) FROM video_views vv WHERE vv.video_id = v.id) AS views,
                          c.title AS channel_title, c.user_id AS owner_id
                   FROM videos v
                   JOIN channels c ON c.id = v.channel_id
                   WHERE v.id = ?""",
                (video_id,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Video nicht gefunden.")
            is_admin = bool(user["is_admin"] or request.session.get("admin_until", 0) > 0)
            is_owner = int(row["owner_id"]) == int(user["id"])
            member = None
            try:
                member = db.execute(
                    "SELECT role FROM channel_members WHERE channel_id = ? AND user_id = ?",
                    (row["channel_id"], user["id"]),
                ).fetchone()
            except Exception:
                pass
            co = None
            try:
                co = db.execute(
                    "SELECT 1 FROM sal_content_co_owners WHERE content_type = 'video' AND content_id = ? AND channel_id IN (SELECT id FROM channels WHERE user_id = ?)",
                    (video_id, user["id"]),
                ).fetchone()
            except Exception:
                pass
            if not (is_admin or is_owner or member or co):
                raise HTTPException(403, "Keine Berechtigung für dieses Video.")

        poster_url = f"{prefix}/api/videos/{video_id}/thumbnail" if str(row["thumbnail"] or "").strip() else ""
        return JSONResponse(
            {
                "ok": True,
                "id": str(row["id"]),
                "title": str(row["title"] or ""),
                "description": str(row["description"] or ""),
                "visibility": str(row["visibility"] or "private"),
                "channel_title": str(row["channel_title"] or ""),
                "views": int(row["views"] or 0),
                "poster_url": poster_url,
                "stream_url": f"{prefix}/media/{video_id}",
            },
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(router)
