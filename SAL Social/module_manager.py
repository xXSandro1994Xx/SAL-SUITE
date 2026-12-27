"""Modul- und Plugin-Manager mit Flask-Routen-Guard für SAL Social."""
import html
import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from flask import jsonify, redirect, request, url_for
from sqlalchemy import text

BASE_DIR = Path(__file__).resolve().parent
PLUGINS_DIR = BASE_DIR / "plugins"

SOCIAL_MODULES: Dict[str, Dict[str, Any]] = {}
SOCIAL_PLUGINS: Dict[str, Dict[str, Any]] = {}
_TABLE_ENSURED = False

PROTECTED_PREFIXES = (
    "/login",
    "/logout",
    "/register",
    "/suite/",
    "/sso/",
    "/static/",
    "/impressum",
    "/kontakt",
    "/dokumente/",
    "/admin/modules",
    "/api/admin/modules",
    "/api/mediamtx/auth",
    "/manifest.json",
    "/sw.js",
)


def register_social_module(
    module_id: str,
    name: str,
    description: str,
    category: str,
    source: str,
    *,
    route_prefixes: Iterable[str] = (),
    admin_cats: Iterable[str] = (),
    core: bool = False,
) -> Dict[str, Any]:
    entry = {
        "id": module_id.strip(),
        "name": name,
        "description": description,
        "category": category,
        "source": source,
        "route_prefixes": tuple(route_prefixes),
        "admin_cats": tuple(admin_cats),
        "core": bool(core),
    }
    SOCIAL_MODULES[entry["id"]] = entry
    return entry


def register_default_social_modules() -> Dict[str, Dict[str, Any]]:
    if SOCIAL_MODULES:
        return SOCIAL_MODULES

    register_social_module(
        "core_social",
        "Community-Kern, Profile & Authentifizierung",
        "Anmeldung, Suite-SSO, Benutzerprofile, Einstellungen und Admin-Basis.",
        "Systemkern",
        "app.py",
        core=True,
    )
    register_social_module(
        "entdecken",
        "Entdecken & Kennenlernen",
        "Suche nach Mitgliedern, Ort, Alter und gemeinsamen Interessen.",
        "Community",
        "app.py",
        route_prefixes=("/entdecken",),
    )
    register_social_module(
        "feed",
        "Community-Ticker & Beiträge",
        "Feed, Beiträge erstellen/bearbeiten/melden, Reaktionen und Kommentare.",
        "Community",
        "app.py",
        route_prefixes=("/feed", "/post/", "/api/post/"),
    )
    register_social_module(
        "chat",
        "Direkt-, Gruppen- & Mobil-Chat",
        "1:1-Chat, Gruppenchat, Nachrichten-Postfach und mobile Chat-Ansicht.",
        "Kommunikation",
        "app.py · v5_features.py",
        route_prefixes=("/api/chat/", "/api/group-chat/", "/chat-group/", "/m/chat", "/inbox"),
    )
    register_social_module(
        "albums",
        "Foto- & Videoalben",
        "Persönliche Medienalben und Multi-Uploads.",
        "Medien",
        "app.py",
        route_prefixes=("/album/", "/media/upload-multi"),
    )
    register_social_module(
        "pages",
        "Fanpages, Seiten & SAL-Music-Links",
        "Erstellen und Verwalten von Fanpages, Identitätswechsel und Verknüpfung mit SAL Music/Videos.",
        "Creator & Musik",
        "v5_features.py · app.py",
        route_prefixes=("/seiten", "/page/", "/switch-identity/", "/admin/page-music"),
        admin_cats=("pages",),
    )
    register_social_module(
        "artist_music",
        "Künstler-Links & Musik-Uploads",
        "Eigene Künstler-Links und direkte Musik-Uploads auf Profilen/Seiten.",
        "Creator & Musik",
        "v5_features.py",
        route_prefixes=("/artist/",),
    )
    register_social_module(
        "forum",
        "Community-Forum",
        "Diskussionsthemen und Antworten im integrierten Forum.",
        "Community",
        "v5_features.py",
        route_prefixes=("/forum",),
    )
    register_social_module(
        "groups",
        "Community-Gruppen",
        "Themengruppen mit Beiträgen und Mitgliederverwaltung.",
        "Community",
        "v5_features.py",
        route_prefixes=("/gruppen", "/gruppe/"),
    )
    register_social_module(
        "live",
        "Live-Studio, Cockpit & Live-Chat",
        "Browser- und OBS-Livestreams über MediaMTX, Studio-Vorschau und Live-Chat.",
        "Streaming",
        "v5_features.py · v5_1_mobile_live.py",
        route_prefixes=("/live", "/api/live-chat/"),
    )
    register_social_module(
        "moderation",
        "Moderation & Meldungen",
        "Moderations-Warteschlange für gemeldete Inhalte.",
        "Verwaltung",
        "app.py",
        route_prefixes=("/moderation",),
    )
    return SOCIAL_MODULES


