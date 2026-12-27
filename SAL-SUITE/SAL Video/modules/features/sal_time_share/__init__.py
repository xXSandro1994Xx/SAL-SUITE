"""SAL TimeShare — Teilen-Funktion mit Live-Zeitpunkt & manueller Minuten-/Sekunden-Anpassung unter Videos."""
import html
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_time_share",
    "name": "SAL TimeShare",
    "version": "1.0.0",
    "description": (
        "Teilen-Funktion mit Live-Zeitpunkt unter jedem Video: aktualisiert den Link automatisch mit der "
        "laufenden Videoposition, erlaubt manuelle Anpassung (Minuten & Sekunden) und springt beim Öffnen direkt hin."
    ),
    "route_prefixes": ("/time-share/",),
}


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/time-share/timeshare.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/time-share/timeshare.css?v=1.0.0">'
        f'<script src="{html.escape(prefix, quote=True)}/time-share/timeshare.js?v=1.0.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/time-share/timeshare.css")
    def ts_css_asset():
        f = ASSET_DIR / "timeshare.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/time-share/timeshare.js")
    def ts_js_asset():
        f = ASSET_DIR / "timeshare.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    app.include_router(router)
