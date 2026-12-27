"""SAL Timeline Video-Vorschau — Vorschau-Frame beim Überfahren der Video-Zeitleiste."""
import html
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_timeline_preview",
    "name": "SAL Timeline Video-Vorschau",
    "version": "1.0.0",
    "description": "Zeigt beim Überfahren oder Berühren der Video-Zeitleiste (Seekbar) sofort ein schwebendes Vorschau-Fenster mit Bildausschnitt und Zeitstempel an.",
    "route_prefixes": (
        "/timeline-preview/",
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
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/timeline-preview/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/timeline-preview/timelinepreview.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/timeline-preview/timelinepreview.css?v=1.0.0">'
        f'<script src="{html.escape(prefix, quote=True)}/timeline-preview/timelinepreview.js?v=1.0.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/timeline-preview/timelinepreview.css")
    def tp_css_asset():
        f = ASSET_DIR / "timelinepreview.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/timeline-preview/timelinepreview.js")
    def tp_js_asset():
        f = ASSET_DIR / "timelinepreview.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    app.include_router(router)
