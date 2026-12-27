"""SAL NotifyBell — Benachrichtigungs-Glocke oben neben dem Mail-Symbol mit 'Als gelesen markieren'."""
import html
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_notify_bell",
    "name": "SAL NotifyBell",
    "version": "1.0.0",
    "description": (
        "Benachrichtigungs-Glocke oben in der Kopfzeile direkt neben dem Mail-Symbol "
        "mit Anzeige aller Benachrichtigungen sowie einzelnem & komplettem 'Als gelesen markieren'."
    ),
    "route_prefixes": ("/api/notify-bell", "/notify-bell/"),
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
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/notify-bell/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/notify-bell/notifybell.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/notify-bell/notifybell.css?v=1.0.0">'
        f'<script src="{html.escape(prefix, quote=True)}/notify-bell/notifybell.js?v=1.0.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/notify-bell/notifybell.css")
    def notifybell_css_asset():
        f = ASSET_DIR / "notifybell.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(
            content=f.read_text(encoding="utf-8"),
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @router.get("/notify-bell/notifybell.js")
    def notifybell_js_asset():
        f = ASSET_DIR / "notifybell.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(
            content=f.read_text(encoding="utf-8"),
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @router.get("/api/notify-bell/list")
    def api_notify_list(request: Request):
        user = current(request)
        if not user:
            return JSONResponse({"ok": False, "unread_count": 0, "items": []})
        uid = int(user["id"])
        with database() as db:
            rows = db.execute(
                "SELECT id, message, created_at, is_read, target_url FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 100",
                (uid,),
            ).fetchall()
        items = [
            {
                "id": int(r["id"]),
                "message": str(r["message"] or ""),
                "created_at": str(r["created_at"] or "")[:16],
                "is_read": bool(r["is_read"]),
                "target_url": str(r["target_url"] or ""),
            }
            for r in rows
        ]
        unread_count = sum(1 for it in items if not it["is_read"])
        return JSONResponse(
            {"ok": True, "unread_count": unread_count, "items": items},
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/notify-bell/read/{notification_id}")
    def api_notify_mark_one(notification_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        uid = int(user["id"])
        with database() as db:
            db.execute(
                "UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
                (notification_id, uid),
            )
        return JSONResponse({"ok": True, "id": notification_id})

    @router.post("/api/notify-bell/read-all")
    def api_notify_mark_all(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        uid = int(user["id"])
        with database() as db:
            db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0", (uid,))
        return JSONResponse({"ok": True})

    app.include_router(router)
