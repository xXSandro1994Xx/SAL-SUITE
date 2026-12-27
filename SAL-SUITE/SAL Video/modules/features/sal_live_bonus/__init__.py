"""SAL Live Bonus — Countdown & Live Ticker für SAL Studio und Livestream-Zuschauer."""
import html
import time
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_live_bonus",
    "name": "SAL Live Bonus (Countdown & Live Ticker)",
    "version": "1.2.0",
    "description": (
        "Kompaktes SAL-Studio-Menü 'Live Bonus' mit AJAX-Popups für Countdown "
        "(inkl. anpassbarem Text, Bild & Gast-Beitrittslink) und Live Ticker, während der Stream im Hintergrund weiterläuft."
    ),
    "route_prefixes": (
        "/api/live-bonus",
        "/live-bonus/",
    ),
}

_ROOMS: Dict[int, Dict[str, Any]] = {}


def _room(channel_id: int) -> Dict[str, Any]:
    if channel_id not in _ROOMS:
        _ROOMS[channel_id] = {
            "countdown_ends_at": 0,
            "countdown_text": "STREAM STARTET IN",
            "countdown_guest_url": "",
            "countdown_image": "",
            "ticker": "",
        }
    return _ROOMS[channel_id]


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
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/live-bonus/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/live-bonus/livebonus.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/live-bonus/livebonus.css?v=1.2.0-core">'
        f'<script src="{html.escape(prefix, quote=True)}/live-bonus/livebonus.js?v=1.2.0-core" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/live-bonus/livebonus.css")
    def lb_css():
        f = ASSET_DIR / "livebonus.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/live-bonus/livebonus.js")
    def lb_js():
        f = ASSET_DIR / "livebonus.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/live-bonus/{channel_id}/state")
    def api_lb_state(channel_id: int):
        r = _room(channel_id)
        return JSONResponse({"ok": True, **r}, headers={"Cache-Control": "no-store"})

    @router.post("/api/live-bonus/{channel_id}/{action}")
    async def api_lb_action(channel_id: int, action: str, request: Request):
        from app import require_live_channel
        require_live_channel(request, channel_id)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}

        r = _room(channel_id)
        now = time.time()

        if action == "countdown":
            secs = max(0, min(7200, int(body.get("seconds") or 0)))
            r["countdown_ends_at"] = (now + secs) if secs > 0 else 0
            if "text" in body:
                r["countdown_text"] = (str(body.get("text") or "").strip() or "STREAM STARTET IN")[:120]
            if "guest_url" in body:
                r["countdown_guest_url"] = str(body.get("guest_url") or "").strip()[:300]
            if "image_url" in body:
                r["countdown_image"] = str(body.get("image_url") or "").strip()[:300]
        elif action == "ticker":
            r["ticker"] = str(body.get("text") or "").strip()[:240]
        else:
            raise HTTPException(404, "Unbekannte Aktion.")

        return JSONResponse({"ok": True})

    app.include_router(router)