def ensure_social_module_table(db) -> None:
    global _TABLE_ENSURED
    if _TABLE_ENSURED:
        return
    try:
        db.session.execute(
            text(
                "CREATE TABLE IF NOT EXISTS social_module_settings ("
                "key VARCHAR(64) PRIMARY KEY, "
                "value TEXT NOT NULL DEFAULT ''"
                ")"
            )
        )
        db.session.commit()
        _TABLE_ENSURED = True
    except Exception:
        db.session.rollback()
        raise


def get_disabled_modules(db) -> set:
    global _TABLE_ENSURED
    try:
        ensure_social_module_table(db)
        row = db.session.execute(
            text("SELECT value FROM social_module_settings WHERE key = 'disabled_modules'")
        ).fetchone()
    except Exception:
        _TABLE_ENSURED = False
        try:
            db.session.rollback()
        except Exception:
            pass
        return set()
    if not row or not row[0]:
        return set()
    return {item.strip() for item in str(row[0]).split(",") if item.strip()}


def set_module_enabled(db, module_id: str, enabled: bool) -> bool:
    global _TABLE_ENSURED
    register_default_social_modules()
    mid = module_id.strip()
    mod = SOCIAL_MODULES.get(mid)
    if mod and mod.get("core") and not enabled:
        return False
    _TABLE_ENSURED = False
    ensure_social_module_table(db)
    disabled = get_disabled_modules(db)
    if enabled:
        disabled.discard(mid)
    else:
        disabled.add(mid)
    val = ",".join(sorted(disabled))
    existing = db.session.execute(
        text("SELECT 1 FROM social_module_settings WHERE key = 'disabled_modules'")
    ).fetchone()
    if existing:
        db.session.execute(
            text("UPDATE social_module_settings SET value = :v WHERE key = 'disabled_modules'"),
            {"v": val},
        )
    else:
        db.session.execute(
            text("INSERT INTO social_module_settings (key, value) VALUES ('disabled_modules', :v)"),
            {"v": val},
        )
    db.session.commit()
    return True


def is_module_enabled(db, module_id: str) -> bool:
    register_default_social_modules()
    mod = SOCIAL_MODULES.get(module_id)
    if mod and mod.get("core"):
        return True
    return module_id not in get_disabled_modules(db)


