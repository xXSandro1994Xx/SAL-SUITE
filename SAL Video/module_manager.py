"""Modul- und Plugin-Manager mit Routen-Guard sowie ZIP-Upload & -Download für SAL Videos."""
import html
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote, urlencode

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

BASE_DIR = Path(__file__).resolve().parent
PLUGINS_DIR = BASE_DIR / "plugins"
MODULES_DIR = BASE_DIR / "modules"

VIDEO_MODULES: Dict[str, Dict[str, Any]] = {}
VIDEO_PLUGINS: Dict[str, Dict[str, Any]] = {}

PROTECTED_PREFIXES = (
    "/login",
    "/logout",
    "/register",
    "/suite-login",
    "/admin/modules",
    "/api/admin/modules",
    "/admin-ajax.js",
    "/site-logo",
    "/social-logo.png",
)


def register_video_module(
    module_id: str,
    name: str,
    description: str,
    category: str,
    source: str,
    *,
    route_prefixes: Iterable[str] = (),
    exact_paths: Iterable[str] = (),
    admin_sections: Iterable[str] = (),
    core: bool = False,
) -> Dict[str, Any]:
    entry = {
        "id": module_id.strip(),
        "name": name,
        "description": description,
        "category": category,
        "source": source,
        "route_prefixes": tuple(route_prefixes),
        "exact_paths": tuple(exact_paths),
        "admin_sections": tuple(admin_sections),
        "core": bool(core),
    }
    VIDEO_MODULES[entry["id"]] = entry
    return entry


