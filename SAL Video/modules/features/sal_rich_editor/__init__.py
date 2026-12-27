"""SAL Text-Editor & Emoji-Picker — Formatierungsleiste & Emoji-Auswahl für Beschreibungen, Kommentare, Beiträge & Playlists."""
import html
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_rich_editor",
    "name": "SAL Text-Editor & Emoji-Picker",
    "version": "1.1.0",
    "description": (
        "Formatierungs-Werkzeugleiste (Fett, Kursiv, Unterstrichen, Durchgestrichen, Liste, Zitat, Code, Zeitstempel) "
        "und großer Emoji-Picker (inkl. Suche & Kategorien) für Videobeschreibungen, Kommentare, Beiträge und Playlist-Beschreibungen."
    ),
    "route_prefixes": ("/rich-editor/",),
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
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/rich-editor/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/rich-editor/richeditor.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/rich-editor/richeditor.css?v=1.1.0">'
        f'<script src="{html.escape(prefix, quote=True)}/rich-editor/richeditor.js?v=1.1.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    @router.get("/rich-editor/richeditor.css")
    def re_css_asset():
        f = ASSET_DIR / "richeditor.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/rich-editor/richeditor.js")
    def re_js_asset():
        f = ASSET_DIR / "richeditor.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    app.include_router(router)