def scan_and_load_social_plugins(app=None, db=None, current_user=None, render_page=None) -> Dict[str, Dict[str, Any]]:
    global SOCIAL_PLUGINS
    register_default_social_modules()
    try:
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    registry: Dict[str, Dict[str, Any]] = {}
    if not PLUGINS_DIR.is_dir():
        SOCIAL_PLUGINS = registry
        return SOCIAL_PLUGINS
    for file_path in sorted(PLUGINS_DIR.glob("*.py")):
        if file_path.name == "__init__.py":
            continue
        stem = file_path.stem
        mod_name = f"sal_social_plugin_{stem}"
        info = {
            "id": stem,
            "name": stem,
            "version": "1.0",
            "description": "SAL Social Plugin",
            "file_path": str(file_path),
            "rel_path": f"plugins/{file_path.name}",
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
                    tag = f"_social_plugin_registered_{info['id']}"
                    if not getattr(app, tag, False):
                        if hasattr(mod, "register_plugin"):
                            mod.register_plugin(app, db, current_user, render_page)
                        elif hasattr(mod, "blueprint"):
                            app.register_blueprint(getattr(mod, "blueprint"))
                        setattr(app, tag, True)
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        registry[info["id"]] = info
    SOCIAL_PLUGINS = registry
    return SOCIAL_PLUGINS


def _matches_prefix(path: str, prefix: str) -> bool:
    if not prefix:
        return False
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


def find_blocked_social_module(path: str, args: Any, disabled_ids: set) -> Optional[Dict[str, Any]]:
    if not disabled_ids:
        return None
    for protected in PROTECTED_PREFIXES:
        if _matches_prefix(path, protected):
            return None
    register_default_social_modules()
    cat = str(args.get("cat") or "").strip() if args else ""

    for mid, mod in SOCIAL_MODULES.items():
        if mod.get("core") or mid not in disabled_ids:
            continue
        for rp in mod.get("route_prefixes", ()):
            if _matches_prefix(path, rp):
                return mod
        if path == "/admin" and cat and cat in mod.get("admin_cats", ()):
            return mod

    for pid, pinfo in SOCIAL_PLUGINS.items():
        if pid not in disabled_ids:
            continue
        for rp in pinfo.get("route_prefixes", ()):
            if _matches_prefix(path, rp):
                return pinfo

    return None


def install_social_module_system(app, db, current_user, render_page):
    if getattr(app, "_sal_social_modules_installed", False):
        return
    register_default_social_modules()

    app.jinja_env.globals["module_enabled"] = lambda module_id: is_module_enabled(db, module_id)

    @app.before_request
    def social_module_guard():
        path = request.path or "/"
        for protected in PROTECTED_PREFIXES:
            if _matches_prefix(path, protected):
                return None
        disabled_ids = get_disabled_modules(db)
        blocked = find_blocked_social_module(path, request.args, disabled_ids)
        if blocked is not None:
            name = str(blocked.get("name") or blocked.get("id") or "Modul")
            mid = str(blocked.get("id") or "")
            accept = (request.headers.get("Accept") or "").lower()
            if path.startswith("/api/") or "application/json" in accept:
                return (
                    jsonify({"ok": False, "detail": f"Modul '{name}' ist deaktiviert.", "module_id": mid}),
                    503,
                )
            return (
                f"<!doctype html><html lang='de'><head><meta charset='utf-8'><title>Modul deaktiviert</title></head>"
                f"<body style='font-family:system-ui;background:#0f172a;color:#e2e8f0;padding:40px'>"
                f"<h1>⏸️ Modul deaktiviert</h1>"
                f"<p>Das SAL-Social-Modul <strong>{html.escape(name)}</strong> (<code>{html.escape(mid)}</code>) ist derzeit deaktiviert.</p>"
                f"<p><a style='color:#38bdf8' href='/'>← Zur Startseite</a> · "
                f"<a style='color:#38bdf8' href='/admin/modules'>🧩 Module &amp; Plugins verwalten</a></p></body></html>",
                503,
            )
        return None

    def _require_admin():
        u = current_user()
        if not u or not getattr(u, "is_admin", False):
            return None
        return u

    @app.route("/admin/modules", methods=["GET"])
    def admin_modules_page():
        if not _require_admin():
            return redirect(url_for("login"))
        register_default_social_modules()
        disabled = get_disabled_modules(db)
        mod_rows = ""
        for mid, mod in SOCIAL_MODULES.items():
            is_core = mod["core"]
            is_dis = (not is_core) and (mid in disabled)
            status = "🟢 Immer aktiv (Kern)" if is_core else ("⏸️ Deaktiviert" if is_dis else "🟢 Aktiv")
            if is_core:
                action = "<span>Geschützt</span>"
            else:
                action = (
                    '<form method="post" action="/admin/modules/toggle" style="margin:0">'
                    f'<input type="hidden" name="module_id" value="{html.escape(mid)}">'
                    f'<input type="hidden" name="enable" value="{"true" if is_dis else "false"}">'
                    f'<button type="submit" class="btn btn-sm">{"▶️ Aktivieren" if is_dis else "⏸️ Deaktivieren"}</button></form>'
                )
            mod_rows += (
                f"<tr><td><strong>{html.escape(mod['name'])}</strong><br><small>{html.escape(mod['description'])}</small></td>"
                f"<td>{html.escape(mod['category'])}</td>"
                f"<td><code>{html.escape(mod['source'])}</code></td>"
                f"<td>{status}</td><td>{action}</td></tr>"
            )

        plugin_rows = ""
        for pid, pinfo in sorted(SOCIAL_PLUGINS.items()):
            is_dis = pid in disabled
            status = f"⚠️ {html.escape(pinfo['error'])}" if pinfo.get("error") else ("⏸️ Deaktiviert" if is_dis else "🟢 Aktiv")
            action = (
                '<form method="post" action="/admin/modules/toggle" style="margin:0">'
                f'<input type="hidden" name="module_id" value="{html.escape(pid)}">'
                f'<input type="hidden" name="enable" value="{"true" if is_dis else "false"}">'
                f'<button type="submit" class="btn btn-sm">{"▶️ Aktivieren" if is_dis else "⏸️ Deaktivieren"}</button></form>'
            )
            plugin_rows += (
                f"<tr><td><strong>🔌 {html.escape(pinfo['name'])}</strong> v{html.escape(pinfo['version'])}<br>"
                f"<small>{html.escape(pinfo.get('description') or '')}</small></td>"
                f"<td><code>{html.escape(pinfo['rel_path'])}</code></td><td>{status}</td><td>{action}</td></tr>"
            )

        return render_page(
            f"""
            <div class="card">
                <p><a href="{{{{ url_for('admin_panel') }}}}">← Zurück zur Admin-Verwaltung</a></p>
                <h2>🧩 Module &amp; Plugins (SAL Social)</h2>
                <p style="color:var(--muted);">Aktiviere oder deaktiviere einzelne Funktionsbereiche. Deaktivierte Module sperren ihre Routen (HTTP 503), gespeicherte Daten bleiben erhalten.</p>
                <form method="post" action="/admin/modules/scan" style="margin:10px 0;">
                    <button type="submit" class="btn btn-sm">🔄 plugins/-Ordner neu scannen</button>
                </form>
                <div style="overflow:auto;">
                    <table style="width:100%;border-collapse:collapse;">
                        <thead><tr><th style="text-align:left;padding:8px;">Modul</th><th style="text-align:left;padding:8px;">Kategorie</th><th style="text-align:left;padding:8px;">Dateien</th><th style="text-align:left;padding:8px;">Status</th><th style="text-align:left;padding:8px;">Aktion</th></tr></thead>
                        <tbody>{mod_rows}</tbody>
                    </table>
                </div>
                <h3 style="margin-top:1.5rem;">🔌 Dynamische Plugins (<code>SAL Social/plugins/</code>)</h3>
                <div style="overflow:auto;">
                    <table style="width:100%;border-collapse:collapse;">
                        <thead><tr><th style="text-align:left;padding:8px;">Plugin</th><th style="text-align:left;padding:8px;">Datei</th><th style="text-align:left;padding:8px;">Status</th><th style="text-align:left;padding:8px;">Aktion</th></tr></thead>
                        <tbody>{plugin_rows or '<tr><td colspan="4" style="padding:10px;">Noch keine Zusatz-Plugins vorhanden.</td></tr>'}</tbody>
                    </table>
                </div>
            </div>
            """
        )

    @app.route("/admin/modules/toggle", methods=["POST"])
    def admin_toggle_social_module():
        if not _require_admin():
            return jsonify({"ok": False, "detail": "Admin erforderlich"}), 403
        module_id = (request.form.get("module_id") or "").strip()
        wanted = (request.form.get("enable") or "true").lower() in ("true", "1", "yes", "on")
        if not set_module_enabled(db, module_id, wanted):
            return jsonify({"ok": False, "detail": "Kernmodule können nicht deaktiviert werden."}), 400
        return redirect(url_for("admin_modules_page"))

    @app.route("/admin/modules/scan", methods=["POST"])
    def admin_scan_social_plugins():
        if not _require_admin():
            return jsonify({"ok": False, "detail": "Admin erforderlich"}), 403
        scan_and_load_social_plugins(app, db, current_user, render_page)
        return redirect(url_for("admin_modules_page"))

    @app.route("/api/admin/modules", methods=["GET"])
    def api_social_modules():
        if not _require_admin():
            return jsonify({"ok": False, "detail": "Admin erforderlich"}), 403
        register_default_social_modules()
        disabled = get_disabled_modules(db)
        return jsonify({
            "ok": True,
            "modules": [
                {
                    "id": mid,
                    "name": m["name"],
                    "category": m["category"],
                    "core": m["core"],
                    "enabled": True if m["core"] else (mid not in disabled),
                }
                for mid, m in SOCIAL_MODULES.items()
            ],
            "plugins": [
                {
                    "id": pid,
                    "name": p["name"],
                    "version": p["version"],
                    "enabled": (pid not in disabled) and not p.get("error"),
                    "error": p.get("error"),
                }
                for pid, p in sorted(SOCIAL_PLUGINS.items())
            ],
        })

    @app.route("/api/admin/modules/toggle", methods=["POST"])
    def api_toggle_social_module():
        if not _require_admin():
            return jsonify({"ok": False, "detail": "Admin erforderlich"}), 403
        module_id = (request.form.get("module_id") or "").strip()
        wanted = (request.form.get("enable") or "true").lower() in ("true", "1", "yes", "on")
        if not set_module_enabled(db, module_id, wanted):
            return jsonify({"ok": False, "detail": "Kernmodule können nicht deaktiviert werden."}), 400
        return jsonify({"ok": True, "module_id": module_id, "enabled": wanted})

    scan_and_load_social_plugins(app, db, current_user, render_page)
    app._sal_social_modules_installed = True