def register_default_video_modules() -> Dict[str, Dict[str, Any]]:
    if VIDEO_MODULES:
        return VIDEO_MODULES

    register_video_module("karaoke", "SAL Karaoke", "Karaoke-Abende, DJ-Team und Gästeliste",
                          "Community", "modules/karaoke.py · modules/karaoke.html", route_prefixes=("/karaoke",))
    register_video_module("sing_live", "Sing einen Song (Online-Karaoke Live)", "Online-Karaoke Livestream: Gäste singen abwechselnd oder gemeinsam groß im Vordergrund mit YouTube, SAL Music, Kanälen & Uploads",
                          "Community", "modules/sing_live.py · modules/sing_live.html", route_prefixes=("/sing-live", "/api/sing-live"))
    register_video_module(
        "core_video",
        "Video-Kern, Authentifizierung & Kanäle",
        "Anmeldung, Suite-SSO, Video-Wiedergabe, Kanalverwaltung und Admin-Basis.",
        "Systemkern",
        "app.py · admin.py · video_metrics.py · watermark.py",
        core=True,
    )
    register_video_module(
        "live_studio",
        "Live-Studio, WHIP/RTMP & Live-Chat",
        "Kanal-Livestreams, Streamschlüssel, Webcam-Modus, Gäste-Einladungen, Restreamer und Chat-Embed.",
        "Streaming & Medien",
        "app.py · live-studio.js",
        route_prefixes=("/studio/live", "/live/", "/api/live/", "/live-studio.js"),
    )
    register_video_module(
        "shorts",
        "Shorts-Feed & Verknüpfungen",
        "Vertikaler Shorts-Player, Kurzvideo-Interaktionen und Verknüpfung zu regulären Videos.",
        "Streaming & Medien",
        "app.py · short-interactions.js",
        route_prefixes=("/shorts", "/api/shorts"),
    )
    register_video_module(
        "podcasts",
        "Podcasts & Episoden",
        "Podcast-Erstellung, Cover-Uploads, Episoden-Verwaltung und Podcast-Seiten.",
        "Streaming & Medien",
        "modules/podcasts.py · podcast-popup.js",
        route_prefixes=("/podcasts", "/studio/podcasts", "/api/podcasts", "/podcast-popup.js"),
    )
    register_video_module(
        "playlists",
        "Playlisten & Freigabelinks",
        "Playlist-Verwaltung, Startseiten-Sortierung und widerrufbare Freigabelinks.",
        "Streaming & Medien",
        "modules/playlists.py",
        route_prefixes=("/playlists", "/playlist/", "/api/playlists", "/shared-playlists"),
    )
    register_video_module(
        "interactions",
        "Interaktionen, Abos & Benachrichtigungen",
        "Kommentare, Reaktionen, Kanal-Abonnements und Benachrichtigungen.",
        "Community",
        "interactions.py",
        route_prefixes=("/notifications", "/subscriptions", "/api/subscriptions", "/api/notifications"),
    )
    register_video_module(
        "ads",
        "Werbekampagnen",
        "Pre-Roll-Video-Werbung und Kampagnenverwaltung im Admin-Bereich.",
        "Monetarisierung & Integration",
        "ads.py",
        route_prefixes=("/admin/ads", "/api/ads", "/ads/"),
        admin_sections=("ads",),
    )
    register_video_module(
        "memberships",
        "Premium/VIP, PayPal, SAL Movies & Kanal-Mitgliedschaften",
        "Premium/VIP-Abos (PayPal & Vorkasse), SAL Movies, VIP-Gruppen bis 10 Personen und Kanal-Mitgliedschaften.",
        "Monetarisierung & Integration",
        "app.py · admin.py · modules/subscriptions.py",
        route_prefixes=("/paypal/", "/bank-orders", "/memberships", "/vip-group", "/movies", "/studio/memberships"),
        admin_sections=("paypal",),
    )
    register_video_module(
        "youtube_bridge",
        "YouTube-Import & OAuth-Export",
        "Import über yt-dlp sowie Kanalverknüpfung und Export zu YouTube.",
        "Monetarisierung & Integration",
        "youtube_oauth.py · youtube-import.js",
        route_prefixes=("/api/youtube-import", "/youtube-import.js", "/youtube/", "/admin/youtube"),
        admin_sections=("youtube",),
    )
    register_video_module(
        "music_labels",
        "SAL Music, Topic-Kanäle & Labels",
        "Verbindung zu SAL Music, Künstler-Topic-Kanäle, Label-Seiten und Musikvideo-Zuordnung.",
        "Monetarisierung & Integration",
        "app.py · music-studio.js · music-playlist.js",
        route_prefixes=("/Topic/", "/label/", "/labels", "/music-studio.js", "/music-playlist.js"),
        exact_paths=("/label",),
    )
    register_video_module(
        "cloud_attach",
        "SAL Cloud Videoverknüpfung",
        "Direkte Verknüpfung von Mediendateien aus SAL Cloud als Kanalvideos.",
        "Monetarisierung & Integration",
        "app.py",
        route_prefixes=("/api/cloud/",),
    )
    register_video_module(
        "storage_compression",
        "Speicherverbrauch & Video-Komprimierung",
        "Speicheranalyse pro Bereich/Kanal sowie verlustarme FFmpeg-Komprimierung (H.264/MP4).",
        "Streaming & Medien",
        "modules/storage_compression.py",
        route_prefixes=("/admin/storage/", "/api/admin/storage/"),
        admin_sections=("storage",),
    )
    register_video_module(
        "mini_player",
        "YouTube-Mini-Player (Unten rechts)",
        "Lässt laufende Videos beim Seitenwechsel als kompakten Mini-Player unten rechts offen (jederzeit aktivier- oder deaktivierbar).",
        "Streaming & Medien",
        "mini-player.js",
        route_prefixes=("/mini-player.js",),
    )
    from modules.features import FEATURES
    for feature in FEATURES:
        meta = feature.FEATURE_META
        register_video_module(meta["id"], meta["name"], meta["description"], "Systemfunktionen",
                              f"modules/features/{meta['id']}/__init__.py",
                              route_prefixes=meta.get("route_prefixes", ()))
    return VIDEO_MODULES


def get_disabled_modules(db) -> set:
    try:
        row = db.execute("SELECT value FROM video_settings WHERE key='disabled_modules'").fetchone()
    except Exception:
        return set()
    if not row or not row["value"]:
        return set()
    return {item.strip() for item in row["value"].split(",") if item.strip()}


