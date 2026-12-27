"""Modul- und Plugin-Manager mit Routen-Guard für SAL Music."""
import html
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool
import asyncio
import time

APP_DIR = Path(__file__).resolve().parent
PLUGINS_DIR = APP_DIR / "plugins"
MODULES_DIR = APP_DIR / "modules"

MUSIC_MODULES: Dict[str, Dict[str, Any]] = {}
MUSIC_PLUGINS: Dict[str, Dict[str, Any]] = {}

PROTECTED_PREFIXES = (
    "/login",
    "/logout",
    "/register",
    "/sso/",
    "/health",
    "/impressum",
    "/static/",
    "/cp/admin/modules",
    "/admin/modules",
    "/api/admin/modules",
)


def register_music_module(
    module_id: str,
    name: str,
    description: str,
    category: str,
    source: str,
    *,
    route_prefixes: Iterable[str] = (),
    regex_paths: Iterable[str] = (),
    core: bool = False,
) -> Dict[str, Any]:
    entry = {
        "id": module_id.strip(),
        "name": name,
        "description": description,
        "category": category,
        "source": source,
        "route_prefixes": tuple(route_prefixes),
        "regex_paths": tuple(regex_paths),
        "core": bool(core),
    }
    MUSIC_MODULES[entry["id"]] = entry
    return entry


def register_default_music_modules() -> Dict[str, Dict[str, Any]]:
    if MUSIC_MODULES:
        return MUSIC_MODULES

    register_music_module(
        "core_music",
        "Musik-Kern, Streaming & Authentifizierung",
        "Anmeldung, Suite-SSO, Audio-Streaming, Künstlerprofile, Alben und Admin-Basis.",
        "Systemkern",
        "app/main.py · app/models.py · app/db.py",
        core=True,
    )
    register_music_module(
        "playlists",
        "Playlisten & Freigabelinks",
        "Eigene Playlisten verwalten, Titel zuordnen und widerrufbare Freigabelinks teilen.",
        "Hörer-Funktionen",
        "app/modules/playlists.py",
        route_prefixes=("/playlists", "/api/playlists", "/shared-playlists"),
    )
    register_music_module(
        "downloads",
        "Downloads & Meine Downloads",
        "Titel-Downloads (mit Künstlerfreigabe) und persönliche Download-Übersicht.",
        "Hörer-Funktionen",
        "app/modules/downloads.py",
        route_prefixes=("/downloads",),
        regex_paths=(r"^/tracks/\d+/download$",),
    )
    register_music_module(
        "comments_social",
        "Kommentare, Reaktionen, Favoriten & Abos",
        "Kommentare an Titeln/Alben, Dislikes/Reaktionen, Favoriten und Künstler-Abonnements.",
        "Community",
        "app/main.py",
        regex_paths=(
            r"^/tracks/\d+/(comments|reaction|favorite)$",
            r"^/albums/\d+/comments$",
            r"^/artists/\d+/subscribe$",
        ),
    )
    register_music_module(
        "labels",
        "Label-CP & Kollaborationsalben",
        "Label-Verwaltung, Label-Profile, Manager-Zuordnung und Kollaborationsalben.",
        "Künstler & Labels",
        "app/main.py",
        route_prefixes=("/labels", "/cp/label", "/admin/labels"),
    )
    register_music_module(
        "moderation",
        "Freigabe-Warteschlange & Moderation",
        "Prüfung, Freigabe und Ablehnung von Künstler-Uploads.",
        "Verwaltung",
        "app/main.py",
        route_prefixes=("/moderation",),
        regex_paths=(r"^/admin/tracks/\d+/review$",),
    )
    register_music_module(
        "musicbrainz",
        "MusicBrainz-Import",
        "Suche und Übernahme öffentlicher Künstler-Metadaten aus MusicBrainz.",
        "Integrationen",
        "app/main.py",
        route_prefixes=("/admin/musicbrainz", "/api/musicbrainz"),
    )
    register_music_module(
        "video_integration",
        "Musikvideos & SAL-Videos-Brücke",
        "Musikvideo-Wiedergabe sowie interne Synchronisation mit SAL Videos.",
        "Integrationen",
        "app/main.py",
        route_prefixes=("/api/platform/video/",),
        regex_paths=(r"^/tracks/\d+/video(?:/.*)?$",),
    )
    register_music_module(
        "agency_api",
        "SAL Agency API-Synchronisation",
        "Externe API-Endpunkte für Künstler-Export, Katalog-Sync und Releases aus SAL Agency.",
        "Integrationen",
        "app/main.py",
        route_prefixes=("/api/agency/",),
    )
    return MUSIC_MODULES