def set_module_enabled(db, module_id: str, enabled: bool) -> bool:
    register_default_video_modules()
    mid = module_id.strip()
    mod = VIDEO_MODULES.get(mid)
    if mod and mod.get("core") and not enabled:
        return False
    disabled = get_disabled_modules(db)
    if enabled:
        disabled.discard(mid)
    else:
        disabled.add(mid)
    val = ",".join(sorted(disabled))
    db.execute(
        "INSERT INTO video_settings (key, value) VALUES ('disabled_modules', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (val,),
    )
    try:
        from modules.cache_layer import invalidate_settings_cache
        invalidate_settings_cache()
    except Exception:
        pass
    return True


def is_module_enabled(db, module_id: str) -> bool:
    register_default_video_modules()
    mod = VIDEO_MODULES.get(module_id)
    if mod and mod.get("core"):
        return True
    return module_id not in get_disabled_modules(db)


def get_disabled_admin_sections(db) -> set:
    register_default_video_modules()
    disabled = get_disabled_modules(db)
    secs = set()
    for mid, mod in VIDEO_MODULES.items():
        if mid in disabled and not mod.get("core"):
            secs.update(mod.get("admin_sections", ()))
    return secs


def scan_and_load_video_plugins(app=None, database=None, current=None, page=None, prefix="/SALVideos") -> Dict[str, Dict[str, Any]]:
    global VIDEO_PLUGINS
    register_default_video_modules()
    try:
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    registry: Dict[str, Dict[str, Any]] = {}
    if not PLUGINS_DIR.is_dir():
        VIDEO_PLUGINS = registry
        return VIDEO_PLUGINS
    plugin_entries: List[tuple[str, Path, bool]] = []
    for file_path in sorted(PLUGINS_DIR.glob("*.py")):
        if file_path.name == "__init__.py":
            continue
        plugin_entries.append((file_path.stem, file_path, False))
    for sub_dir in sorted(PLUGINS_DIR.iterdir()):
        if not sub_dir.is_dir() or sub_dir.name.startswith((".", "_")):
            continue
        entry_py = sub_dir / "plugin.py"
        if not entry_py.is_file():
            entry_py = sub_dir / "__init__.py"
        if entry_py.is_file():
            plugin_entries.append((sub_dir.name, entry_py, True))

    for stem, file_path, is_pkg_dir in plugin_entries:
        mod_name = f"sal_video_plugin_{re.sub(r'[^A-Za-z0-9_]', '_', stem)}"
        rel_p = f"plugins/{file_path.parent.name}/{file_path.name}" if is_pkg_dir else f"plugins/{file_path.name}"
        info = {
            "id": stem,
            "name": stem,
            "version": "1.0",
            "description": "SAL Videos Plugin",
            "file_path": str(file_path),
            "pkg_dir": str(file_path.parent) if is_pkg_dir else "",
            "rel_path": rel_p,
            "route_prefixes": (),
            "module": None,
            "error": None,
        }
        try:
            manifest_path = file_path.parent / "plugin.json" if is_pkg_dir else None
            if manifest_path and manifest_path.is_file():
                try:
                    mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(mdata, dict):
                        info["id"] = str(mdata.get("id") or stem).strip()
                        info["name"] = str(mdata.get("name") or stem)
                        info["version"] = str(mdata.get("version") or "1.0")
                        info["description"] = str(mdata.get("description") or "")
                except Exception:
                    pass
            if info["id"] in VIDEO_MODULES:
                continue
            spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                meta = getattr(mod, "PLUGIN_META", None)
                if isinstance(meta, dict):
                    info["id"] = str(meta.get("id") or info["id"]).strip()
                    info["name"] = str(meta.get("name") or info["name"])
                    info["version"] = str(meta.get("version") or info["version"])
                    info["description"] = str(meta.get("description") or info["description"])
                    rp = meta.get("route_prefixes") or ()
                    info["route_prefixes"] = tuple(rp) if isinstance(rp, (list, tuple, set)) else ()
                info["module"] = mod
                if app is not None:
                    tag = f"_video_plugin_registered_{info['id']}"
                    if not getattr(app, tag, False):
                        if hasattr(mod, "register_plugin"):
                            mod.register_plugin(app, database, current, page, prefix)
                        elif hasattr(mod, "router"):
                            app.include_router(getattr(mod, "router"))
                        setattr(app, tag, True)
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        registry[info["id"]] = info
    VIDEO_PLUGINS = registry
    return VIDEO_PLUGINS