def ensure_music_module_table(db) -> None:
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS music_module_settings ("
            "key VARCHAR(64) PRIMARY KEY, "
            "value TEXT NOT NULL DEFAULT ''"
            ")"
        )
    )
    db.commit()


def get_disabled_modules(db) -> set:
    try:
        ensure_music_module_table(db)
        row = db.execute(
            text("SELECT value FROM music_module_settings WHERE key = 'disabled_modules'")
        ).fetchone()
    except Exception:
        return set()
    if not row or not row[0]:
        return set()
    return {item.strip() for item in str(row[0]).split(",") if item.strip()}


def set_module_enabled(db, module_id: str, enabled: bool) -> bool:
    register_default_music_modules()
    mid = module_id.strip()
    mod = MUSIC_MODULES.get(mid)
    if mod and mod.get("core") and not enabled:
        return False
    ensure_music_module_table(db)
    disabled = get_disabled_modules(db)
    if enabled:
        disabled.discard(mid)
    else:
        disabled.add(mid)
    val = ",".join(sorted(disabled))
    existing = db.execute(
        text("SELECT 1 FROM music_module_settings WHERE key = 'disabled_modules'")
    ).fetchone()
    if existing:
        db.execute(
            text("UPDATE music_module_settings SET value = :v WHERE key = 'disabled_modules'"),
            {"v": val},
        )
    else:
        db.execute(
            text("INSERT INTO music_module_settings (key, value) VALUES ('disabled_modules', :v)"),
            {"v": val},
        )
    db.commit()
    return True


def is_module_enabled(db, module_id: str) -> bool:
    register_default_music_modules()
    mod = MUSIC_MODULES.get(module_id)
    if mod and mod.get("core"):
        return True
    return module_id not in get_disabled_modules(db)


def scan_and_load_music_plugins(app=None, SessionLocal=None, require_admin=None, page=None) -> Dict[str, Dict[str, Any]]:
    global MUSIC_PLUGINS
    register_default_music_modules()
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    registry: Dict[str, Dict[str, Any]] = {}
    for file_path in sorted(PLUGINS_DIR.glob("*.py")):
        if file_path.name == "__init__.py":
            continue
        stem = file_path.stem
        mod_name = f"sal_music_plugin_{stem}"
        info = {
            "id": stem,
            "name": stem,
            "version": "1.0",
            "description": "SAL Music Plugin",
            "file_path": str(file_path),
            "rel_path": f"app/plugins/{file_path.name}",
            "route_prefixes": (),
            "module": None,
            "error": None,
        }
        try:
            spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                meta = getattr(mod, "PLUGIN_META", None)
                if isinstance(meta, dict):
                    info["id"] = str(meta.get("id") or stem).strip()
                    info["name"] = str(meta.get("name") or stem)
                    info["version"] = str(meta.get("version") or "1.0")
                    info["description"] = str(meta.get("description") or "")
                    rp = meta.get("route_prefixes") or ()
                    info["route_prefixes"] = tuple(rp) if isinstance(rp, (list, tuple, set)) else ()
                info["module"] = mod
                if app is not None:
                    tag = f"_music_plugin_registered_{info['id']}"
                    if not getattr(app, tag, False):
                        if hasattr(mod, "register_plugin"):
                            mod.register_plugin(app, SessionLocal, require_admin, page)
                        elif hasattr(mod, "router"):
                            app.include_router(getattr(mod, "router"))
                        setattr(app, tag, True)
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        registry[info["id"]] = info
    MUSIC_PLUGINS = registry
    return MUSIC_PLUGINS


def _matches_prefix(path: str, prefix: str) -> bool:
    if not prefix:
        return False
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


def find_blocked_music_module(path: str, disabled_ids: set) -> Optional[Dict[str, Any]]:
    if not disabled_ids:
        return None
    for protected in PROTECTED_PREFIXES:
        if _matches_prefix(path, protected):
            return None
    register_default_music_modules()

    for mid, mod in MUSIC_MODULES.items():
        if mod.get("core") or mid not in disabled_ids:
            continue
        for rp in mod.get("route_prefixes", ()):
            if _matches_prefix(path, rp):
                return mod
        for rx in mod.get("regex_paths", ()):
            if re.match(rx, path):
                return mod

    for pid, pinfo in MUSIC_PLUGINS.items():
        if pid not in disabled_ids:
            continue
        for rp in pinfo.get("route_prefixes", ()):
            if _matches_prefix(path, rp):
                return pinfo

    return None