def build_module_zip_bytes(module_id: str) -> tuple[str, bytes]:
    """Erstellt ein herunterladbares ZIP-Archiv eines eingebauten Moduls inkl. plugin.json-Manifest."""
    register_default_video_modules()
    mod = VIDEO_MODULES.get(module_id)
    if not mod:
        raise HTTPException(404, "Modul nicht gefunden.")
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", module_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = {
            "id": mod["id"],
            "name": mod["name"],
            "description": mod["description"],
            "category": mod["category"],
            "source": mod["source"],
            "route_prefixes": list(mod.get("route_prefixes") or ()),
            "kind": "builtin_module",
        }
        zf.writestr(f"{safe_id}/plugin.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for raw_part in str(mod.get("source") or "").split("·"):
            rel = raw_part.strip()
            if not rel or ".." in rel:
                continue
            src_file = (BASE_DIR / rel).resolve()
            if src_file.is_file() and BASE_DIR in src_file.parents:
                zf.write(src_file, arcname=f"{safe_id}/{rel}")
                if src_file.name == "__init__.py" and src_file.parent.parent == MODULES_DIR / "features":
                    for asset in sorted(src_file.parent.iterdir()):
                        if asset.is_file() and asset != src_file:
                            zf.write(asset, arcname=f"{safe_id}/{asset.relative_to(BASE_DIR).as_posix()}")
    return f"sal-videos-modul-{safe_id}.zip", buf.getvalue()


def build_plugin_zip_bytes(plugin_id: str) -> tuple[str, bytes]:
    """Erstellt ein herunterladbares ZIP-Archiv eines dynamischen Plugins aus plugins/."""
    pinfo = VIDEO_PLUGINS.get(plugin_id)
    if not pinfo:
        raise HTTPException(404, "Plugin nicht gefunden.")
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", plugin_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        pkg_dir = Path(pinfo["pkg_dir"]) if pinfo.get("pkg_dir") else None
        if pkg_dir and pkg_dir.is_dir():
            for fp in sorted(pkg_dir.rglob("*")):
                if fp.is_file() and "__pycache__" not in fp.parts:
                    zf.write(fp, arcname=f"{safe_id}/{fp.relative_to(pkg_dir).as_posix()}")
        else:
            fp = Path(pinfo["file_path"])
            if fp.is_file():
                zf.write(fp, arcname=f"{safe_id}/plugin.py")
        manifest_arc = f"{safe_id}/plugin.json"
        if manifest_arc not in zf.namelist():
            manifest = {
                "id": pinfo["id"],
                "name": pinfo["name"],
                "version": pinfo.get("version") or "1.0",
                "description": pinfo.get("description") or "",
                "route_prefixes": list(pinfo.get("route_prefixes") or ()),
            }
            zf.writestr(manifest_arc, json.dumps(manifest, ensure_ascii=False, indent=2))
    return f"sal-videos-plugin-{safe_id}.zip", buf.getvalue()


def install_plugin_from_zip_bytes(raw_bytes: bytes, fallback_name: str = "plugin") -> Dict[str, Any]:
    """Prüft und installiert ein hochgeladenes Plugin-ZIP sicher in SAL Video/plugins/<slug>/."""
    if not raw_bytes or len(raw_bytes) > 20 * 1024 * 1024:
        raise HTTPException(422, "ZIP-Datei fehlt oder ist größer als 20 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise HTTPException(422, "Die hochgeladene Datei ist kein gültiges ZIP-Archiv.") from exc

    with zf:
        infos = [zi for zi in zf.infolist() if not zi.is_dir()]
        if not infos or len(infos) > 200:
            raise HTTPException(422, "ZIP-Archiv ist leer oder enthält zu viele Dateien (max. 200).")
        total_size = sum(zi.file_size for zi in infos)
        if total_size > 25 * 1024 * 1024:
            raise HTTPException(422, "Entpackte Größe überschreitet das Limit von 25 MB.")

        # Sicherheitscheck gegen Zip-Slip & Symlinks
        clean_entries: List[tuple[zipfile.ZipInfo, List[str]]] = []
        for zi in infos:
            fname = zi.filename.replace("\\", "/")
            if fname.startswith("/") or re.match(r"^[A-Za-z]:", fname):
                raise HTTPException(422, "Unsicherer Pfad im ZIP-Archiv erkannt.")
            parts = [p for p in fname.split("/") if p and p != "."]
            if not parts or any(p == ".." for p in parts):
                raise HTTPException(422, "Ungültige Pfadangabe (..) im ZIP-Archiv.")
            if parts[0] == "__MACOSX" or "__pycache__" in parts:
                continue
            # Symlink-Erkennung über Unix-Modus
            if ((zi.external_attr >> 16) & 0o170000) == 0o120000:
                raise HTTPException(422, "Symlinks in Plugin-ZIPs sind aus Sicherheitsgründen nicht erlaubt.")
            clean_entries.append((zi, parts))

        if not clean_entries:
            raise HTTPException(422, "ZIP-Archiv enthält keine nutzbaren Plugin-Dateien.")

        # Gemeinsamen Top-Level-Ordner erkennen (falls vorhanden)
        first_segs = {parts[0] for _, parts in clean_entries}
        strip_root = len(first_segs) == 1 and all(len(parts) > 1 for _, parts in clean_entries)
        normalized: List[tuple[zipfile.ZipInfo, str]] = []
        for zi, parts in clean_entries:
            rel_parts = parts[1:] if strip_root else parts
            normalized.append((zi, "/".join(rel_parts)))

        # Manifest / Einstiegsdatei bestimmen
        plugin_id = ""
        manifest_match = next((zi for zi, rel in normalized if rel.lower() == "plugin.json"), None)
        if manifest_match is not None:
            try:
                mdata = json.loads(zf.read(manifest_match).decode("utf-8"))
                if isinstance(mdata, dict) and mdata.get("id"):
                    plugin_id = str(mdata["id"]).strip()
            except Exception:
                pass
        if not plugin_id:
            base_candidate = next(iter(first_segs)) if strip_root else Path(fallback_name).stem
            plugin_id = base_candidate
        plugin_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", plugin_id.strip().lower()).strip("_")[:48]
        if not plugin_slug:
            raise HTTPException(422, "Konnte keinen gültigen Plugin-Namen aus dem ZIP ermitteln.")

        py_files = [rel for _, rel in normalized if rel.endswith(".py") and "/" not in rel]
        has_entry_py = any(rel in ("plugin.py", "__init__.py") for _, rel in normalized)
        if not has_entry_py and not py_files:
            raise HTTPException(422, "Kein Python-Plugin (plugin.py oder *.py) im ZIP-Archiv gefunden.")

        if plugin_id in register_default_video_modules() or plugin_slug in VIDEO_MODULES:
            raise HTTPException(400, "Diese Funktion ist bereits ein Systemmodul.")
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        target_dir = (PLUGINS_DIR / plugin_slug).resolve()
        if PLUGINS_DIR.resolve() not in target_dir.parents:
            raise HTTPException(422, "Ungültiges Plugin-Zielverzeichnis.")
        if target_dir.exists():
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        for zi, rel in normalized:
            dest = (target_dir / rel).resolve()
            if target_dir not in dest.parents:
                raise HTTPException(422, "Unsicherer Zielpfad beim Entpacken.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(zi))

        # Falls nur eine einzelne <name>.py im Root lag -> zusätzlich als plugin.py bereitstellen
        if not (target_dir / "plugin.py").is_file() and not (target_dir / "__init__.py").is_file() and py_files:
            shutil.copyfile(target_dir / py_files[0], target_dir / "plugin.py")

        return {"ok": True, "plugin_id": plugin_slug, "files": len(normalized)}


def _normalize_path(path: str, prefix: str) -> str:
    if prefix and (path == prefix or path.startswith(prefix + "/")):
        stripped = path[len(prefix):]
        return stripped or "/"
    return path or "/"


def _matches_prefix(path: str, prefix: str) -> bool:
    if not prefix:
        return False
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


def find_blocked_video_module(path: str, query_params: Any, disabled_ids: set, prefix: str = "/SALVideos") -> Optional[Dict[str, Any]]:
    if not disabled_ids:
        return None
    norm = _normalize_path(path, prefix)
    for protected in PROTECTED_PREFIXES:
        if _matches_prefix(norm, protected):
            return None
    register_default_video_modules()
    section = str(query_params.get("section") or "").strip() if query_params else ""

    for mid, mod in VIDEO_MODULES.items():
        if mod.get("core") or mid not in disabled_ids:
            continue
        if norm in mod.get("exact_paths", ()):
            return mod
        for rp in mod.get("route_prefixes", ()):
            if _matches_prefix(norm, rp):
                return mod
        if norm == "/admin" and section and section in mod.get("admin_sections", ()):
            return mod

    for pid, pinfo in VIDEO_PLUGINS.items():
        if pid not in disabled_ids:
            continue
        for rp in pinfo.get("route_prefixes", ()):
            if _matches_prefix(norm, rp):
                return pinfo

    return None


def install_video_module_guard(app, database, prefix: str = "/SALVideos"):
    if getattr(app, "_sal_video_module_guard", False):
        return
    register_default_video_modules()

    @app.middleware("http")
    async def video_module_guard_middleware(request: Request, call_next):
        norm = _normalize_path(request.url.path or "/", prefix)
        for protected in PROTECTED_PREFIXES:
            if _matches_prefix(norm, protected):
                return await call_next(request)
        try:
            with database() as db:
                disabled_ids = get_disabled_modules(db)
        except Exception:
            disabled_ids = set()
        request.state.disabled_video_modules = disabled_ids
        blocked = find_blocked_video_module(request.url.path or "/", request.query_params, disabled_ids, prefix)
        if blocked is not None:
            name = str(blocked.get("name") or blocked.get("id") or "Modul")
            mid = str(blocked.get("id") or "")
            accept = (request.headers.get("accept") or "").lower()
            if norm.startswith("/api/") or "application/json" in accept:
                return JSONResponse(
                    {"ok": False, "detail": f"Modul '{name}' ist deaktiviert.", "module_id": mid},
                    status_code=503,
                )
            return HTMLResponse(
                f"<!doctype html><html lang='de'><head><meta charset='utf-8'><title>Modul deaktiviert</title></head>"
                f"<body style='font-family:system-ui;background:#0f0f0f;color:#f1f1f1;padding:40px'>"
                f"<h1>⏸️ Modul deaktiviert</h1>"
                f"<p>Das SAL-Videos-Modul <strong>{html.escape(name)}</strong> (<code>{html.escape(mid)}</code>) ist derzeit deaktiviert.</p>"
                f"<p><a style='color:#60a5fa' href='{html.escape(prefix)}/'>← Zur Startseite</a> · "
                f"<a style='color:#60a5fa' href='{html.escape(prefix)}/admin?section=modules'>🧩 Module &amp; Plugins verwalten</a></p></body></html>",
                status_code=503,
            )
        return await call_next(request)

    app._sal_video_module_guard = True


def render_modules_admin_section(db, prefix: str = "/SALVideos") -> str:
    register_default_video_modules()
    disabled = get_disabled_modules(db)
    mod_rows = ""
    for mid, mod in VIDEO_MODULES.items():
        is_core = mod["core"]
        is_dis = (not is_core) and (mid in disabled)
        status = "🟢 Immer aktiv (Kern)" if is_core else ("⏸️ Deaktiviert" if is_dis else "🟢 Aktiv")
        dl_btn = f'<a class="button secondary" href="{html.escape(prefix)}/admin/modules/{quote(mid)}/download-zip" style="padding:6px 10px;font-size:12px">⬇ ZIP</a>'
        if is_core:
            action = f'<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center"><span>Geschützt</span>{dl_btn}</div>'
        else:
            action = (
                f'<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">'
                f'<form method="post" action="{html.escape(prefix)}/admin/modules/toggle" style="margin:0">'
                f'<input type="hidden" name="module_id" value="{html.escape(mid)}">'
                f'<input type="hidden" name="enable" value="{"true" if is_dis else "false"}">'
                f'<button type="submit">{"▶️ Aktivieren" if is_dis else "⏸️ Deaktivieren"}</button></form>{dl_btn}</div>'
            )
        mod_rows += (
            f"<tr><td><strong>{html.escape(mod['name'])}</strong><br><small>{html.escape(mod['description'])}</small></td>"
            f"<td>{html.escape(mod['category'])}</td>"
            f"<td><code>{html.escape(mod['source'])}</code></td>"
            f"<td>{status}</td><td>{action}</td></tr>"
        )

    plugin_rows = ""
    for pid, pinfo in sorted(VIDEO_PLUGINS.items()):
        is_dis = pid in disabled
        status = f"⚠️ {html.escape(pinfo['error'])}" if pinfo.get("error") else ("⏸️ Deaktiviert" if is_dis else "🟢 Aktiv")
        p_dl = f'<a class="button secondary" href="{html.escape(prefix)}/admin/plugins/{quote(pid)}/download-zip" style="padding:6px 10px;font-size:12px">⬇ ZIP</a>'
        p_del = (
            f'<form method="post" action="{html.escape(prefix)}/admin/plugins/{quote(pid)}/delete" style="margin:0" onsubmit="return confirm(\'Plugin wirklich dauerhaft entfernen?\')">'
            f'<button type="submit" class="danger" style="padding:6px 10px;font-size:12px">🗑</button></form>'
        )
        action = (
            f'<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">'
            f'<form method="post" action="{html.escape(prefix)}/admin/modules/toggle" style="margin:0">'
            f'<input type="hidden" name="module_id" value="{html.escape(pid)}">'
            f'<input type="hidden" name="enable" value="{"true" if is_dis else "false"}">'
            f'<button type="submit">{"▶️ Aktivieren" if is_dis else "⏸️ Deaktivieren"}</button></form>{p_dl}{p_del}</div>'
        )
        plugin_rows += (
            f"<tr><td><strong>🔌 {html.escape(pinfo['name'])}</strong> v{html.escape(pinfo['version'])}<br>"
            f"<small>{html.escape(pinfo.get('description') or '')}</small></td>"
            f"<td><code>{html.escape(pinfo['rel_path'])}</code></td><td>{status}</td><td>{action}</td></tr>"
        )

    return (
        "<h2>🧩 Module &amp; Plugins (SAL Videos)</h2>"
        f'<a class="button" data-no-spa href="{html.escape(prefix)}/karaoke/admin">Karaoke verwalten</a>'
        "<p>Einzelne Funktionsbereiche lassen sich hier aktivieren, deaktivieren, als <strong>ZIP herunterladen</strong> oder als <strong>ZIP-Plugin hochladen &amp; installieren</strong>.</p>"
        "<div class='admin-panel-box' style='margin:14px 0'>"
        "<h3 style='margin-top:0'>📦 Plugin / Modul als ZIP hochladen &amp; installieren</h3>"
        "<p style='margin:0 0 10px;font-size:13.5px;color:#475569'>Lade eine <code>.zip</code>-Datei mit <code>plugin.py</code> (oder <code>&lt;name&gt;.py</code>) und optionaler <code>plugin.json</code> hoch (max. 20 MB). Das Plugin wird sicher geprüft, entpackt und sofort geladen.</p>"
        f"<form method='post' action='{html.escape(prefix)}/admin/plugins/upload-zip' enctype='multipart/form-data' style='display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0'>"
        "<input type='file' name='archive' accept='.zip,application/zip' required style='width:auto;max-width:340px'>"
        "<button type='submit'>📤 ZIP hochladen &amp; installieren</button></form>"
        "</div>"
        f'<form method="post" action="{html.escape(prefix)}/admin/modules/scan" style="margin:12px 0">'
        "<button type='submit'>🔄 plugins/-Ordner neu scannen</button></form>"
        "<div class='table-scroll'><table><thead><tr><th>Modul</th><th>Kategorie</th><th>Dateien</th><th>Status</th><th>Aktion</th></tr></thead>"
        f"<tbody>{mod_rows}</tbody></table></div>"
        "<h3>🔌 Dynamische Plugins (<code>SAL Video/plugins/</code>)</h3>"
        "<div class='table-scroll'><table><thead><tr><th>Plugin</th><th>Datei</th><th>Status</th><th>Aktion</th></tr></thead>"
        f"<tbody>{plugin_rows or '<tr><td colspan=4>Noch keine Zusatz-Plugins im Ordner <code>plugins/</code> vorhanden.</td></tr>'}</tbody></table></div>"
    )


def install_video_module_routes(app, database, require_admin, current, page, prefix: str = "/SALVideos"):
    @app.post("/admin/modules/toggle")
    def admin_toggle_video_module(
        request: Request,
        module_id: str = Form(...),
        enable: str = Form("true"),
    ):
        require_admin(request)
        wanted = enable.lower() in ("true", "1", "yes", "on")
        with database() as db:
            changed = set_module_enabled(db, module_id, wanted)
        if not changed:
            raise HTTPException(400, "Kernmodule können nicht deaktiviert werden.")
        return RedirectResponse(prefix + "/admin?" + urlencode({"section": "modules"}), status_code=303)

    @app.post("/admin/modules/scan")
    def admin_scan_video_plugins(request: Request):
        require_admin(request)
        scan_and_load_video_plugins(app, database, current, page, prefix)
        return RedirectResponse(prefix + "/admin?" + urlencode({"section": "modules"}), status_code=303)

    @app.get("/admin/modules/{module_id}/download-zip")
    def admin_download_module_zip(module_id: str, request: Request):
        require_admin(request)
        filename, data = build_module_zip_bytes(module_id)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/admin/plugins/{plugin_id}/download-zip")
    def admin_download_plugin_zip(plugin_id: str, request: Request):
        require_admin(request)
        filename, data = build_plugin_zip_bytes(plugin_id)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/admin/plugins/upload-zip")
    async def admin_upload_plugin_zip(request: Request, archive: UploadFile = File(...)):
        require_admin(request)
        raw = await archive.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024:
            raise HTTPException(422, "ZIP-Datei darf maximal 20 MB groß sein.")
        install_plugin_from_zip_bytes(raw, fallback_name=archive.filename or "plugin.zip")
        scan_and_load_video_plugins(app, database, current, page, prefix)
        return RedirectResponse(prefix + "/admin?" + urlencode({"section": "modules"}), status_code=303)

    @app.post("/admin/plugins/{plugin_id}/delete")
    def admin_delete_plugin(plugin_id: str, request: Request):
        require_admin(request)
        pinfo = VIDEO_PLUGINS.get(plugin_id)
        if not pinfo:
            raise HTTPException(404, "Plugin nicht gefunden.")
        pkg_dir = Path(pinfo["pkg_dir"]) if pinfo.get("pkg_dir") else None
        if pkg_dir and pkg_dir.is_dir() and PLUGINS_DIR.resolve() in pkg_dir.resolve().parents:
            shutil.rmtree(pkg_dir)
        else:
            fp = Path(pinfo["file_path"])
            if fp.is_file() and PLUGINS_DIR.resolve() in fp.resolve().parents:
                fp.unlink(missing_ok=True)
        scan_and_load_video_plugins(app, database, current, page, prefix)
        return RedirectResponse(prefix + "/admin?" + urlencode({"section": "modules"}), status_code=303)

    @app.get("/api/admin/modules")
    def api_video_modules(request: Request):
        require_admin(request)
        register_default_video_modules()
        with database() as db:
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
                for mid, m in VIDEO_MODULES.items()
            ],
            "plugins": [
                {
                    "id": pid,
                    "name": p["name"],
                    "version": p["version"],
                    "enabled": (pid not in disabled) and not p.get("error"),
                    "error": p.get("error"),
                }
                for pid, p in sorted(VIDEO_PLUGINS.items())
            ],
        })

    @app.post("/api/admin/modules/toggle")
    def api_toggle_video_module(
        request: Request,
        module_id: str = Form(...),
        enable: str = Form("true"),
    ):
        require_admin(request)
        wanted = enable.lower() in ("true", "1", "yes", "on")
        with database() as db:
            changed = set_module_enabled(db, module_id, wanted)
        if not changed:
            raise HTTPException(400, "Kernmodule können nicht deaktiviert werden.")
        return JSONResponse({"ok": True, "module_id": module_id.strip(), "enabled": wanted})