def install_music_module_guard(app, SessionLocal):
    if getattr(app, "_sal_music_module_guard", False):
        return
    register_default_music_modules()

    cache = {"until": 0.0, "ids": set()}
    lock = asyncio.Lock()

    def load_disabled():
        with SessionLocal() as db:
            return get_disabled_modules(db)

    @app.middleware("http")
    async def music_module_guard_middleware(request: Request, call_next):
        path = request.url.path or "/"
        for protected in PROTECTED_PREFIXES:
            if _matches_prefix(path, protected):
                return await call_next(request)
        if time.monotonic() >= cache["until"]:
            async with lock:
                if time.monotonic() >= cache["until"]:
                    cache["ids"] = await run_in_threadpool(load_disabled)
                    cache["until"] = time.monotonic() + 2.0
        disabled_ids = cache["ids"]

        blocked = find_blocked_music_module(path, disabled_ids)
        if blocked is not None:
            name = str(blocked.get("name") or blocked.get("id") or "Modul")
            mid = str(blocked.get("id") or "")
            accept = (request.headers.get("accept") or "").lower()
            if path.startswith("/api/") or "application/json" in accept:
                return JSONResponse(
                    {"ok": False, "detail": f"Modul '{name}' ist deaktiviert.", "module_id": mid},
                    status_code=503,
                )
            return HTMLResponse(
                f"<!doctype html><html lang='de'><head><meta charset='utf-8'><title>Modul deaktiviert</title></head>"
                f"<body style='font-family:system-ui;background:#111827;color:#f3f4f6;padding:40px'>"
                f"<h1>⏸️ Modul deaktiviert</h1>"
                f"<p>Das SAL-Music-Modul <strong>{html.escape(name)}</strong> (<code>{html.escape(mid)}</code>) ist derzeit deaktiviert.</p>"
                f"<p><a style='color:#60a5fa' href='/'>← Zur Startseite</a> · "
                f"<a style='color:#60a5fa' href='/cp/admin/modules'>🧩 Module &amp; Plugins verwalten</a></p></body></html>",
                status_code=503,
            )
        return await call_next(request)

    app._sal_music_module_guard = True


def get_music_modules_view_data(db) -> Dict[str, Any]:
    register_default_music_modules()
    disabled = get_disabled_modules(db)
    modules = [
        {
            "id": mid,
            "name": m["name"],
            "description": m["description"],
            "category": m["category"],
            "source": m["source"],
            "core": m["core"],
            "enabled": True if m["core"] else (mid not in disabled),
        }
        for mid, m in MUSIC_MODULES.items()
    ]
    plugins = [
        {
            "id": pid,
            "name": p["name"],
            "version": p["version"],
            "description": p.get("description") or "",
            "rel_path": p["rel_path"],
            "enabled": (pid not in disabled) and not p.get("error"),
            "error": p.get("error"),
        }
        for pid, p in sorted(MUSIC_PLUGINS.items())
    ]
    return {"modules": modules, "plugins": plugins}


def install_music_module_routes(app, get_db, SessionLocal, require_admin, csrf_token, checked_form, page):
    @app.get("/cp/admin/modules", response_class=HTMLResponse)
    def admin_modules_page(request: Request, db=Depends(get_db)):
        require_admin(request, db)
        register_default_music_modules()
        disabled = get_disabled_modules(db)
        token = csrf_token(request)

        mod_rows = ""
        for mid, mod in MUSIC_MODULES.items():
            is_core = mod["core"]
            is_dis = (not is_core) and (mid in disabled)
            status = "🟢 Immer aktiv (Kern)" if is_core else ("⏸️ Deaktiviert" if is_dis else "🟢 Aktiv")
            if is_core:
                action = "<span>Geschützt</span>"
            else:
                action = (
                    '<form method="post" action="/admin/modules/toggle" style="margin:0">'
                    f'<input type="hidden" name="csrf_token" value="{html.escape(token)}">'
                    f'<input type="hidden" name="module_id" value="{html.escape(mid)}">'
                    f'<input type="hidden" name="enable" value="{"true" if is_dis else "false"}">'
                    f'<button type="submit">{"▶️ Aktivieren" if is_dis else "⏸️ Deaktivieren"}</button></form>'
                )
            mod_rows += (
                f"<tr><td><strong>{html.escape(mod['name'])}</strong><br><small>{html.escape(mod['description'])}</small></td>"
                f"<td>{html.escape(mod['category'])}</td>"
                f"<td><code>{html.escape(mod['source'])}</code></td>"
                f"<td>{status}</td><td>{action}</td></tr>"
            )

        plugin_rows = ""
        for pid, pinfo in sorted(MUSIC_PLUGINS.items()):
            is_dis = pid in disabled
            status = f"⚠️ {html.escape(pinfo['error'])}" if pinfo.get("error") else ("⏸️ Deaktiviert" if is_dis else "🟢 Aktiv")
            action = (
                '<form method="post" action="/admin/modules/toggle" style="margin:0">'
                f'<input type="hidden" name="csrf_token" value="{html.escape(token)}">'
                f'<input type="hidden" name="module_id" value="{html.escape(pid)}">'
                f'<input type="hidden" name="enable" value="{"true" if is_dis else "false"}">'
                f'<button type="submit">{"▶️ Aktivieren" if is_dis else "⏸️ Deaktivieren"}</button></form>'
            )
            plugin_rows += (
                f"<tr><td><strong>🔌 {html.escape(pinfo['name'])}</strong> v{html.escape(pinfo['version'])}<br>"
                f"<small>{html.escape(pinfo.get('description') or '')}</small></td>"
                f"<td><code>{html.escape(pinfo['rel_path'])}</code></td><td>{status}</td><td>{action}</td></tr>"
            )

        return HTMLResponse(
            f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>Module &amp; Plugins · SAL Music</title>
            <style>body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:28px}}
            .wrap{{max-width:1100px;margin:auto}}a{{color:#38bdf8}}table{{width:100%;border-collapse:collapse;background:#1e293b;border-radius:10px;overflow:hidden;margin:14px 0 28px}}
            th,td{{padding:12px;border-bottom:1px solid #334155;text-align:left;vertical-align:top}}button{{padding:6px 12px;border-radius:8px;border:0;background:#2563eb;color:#fff;cursor:pointer}}
            code{{background:#0f172a;padding:2px 6px;border-radius:5px;font-size:12px}}</style></head>
            <body><main class="wrap">
            <p><a href="/admin#module">← Zurück zum Admin CP</a></p>
            <h1>🧩 Module &amp; Plugins (SAL Music)</h1>
            <p>Aktiviere oder deaktiviere einzelne Funktionsbereiche. Deaktivierte Module sperren ihre Routen mit HTTP 503, ohne Datenbankdaten zu löschen.</p>
            <form method="post" action="/admin/modules/scan" style="margin:10px 0">
                <input type="hidden" name="csrf_token" value="{html.escape(token)}">
                <button type="submit">🔄 app/plugins/ neu scannen</button>
            </form>
            <table><thead><tr><th>Modul</th><th>Kategorie</th><th>Dateien</th><th>Status</th><th>Aktion</th></tr></thead><tbody>{mod_rows}</tbody></table>
            <h2>🔌 Dynamische Plugins (<code>app/plugins/</code>)</h2>
            <table><thead><tr><th>Plugin</th><th>Datei</th><th>Status</th><th>Aktion</th></tr></thead>
            <tbody>{plugin_rows or '<tr><td colspan="4">Noch keine Zusatz-Plugins vorhanden.</td></tr>'}</tbody></table>
            </main></body></html>"""
        )

    @app.post("/admin/modules/toggle")
    async def admin_toggle_music_module(request: Request, db=Depends(get_db)):
        require_admin(request, db)
        form = await checked_form(request)
        module_id = str(form.get("module_id", "")).strip()
        wanted = str(form.get("enable", "true")).lower() in ("true", "1", "yes", "on")
        if not set_module_enabled(db, module_id, wanted):
            raise HTTPException(400, "Kernmodule können nicht deaktiviert werden.")
        return RedirectResponse("/admin#module", status_code=303)

    @app.post("/admin/modules/scan")
    async def admin_scan_music_plugins(request: Request, db=Depends(get_db)):
        require_admin(request, db)
        await checked_form(request)
        scan_and_load_music_plugins(app, SessionLocal, require_admin, page)
        return RedirectResponse("/admin#module", status_code=303)

    @app.get("/api/admin/modules")
    def api_music_modules(request: Request, db=Depends(get_db)):
        require_admin(request, db)
        register_default_music_modules()
        disabled = get_disabled_modules(db)
        return JSONResponse({
            "ok": True,
            "modules": [
                {
                    "id": mid,
                    "name": m["name"],
                    "category": m["category"],
                    "core": m["core"],
                    "enabled": True if m["core"] else (mid not in disabled),
                }
                for mid, m in MUSIC_MODULES.items()
            ],
            "plugins": [
                {
                    "id": pid,
                    "name": p["name"],
                    "version": p["version"],
                    "enabled": (pid not in disabled) and not p.get("error"),
                    "error": p.get("error"),
                }
                for pid, p in sorted(MUSIC_PLUGINS.items())
            ],
        })

    @app.post("/api/admin/modules/toggle")
    async def api_toggle_music_module(request: Request, db=Depends(get_db)):
        require_admin(request, db)
        form = await checked_form(request)
        module_id = str(form.get("module_id", "")).strip()
        wanted = str(form.get("enable", "true")).lower() in ("true", "1", "yes", "on")
        if not set_module_enabled(db, module_id, wanted):
            raise HTTPException(400, "Kernmodule können nicht deaktiviert werden.")
        return JSONResponse({"ok": True, "module_id": module_id, "enabled": wanted})
