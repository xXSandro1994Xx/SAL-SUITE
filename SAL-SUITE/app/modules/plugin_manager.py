import os
import sys
import html
import zipfile
import shutil
import tempfile
import importlib.util
import traceback
from typing import Dict, Any, List, Tuple, Optional, Iterable
from sqlalchemy.orm import Session
from fastapi.responses import HTMLResponse, JSONResponse

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS_DIR = os.path.join(APP_DIR, "plugins")
MODULES_DIR = os.path.join(APP_DIR, "modules")

CORE_SYSTEM_FILES = {
    "main.py", "__init__.py", "database.py", "models.py",
    "cloud.py", "cams.py", "plugin_manager.py", "branding.py",
}

LOADED_PLUGINS: Dict[str, Dict[str, Any]] = {}
SYSTEM_MODULES: Dict[str, Dict[str, Any]] = {}

# Pfade, die niemals durch den Modul-Guard blockiert werden dürfen
PROTECTED_CORE_PREFIXES = (
    "/login",
    "/logout",
    "/sso",
    "/profile-images/",
    "/http-setup",
    "/download_cert",
    "/admin/plugins",
    "/admin/admin-ajax.js",
    "/api/admin/modules",
    "/agency/login",
    "/agency/media-auth/",
    "/internal/platform-domain-route",
    "/api/platform-domains",
    "/api/desktop/session",
    "/api/changelog",
    "/admin/save_branding",
    "/static/",
    "/app-downloads/",
)


def register_system_module(
    module_id: str,
    name: str,
    description: str,
    category: str,
    source: str,
    *,
    nav_tabs: Iterable[str] = (),
    admin_secs: Iterable[str] = (),
    route_prefixes: Iterable[str] = (),
    exact_paths: Iterable[str] = (),
    service_keys: Iterable[str] = (),
    core: bool = False,
) -> Dict[str, Any]:
    """Registriert ein eingebautes System- oder Fachmodul im Plugin-Manager."""
    entry = {
        "id": module_id.strip(),
        "name": name,
        "description": description,
        "category": category,
        "source": source,
        "nav_tabs": tuple(nav_tabs),
        "admin_secs": tuple(admin_secs),
        "route_prefixes": tuple(route_prefixes),
        "exact_paths": tuple(exact_paths),
        "service_keys": tuple(service_keys),
        "core": bool(core),
    }
    SYSTEM_MODULES[entry["id"]] = entry
    return entry


def register_default_suite_modules() -> Dict[str, Dict[str, Any]]:
    """Registriert den Systemkern und alle schaltbaren Fachmodule der SAL Suite."""
    if SYSTEM_MODULES:
        return SYSTEM_MODULES

    # --- Fester Systemkern (nicht deaktivierbar) ---
    register_system_module(
        "core_auth",
        "Authentifizierung, Benutzer & Gruppen",
        "Anmeldung, Sitzungen, Rollen, Berechtigungsgruppen und Profil-Basisfunktionen.",
        "Systemkern",
        "main.py · modules/roles.py",
        core=True,
    )
    register_system_module(
        "core_admin",
        "Plugin-Manager, Branding & Proxy-Routing",
        "Zentrale Modul- und Plugin-Verwaltung, Domain-Aliase, Serverzeit und Branding.",
        "Systemkern",
        "modules/plugin_manager.py · modules/branding.py · modules/suite_plugin_routes.py",
        core=True,
    )

    # --- Agentur & Medien ---
    register_system_module(
        "agency_artists",
        "Künstler, Websites & Releases",
        "Künstlerprofile, öffentliche Künstlerwebsites (/@name), Linklisten, Releases und Website-News.",
        "Agentur & Medien",
        "modules/agency.py · modules/agency_artist_website.py · modules/agency_artist_releases.py · modules/agency_artist_links.py",
        nav_tabs=("artists",),
        route_prefixes=("/agency/artists", "/artist-links/", "/@"),
    )
    register_system_module(
        "agency_posts",
        "News, Beiträge & Social-Media-Versand",
        "Beitragseditor mit SEO/Social-Metadaten, News-Übersicht, Webhooks und Ayrshare-Distribution.",
        "Agentur & Medien",
        "modules/agency_posts.py · modules/agency_social.py · modules/agency_website_news.py",
        nav_tabs=("news", "internal-news"),
        route_prefixes=(
            "/agency/news",
            "/agency/internal-news",
            "/agency/posts",
            "/agency/admin/channels",
            "/agency/admin/social",
            "/agency/admin/website",
        ),
        exact_paths=("/agency/admin",),
    )
    register_system_module(
        "agency_cameras",
        "Agency Kamera-System",
        "RTSP-Kameraverwaltung, Livebild, Audioplayer und manuelle Aufnahmen im Agenturportal.",
        "Agentur & Medien",
        "modules/agency_cameras.py · modules/camera_streams.py",
        nav_tabs=("cameras",),
        route_prefixes=("/agency/cameras",),
    )
    register_system_module(
        "agency_shirtee",
        "Shirtee.Cloud Anbindung",
        "Katalog-Verbindung und künstlerbezogene Merch-Zugänge über Shirtee.Cloud.",
        "Agentur & Medien",
        "modules/agency.py",
        route_prefixes=("/agency/admin/shirtee", "/agency/shirtee"),
    )
    register_system_module(
        "agency_front_pages",
        "Front Pages",
        "Verwaltung öffentlicher Start- und Landingpages der Agentur.",
        "Agentur & Medien",
        "modules/agency.py",
        nav_tabs=("front-pages",),
        route_prefixes=("/agency/front-pages",),
    )

    # --- Plattform-Anbindungen ---
    register_system_module(
        "portal_videos",
        "SAL Videos Anbindung",
        "Verwaltungsansicht, Kanallinks und Suite-SSO für SAL Videos.",
        "Plattform-Anbindungen",
        "modules/agency.py · modules/agency_platform_content.py",
        nav_tabs=("sal-videos",),
        route_prefixes=("/agency/sal-videos", "/agency/video-login"),
    )
    register_system_module(
        "portal_music",
        "SAL Music Anbindung",
        "Verwaltungsansicht, Künstler-Sync und Suite-SSO für SAL Music.",
        "Plattform-Anbindungen",
        "modules/agency.py · modules/agency_platform_content.py",
        nav_tabs=("sal-music",),
        route_prefixes=("/agency/sal-music", "/agency/music-login"),
    )
    register_system_module(
        "portal_social",
        "SAL Social Anbindung",
        "Verwaltungsansicht, Fanpage-Verknüpfung und Suite-SSO für SAL Social.",
        "Plattform-Anbindungen",
        "modules/agency.py",
        nav_tabs=("sal-social",),
        route_prefixes=("/agency/sal-social", "/agency/social-login"),
    )
    register_system_module(
        "portal_mail",
        "SAL Mail Verwaltung",
        "Mailserver-Status, Webmail (IMAP/SMTP), Domains, Postfächer und DNS-Prüfung im Portal.",
        "Plattform-Anbindungen",
        "modules/agency_mail.py",
        nav_tabs=("sal-mail",),
        route_prefixes=("/agency/sal-mail",),
    )

    # --- Persönliche Dienste ---
    register_system_module(
        "service_private_cloud",
        "Meine Cloud (Privat)",
        "Persönlicher Cloud-Speicher mit Markdown-Editor, Ordnern und Euro-Office-Bearbeitung.",
        "Persönliche Dienste",
        "modules/agency_personal_services.py",
        service_keys=("cloud",),
        route_prefixes=("/agency/private-cloud", "/agency/private-office", "/agency/my-services/cloud", "/private-cloud/share/"),
    )
    register_system_module(
        "service_calendar",
        "Meine Kalender (CalDAV)",
        "Persönliche Kalenderverwaltung über Radicale CalDAV.",
        "Persönliche Dienste",
        "modules/agency_personal_services.py · modules/calendar_ui.js",
        service_keys=("calendar",),
        route_prefixes=("/agency/calendar", "/agency/my-services/calendar", "/agency/calendar-ui.js", "/calendar/public"),
    )
    register_system_module(
        "service_contacts",
        "Mein Adressbuch (CardDAV)",
        "Kontakte, Duplikatsprüfung und CardDAV-Synchronisation.",
        "Persönliche Dienste",
        "modules/agency_personal_services.py · modules/contacts_ui.js",
        service_keys=("contacts",),
        route_prefixes=("/agency/contacts", "/agency/my-services/contacts", "/agency/contacts-ui.js"),
    )
    register_system_module(
        "service_passwords",
        "Passwortmanager",
        "Verschlüsselter persönlicher Passwort-Tresor mit Ordnern, Live-TOTP, Bitwarden-Import und Firefox-Erweiterung.",
        "Persönliche Dienste",
        "modules/sal_passwords.py · firefox-extension/",
        service_keys=("passwords",),
        route_prefixes=("/agency/passwords", "/agency/my-services/passwords", "/agency/api/extension/passwords"),
    )
    register_system_module(
        "service_bookmarks",
        "Lesezeichen & Browser-Sync",
        "Persönliche Lesezeichen-Verwaltung inklusive Schnittstelle für die Firefox-Erweiterung.",
        "Persönliche Dienste",
        "modules/agency_personal_services.py",
        service_keys=("bookmarks",),
        route_prefixes=("/agency/bookmarks", "/agency/api/extension/bookmarks"),
    )
    register_system_module(
        "service_notes",
        "Meine Notizen",
        "Kategorisierte persönliche Notizen im Agenturportal.",
        "Persönliche Dienste",
        "modules/agency_personal_services.py",
        service_keys=("notes",),
        route_prefixes=("/agency/notes",),
    )
    register_system_module(
        "service_remote",
        "SAL Remote (Fernwartung)",
        "Integrierte Fernwartung wie Remotely mit Windows- und Linux-Clients sowie Live-Chat.",
        "Persönliche Dienste",
        "modules/sal_remote.py · modules/sal_remote_ui.js · remote-clients/",
        service_keys=("remote",),
        route_prefixes=("/agency/remote", "/agency/my-services/remote", "/RDP", "/rdp"),
    )

    # --- Operations, Produktivität & Infrastruktur ---
    register_system_module(
        "cloud",
        "SAL Cloud & Euro-Office",
        "Geteilte Dateiablage, Drag-and-drop-Uploads, Freigabelinks und Live-Dokumentenbearbeitung.",
        "Infrastruktur",
        "modules/cloud.py",
        nav_tabs=("cloud",),
        route_prefixes=("/cloud/", "/share/"),
        exact_paths=("/cloud",),
    )
    register_system_module(
        "cams",
        "Kamera-Überwachung (Classic RTSP)",
        "Abteilungs-Kamerakacheln, MJPEG/FFmpeg-Konverter und Einzelbild-Abruf.",
        "Infrastruktur",
        "modules/cams.py · modules/suite_cameras_rtsp.py",
        nav_tabs=("cams",),
        admin_secs=("cameras",),
        route_prefixes=("/cams/", "/admin/cams/"),
    )
    register_system_module(
        "store",
        "Shop-Verwaltung & Warenwirtschaft",
        "Artikel, Bestände, mehrere Storefronts, Kundenkonten, Warenkorb und Bestellanfragen.",
        "Operations & ERP",
        "modules/store.py",
        nav_tabs=("shop",),
        admin_secs=("shops", "company_data"),
        route_prefixes=("/store/", "/shop/", "/admin/store/"),
    )
    register_system_module(
        "tasks",
        "Aufgaben & persönliche Listen",
        "Aufgabenverwaltung mit Unteraufgaben, Zieldatum, eigenen Listen und Aufgaben-Drawer.",
        "Operations & ERP",
        "modules/suite_tasks.py",
        service_keys=("tasks",),
        admin_secs=("tasks",),
        route_prefixes=("/agency/tasks", "/tasks/", "/api/tasks", "/admin/tasks"),
    )
    register_system_module(
        "timetracking",
        "Stempeluhr & Arbeitszeiten",
        "Arbeitszeiterfassung mit Start/Pause/Stopp und Admin-Auswertung.",
        "Operations & ERP",
        "modules/suite_timetracking.py",
        admin_secs=("worktime",),
        route_prefixes=("/time/",),
    )
    register_system_module(
        "hr",
        "Personal, Urlaub & Abrechnung",
        "Urlaubsanträge, Krankmeldungen, Mitarbeiteranfragen, Verträge und Verdienstbescheinigungen (PDF).",
        "Operations & ERP",
        "modules/suite_hr_payroll.py",
        admin_secs=("leave", "employee_requests", "payroll"),
        route_prefixes=(
            "/profile/leave",
            "/profile/sickness",
            "/profile/request",
            "/profile/payroll-data",
            "/admin/leave",
            "/admin/payroll",
            "/admin/contracts",
        ),
    )
    register_system_module(
        "chat",
        "Interner Chat",
        "Gruppen- und 1:1-Nachrichten mit Medien-Uploads und Lightbox-Metadaten.",
        "Operations & ERP",
        "modules/suite_chat.py",
        nav_tabs=("messages",),
        route_prefixes=("/chat/", "/api/chat", "/chat_media/"),
    )
    register_system_module(
        "help",
        "Hilfe & FAQ",
        "Prüfliste und pflegbare Fehler-/Lösungs-Datenbank.",
        "Operations & ERP",
        "main.py",
        nav_tabs=("help",),
        admin_secs=("help",),
    )

    return SYSTEM_MODULES


def ensure_plugin_settings(db: Session, Setting):
    try:
        s = db.query(Setting).filter_by(key="disabled_plugins").first()
        if not s:
            db.add(Setting(key="disabled_plugins", value=""))
            db.commit()
    except Exception:
        db.rollback()


def get_disabled_plugins(db: Session, Setting) -> set:
    ensure_plugin_settings(db, Setting)
    s = db.query(Setting).filter_by(key="disabled_plugins").first()
    if not s or not s.value:
        return set()
    return {p.strip() for p in s.value.split(",") if p.strip()}


def set_plugin_enabled(db: Session, Setting, plugin_id: str, enabled: bool) -> bool:
    register_default_suite_modules()
    pid = plugin_id.strip()
    mod = SYSTEM_MODULES.get(pid)
    if mod and mod.get("core") and not enabled:
        return False
    disabled = get_disabled_plugins(db, Setting)
    if enabled:
        disabled.discard(pid)
    else:
        disabled.add(pid)
    s = db.query(Setting).filter_by(key="disabled_plugins").first()
    if s:
        s.value = ",".join(sorted(disabled))
        db.commit()
    return True


def is_module_enabled(db: Session, Setting, module_id: str) -> bool:
    register_default_suite_modules()
    mod = SYSTEM_MODULES.get(module_id)
    if mod and mod.get("core"):
        return True
    return module_id not in get_disabled_plugins(db, Setting)


def is_service_enabled(db: Session, Setting, service_key: str) -> bool:
    register_default_suite_modules()
    disabled = get_disabled_plugins(db, Setting)
    for mid, mod in SYSTEM_MODULES.items():
        if service_key in mod.get("service_keys", ()):
            if not mod.get("core") and mid in disabled:
                return False
    return True


def get_disabled_nav_tabs(db: Session, Setting) -> set:
    register_default_suite_modules()
    disabled = get_disabled_plugins(db, Setting)
    tabs = set()
    for mid, mod in SYSTEM_MODULES.items():
        if mid in disabled and not mod.get("core"):
            tabs.update(mod.get("nav_tabs", ()))
    return tabs


def get_disabled_admin_secs(db: Session, Setting) -> set:
    register_default_suite_modules()
    disabled = get_disabled_plugins(db, Setting)
    secs = set()
    for mid, mod in SYSTEM_MODULES.items():
        if mid in disabled and not mod.get("core"):
            secs.update(mod.get("admin_secs", ()))
    return secs


def _matches_prefix(path: str, prefix: str) -> bool:
    if not prefix:
        return False
    if prefix.endswith("/") or prefix == "/@":
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


def find_blocked_module_for_request(
    path: str,
    query_params: Any,
    disabled_ids: set,
) -> Optional[Dict[str, Any]]:
    """Prüft, ob der aktuelle Request zu einem deaktivierten Modul oder Plugin gehört."""
    if not disabled_ids:
        return None
    for protected in PROTECTED_CORE_PREFIXES:
        if _matches_prefix(path, protected):
            return None

    register_default_suite_modules()

    tab = str(query_params.get("tab") or "").strip() if query_params else ""
    sec = str(query_params.get("sec") or "").strip() if query_params else ""

    # 1. Schaltbare System-Module prüfen
    for mid, mod in SYSTEM_MODULES.items():
        if mod.get("core") or mid not in disabled_ids:
            continue
        if path in mod.get("exact_paths", ()):
            return mod
        for prefix in mod.get("route_prefixes", ()):
            if _matches_prefix(path, prefix):
                return mod
        if path == "/" and tab and tab in mod.get("nav_tabs", ()):
            return mod
        if path == "/" and tab == "admin" and sec and sec in mod.get("admin_secs", ()):
            return mod

    # 2. Dynamische Plugins prüfen
    for pid, pinfo in LOADED_PLUGINS.items():
        if pid not in disabled_ids:
            continue
        if path == f"/plugin_action/{pid}":
            return pinfo
        for prefix in pinfo.get("route_prefixes", ()):
            if _matches_prefix(path, prefix):
                return pinfo
        nt = pinfo.get("nav_tab")
        if path == "/" and isinstance(nt, (tuple, list)) and len(nt) == 2 and tab == str(nt[0]):
            return pinfo
        adm = pinfo.get("admin_sec")
        if path == "/" and tab == "admin" and isinstance(adm, (tuple, list)) and len(adm) == 2 and sec == str(adm[0]):
            return pinfo

    return None


def install_module_guard(app, get_db_fn, Setting):
    """Registriert eine FastAPI-Middleware, die Routen deaktivierter Module und Plugins sperrt."""
    if getattr(app, "_sal_module_guard_installed", False):
        return

    register_default_suite_modules()

    @app.middleware("http")
    async def sal_module_guard_middleware(request, call_next):
        path = request.url.path or "/"
        for protected in PROTECTED_CORE_PREFIXES:
            if _matches_prefix(path, protected):
                return await call_next(request)

        disabled_ids = set()
        provider = app.dependency_overrides.get(get_db_fn, get_db_fn)
        gen = None
        try:
            gen = provider()
            db = next(gen)
            disabled_ids = get_disabled_plugins(db, Setting)
        except Exception:
            disabled_ids = set()
        finally:
            if gen is not None:
                try:
                    gen.close()
                except Exception:
                    pass

        blocked = find_blocked_module_for_request(path, request.query_params, disabled_ids)
        if blocked is not None:
            mod_name = str(blocked.get("name") or blocked.get("id") or "Modul")
            mod_id = str(blocked.get("id") or "")
            accept = (request.headers.get("accept") or "").lower()
            is_json = (
                path.startswith("/api/")
                or path.startswith("/agency/api/")
                or "application/json" in accept
            )
            if is_json:
                return JSONResponse(
                    {
                        "ok": False,
                        "detail": f"Modul '{mod_name}' ist derzeit deaktiviert.",
                        "module_id": mod_id,
                    },
                    status_code=503,
                )
            body = f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>Modul deaktiviert</title>
            <style>body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px}}
            .box{{max-width:540px;background:#1e293b;border:1px solid #334155;border-radius:14px;padding:28px;box-shadow:0 12px 32px rgba(0,0,0,.35)}}
            a{{color:#38bdf8;text-decoration:none;font-weight:600}}a:hover{{text-decoration:underline}}code{{background:#0f172a;padding:2px 6px;border-radius:6px}}</style></head>
            <body><div class="box"><h2>⏸️ Modul deaktiviert</h2>
            <p>Das Modul <b>{html.escape(mod_name)}</b> (<code>{html.escape(mod_id)}</code>) wurde im Admin-Bereich deaktiviert. Gespeicherte Daten bleiben erhalten.</p>
            <p><a href="/">← Zurück zur Startseite</a> · <a href="/?tab=admin&sec=plugins">🔌 Modul- &amp; Plugin-Verwaltung öffnen</a></p></div></body></html>"""
            return HTMLResponse(body, status_code=503)

        return await call_next(request)

    app._sal_module_guard_installed = True


def get_module_status_summary(db: Session, Setting) -> Dict[str, Any]:
    register_default_suite_modules()
    disabled = get_disabled_plugins(db, Setting)
    modules_list = []
    for mid, mod in SYSTEM_MODULES.items():
        modules_list.append({
            "id": mid,
            "name": mod["name"],
            "description": mod["description"],
            "category": mod["category"],
            "source": mod["source"],
            "core": mod["core"],
            "enabled": True if mod["core"] else (mid not in disabled),
        })
    plugins_list = []
    for pid, pinfo in sorted(LOADED_PLUGINS.items()):
        plugins_list.append({
            "id": pid,
            "name": pinfo["name"],
            "version": pinfo["version"],
            "description": pinfo.get("description") or "",
            "rel_path": pinfo["rel_path"],
            "enabled": pid not in disabled and not pinfo.get("error"),
            "error": pinfo.get("error"),
        })
    return {"modules": modules_list, "plugins": plugins_list}


def discover_plugin_files() -> List[Tuple[str, str]]:
    """Scannt plugins/, modules/ und das App-Verzeichnis nach Plugin-Dateien."""
    os.makedirs(PLUGINS_DIR, exist_ok=True)
    candidates = []

    for root, dirs, files in os.walk(PLUGINS_DIR):
        if "__pycache__" in root:
            continue
        for fn in sorted(files):
            if fn.endswith(".py") and fn != "__init__.py":
                full_p = os.path.join(root, fn)
                rel_loc = os.path.relpath(full_p, APP_DIR)
                candidates.append((full_p, rel_loc))

    for scan_dir in [MODULES_DIR, APP_DIR]:
        if not os.path.exists(scan_dir):
            continue
        for fn in sorted(os.listdir(scan_dir)):
            if not fn.endswith(".py") or fn in CORE_SYSTEM_FILES:
                continue
            full_p = os.path.join(scan_dir, fn)
            if os.path.isfile(full_p):
                try:
                    with open(full_p, "r", encoding="utf-8", errors="ignore") as f:
                        head = f.read(4096)
                    if any(k in head for k in ("PLUGIN_META", "PLUGIN_NAME", "PLUGIN_ADMIN", "PLUGIN_NAV")):
                        rel_loc = os.path.relpath(full_p, APP_DIR)
                        candidates.append((full_p, rel_loc))
                except Exception:
                    pass
    return candidates


def scan_and_load_plugins(app=None) -> Dict[str, Dict[str, Any]]:
    global LOADED_PLUGINS
    register_default_suite_modules()
    new_registry: Dict[str, Dict[str, Any]] = {}
    candidates = discover_plugin_files()

    for full_path, rel_loc in candidates:
        stem = os.path.splitext(os.path.basename(full_path))[0]
        mod_name = f"gpc_dyn_plugin_{stem}_{abs(hash(rel_loc)) % 100000}"
        info = {
            "id": stem,
            "name": stem,
            "version": "1.0",
            "author": "SAL",
            "description": "Erkanntes Zusatz-Plugin",
            "file_path": full_path,
            "rel_path": rel_loc,
            "nav_tab": None,
            "admin_sec": None,
            "route_prefixes": (),
            "module": None,
            "error": None,
        }
        try:
            spec = importlib.util.spec_from_file_location(mod_name, full_path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)

                meta = getattr(mod, "PLUGIN_META", None)
                if isinstance(meta, dict) and meta:
                    info["id"] = str(meta.get("id") or stem).strip()
                    info["name"] = str(meta.get("name") or getattr(mod, "PLUGIN_NAME", stem))
                    info["version"] = str(meta.get("version") or getattr(mod, "PLUGIN_VERSION", "1.0"))
                    info["author"] = str(meta.get("author") or "SAL")
                    info["description"] = str(meta.get("description") or getattr(mod, "PLUGIN_DESCRIPTION", ""))
                    info["nav_tab"] = meta.get("nav_tab") or getattr(mod, "PLUGIN_NAV", None)
                    info["admin_sec"] = meta.get("admin_sec") or getattr(mod, "PLUGIN_ADMIN", None)
                    raw_prefixes = meta.get("route_prefixes") or getattr(mod, "PLUGIN_ROUTE_PREFIXES", ())
                    info["route_prefixes"] = tuple(raw_prefixes) if isinstance(raw_prefixes, (list, tuple, set)) else ()
                else:
                    info["name"] = str(getattr(mod, "PLUGIN_NAME", stem))
                    info["version"] = str(getattr(mod, "PLUGIN_VERSION", "1.0"))
                    info["description"] = str(getattr(mod, "PLUGIN_DESCRIPTION", ""))
                    info["nav_tab"] = getattr(mod, "PLUGIN_NAV", None)
                    info["admin_sec"] = getattr(mod, "PLUGIN_ADMIN", None)
                    raw_prefixes = getattr(mod, "PLUGIN_ROUTE_PREFIXES", ())
                    info["route_prefixes"] = tuple(raw_prefixes) if isinstance(raw_prefixes, (list, tuple, set)) else ()

                info["module"] = mod

                if app is not None:
                    r_tag = f"_router_registered_{info['id']}"
                    if not getattr(app, r_tag, False):
                        if hasattr(mod, "register_plugin") and getattr(app, "_gpc_session_local", None):
                            mod.register_plugin(app, getattr(app, "_gpc_session_local"), getattr(app, "_gpc_get_current_user"))
                        elif hasattr(mod, "router"):
                            app.include_router(getattr(mod, "router"))
                        setattr(app, r_tag, True)
        except Exception as e:
            info["error"] = f"{type(e).__name__}: {str(e)}"

        new_registry[info["id"]] = info

    LOADED_PLUGINS = new_registry
    return LOADED_PLUGINS


def get_active_plugin_nav_tabs(db: Session, Setting) -> List[Tuple[str, str]]:
    if not LOADED_PLUGINS:
        scan_and_load_plugins()
    disabled = get_disabled_plugins(db, Setting)
    tabs = []
    for pid, pinfo in LOADED_PLUGINS.items():
        if pid in disabled or pinfo.get("error"):
            continue
        nt = pinfo.get("nav_tab")
        if isinstance(nt, (tuple, list)) and len(nt) == 2:
            tabs.append((str(nt[0]), str(nt[1])))
    return tabs


def get_active_plugin_admin_secs(db: Session, Setting) -> List[Tuple[str, str]]:
    if not LOADED_PLUGINS:
        scan_and_load_plugins()
    disabled = get_disabled_plugins(db, Setting)
    secs = []
    for pid, pinfo in LOADED_PLUGINS.items():
        if pid in disabled or pinfo.get("error"):
            continue
        adm = pinfo.get("admin_sec")
        if isinstance(adm, (tuple, list)) and len(adm) == 2:
            secs.append((str(adm[0]), str(adm[1])))
    return secs


def render_plugin_View(tab_or_sec: str, request, user, db: Session, Setting, is_admin: bool = False):
    if not LOADED_PLUGINS:
        scan_and_load_plugins()
    disabled = get_disabled_plugins(db, Setting)
    for pid, pinfo in LOADED_PLUGINS.items():
        if pid in disabled or pinfo.get("error") or not pinfo.get("module"):
            continue
        mod = pinfo["module"]
        if not is_admin:
            nt = pinfo.get("nav_tab")
            if isinstance(nt, (tuple, list)) and len(nt) == 2 and str(nt[0]) == tab_or_sec:
                if hasattr(mod, "render_page"):
                    try:
                        return mod.render_page(request=request, user=user, db=db)
                    except Exception:
                        return f'<div class="card" style="border-left:4px solid #dc2626;"><h3>⚠️ Fehler im Plugin {html.escape(pinfo["name"])}</h3><pre style="font-size:12px;color:#dc2626;">{html.escape(traceback.format_exc())}</pre></div>'
        else:
            adm = pinfo.get("admin_sec")
            if isinstance(adm, (tuple, list)) and len(adm) == 2 and str(adm[0]) == tab_or_sec:
                fn = getattr(mod, "render_admin", getattr(mod, "render_page", None))
                if fn:
                    try:
                        return fn(request=request, user=user, db=db)
                    except Exception:
                        return f'<div class="card" style="border-left:4px solid #dc2626;"><h3>⚠️ Fehler im Admin-Plugin {html.escape(pinfo["name"])}</h3><pre style="font-size:12px;color:#dc2626;">{html.escape(traceback.format_exc())}</pre></div>'
    return None


def install_plugin_upload(filename: str, file_bytes: bytes) -> Tuple[bool, str]:
    os.makedirs(PLUGINS_DIR, exist_ok=True)
    safe_fn = os.path.basename(filename)
    if safe_fn.lower().endswith(".py"):
        dest = os.path.join(PLUGINS_DIR, safe_fn)
        with open(dest, "wb") as f:
            f.write(file_bytes)
        scan_and_load_plugins()
        return True, f"Python-Plugin {safe_fn} installiert & geladen"

    if safe_fn.lower().endswith(".zip"):
        tmp_zip = os.path.join(tempfile.gettempdir(), f"upload_{safe_fn}")
        with open(tmp_zip, "wb") as f:
            f.write(file_bytes)
        extracted_count = 0
        try:
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                for member in zf.namelist():
                    if member.endswith("/") or "__MACOSX" in member or ".." in member:
                        continue
                    base_m = os.path.basename(member)
                    if not base_m:
                        continue
                    if base_m.endswith(".py") and base_m != "__init__.py":
                        target_p = os.path.join(PLUGINS_DIR, base_m)
                        with zf.open(member) as src, open(target_p, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        extracted_count += 1
                    else:
                        rel_clean = member.lstrip("/").replace("..", "")
                        target_p = os.path.join(PLUGINS_DIR, rel_clean)
                        os.makedirs(os.path.dirname(target_p), exist_ok=True)
                        with zf.open(member) as src, open(target_p, "wb") as dst:
                            shutil.copyfileobj(src, dst)
        except Exception as e:
            return False, f"Ungültiges ZIP-Archiv: {str(e)}"
        finally:
            if os.path.exists(tmp_zip):
                os.remove(tmp_zip)

        scan_and_load_plugins()
        return True, f"ZIP-Plugin entpackt ({extracted_count} Modul-Datei(en) geladen)"

    return False, "Nur .zip oder .py Dateien werden unterstützt"


def render_admin_plugins_sec(db: Session, Setting) -> str:
    scan_and_load_plugins()
    register_default_suite_modules()
    disabled = get_disabled_plugins(db, Setting)

    # 1. Dynamische Plugins
    plugin_rows = ""
    for pid, p in sorted(LOADED_PLUGINS.items()):
        is_dis = pid in disabled
        has_err = bool(p.get("error"))
        if has_err:
            status_badge = f'<span class="badge bg-prio">⚠️ Fehler: {html.escape(p["error"])}</span>'
        elif is_dis:
            status_badge = '<span class="badge bg-slate">⏸️ Deaktiviert</span>'
        else:
            status_badge = '<span class="badge bg-green">🟢 Aktiv & Geladen</span>'

        where_badges = []
        if p.get("nav_tab"):
            where_badges.append(f'<span class="badge bg-blue">Hauptmenü: {html.escape(str(p["nav_tab"][1]))}</span>')
        if p.get("admin_sec"):
            where_badges.append(f'<span class="badge bg-purple">Admin-Menü: {html.escape(str(p["admin_sec"][1]))}</span>')
        if p.get("route_prefixes"):
            where_badges.append(f'<span class="badge bg-slate">Routen-Guard aktiv</span>')
        where_html = " ".join(where_badges) if where_badges else '<span style="font-size:11px;color:#64748b;">Hintergrund / Aktion</span>'

        toggle_btn = f"""
        <form method="post" action="/admin/plugins/toggle" data-admin-ajax data-refresh-target="admin-plugins-panel" data-success-msg="Plugin-Status aktualisiert" style="margin:0;display:inline;">
            <input type="hidden" name="plugin_id" value="{html.escape(pid)}">
            <input type="hidden" name="enable" value="{'true' if is_dis else 'false'}">
            <button type="submit" class="{'btn-success' if is_dis else 'btn-secondary'}" style="padding:5px 10px;font-size:11.5px;">
                {'▶️ Aktivieren' if is_dis else '⏸️ Deaktivieren'}
            </button>
        </form>"""

        open_btn = ""
        if not is_dis and not has_err and p.get("nav_tab"):
            open_btn = f'<a href="/?tab={html.escape(str(p["nav_tab"][0]))}" class="btn btn-cyan" style="padding:5px 10px;font-size:11.5px;">↗ Öffnen</a>'
        elif not is_dis and not has_err and p.get("admin_sec"):
            open_btn = f'<a href="/?tab=admin&sec={html.escape(str(p["admin_sec"][0]))}" class="btn btn-cyan" style="padding:5px 10px;font-size:11.5px;">↗ Öffnen</a>'

        del_btn = f"""
        <form method="post" action="/admin/plugins/delete" data-admin-ajax data-refresh-target="admin-plugins-panel" data-confirm="Plugin {html.escape(p['name'], quote=True)} wirklich löschen?" data-success-msg="Plugin gelöscht" style="margin:0;display:inline;">
            <input type="hidden" name="plugin_id" value="{html.escape(pid)}">
            <button type="submit" class="btn-danger" style="padding:5px 9px;font-size:11.5px;" title="Plugin-Datei löschen">✖</button>
        </form>"""

        plugin_rows += f"""
        <tr data-filter-row>
            <td>
                <b style="font-size:13px;color:#0f172a;">🔌 {html.escape(p['name'])}</b>
                <span style="font-size:11px;color:#64748b;margin-left:4px;">v{html.escape(p['version'])} (<code>{html.escape(pid)}</code>)</span><br>
                <span style="font-size:12px;color:#475569;">{html.escape(p.get('description') or '')}</span>
            </td>
            <td><code style="font-size:11px;">{html.escape(p['rel_path'])}</code></td>
            <td>{where_html}</td>
            <td>{status_badge}</td>
            <td>
                <div class="admin-row-actions">
                    {open_btn}
                    {toggle_btn}
                    {del_btn}
                </div>
            </td>
        </tr>"""

    # 2. Schaltbare System- & Fachmodule nach Kategorie gruppieren
    categories_order = [
        "Agentur & Medien",
        "Persönliche Dienste",
        "Plattform-Anbindungen",
        "Operations & ERP",
        "Infrastruktur",
    ]
    grouped_modules: Dict[str, List[Dict[str, Any]]] = {c: [] for c in categories_order}
    core_modules: List[Dict[str, Any]] = []
    for mod in SYSTEM_MODULES.values():
        if mod["core"]:
            core_modules.append(mod)
        else:
            grouped_modules.setdefault(mod["category"], []).append(mod)

    toggleable_total = sum(len(v) for v in grouped_modules.values())
    toggleable_active = sum(1 for mods in grouped_modules.values() for m in mods if m["id"] not in disabled)

    all_module_rows = ""
    for cat, mods in grouped_modules.items():
        for m in mods:
            mid = m["id"]
            is_dis = mid in disabled
            status_badge = '<span class="badge bg-slate">⏸️ Deaktiviert</span>' if is_dis else '<span class="badge bg-green">🟢 Aktiv</span>'
            toggle_btn = f"""
            <form method="post" action="/admin/plugins/toggle" data-admin-ajax data-refresh-target="admin-plugins-panel" data-success-msg="Modul-Status aktualisiert" style="margin:0;display:inline;">
                <input type="hidden" name="plugin_id" value="{html.escape(mid)}">
                <input type="hidden" name="enable" value="{'true' if is_dis else 'false'}">
                <button type="submit" class="{'btn-success' if is_dis else 'btn-secondary'}" style="padding:5px 10px;font-size:11.5px;">
                    {'▶️ Aktivieren' if is_dis else '⏸️ Deaktivieren'}
                </button>
            </form>"""
            all_module_rows += f"""
            <tr data-filter-row data-role="{html.escape(cat)}">
                <td>
                    <b style="font-size:13px;color:#0f172a;">🧩 {html.escape(m['name'])}</b>
                    <span style="font-size:11px;color:#64748b;margin-left:4px;">(<code>{html.escape(mid)}</code>)</span><br>
                    <span style="font-size:12px;color:#475569;">{html.escape(m['description'])}</span>
                </td>
                <td style="white-space:nowrap;"><span class="badge bg-blue">{html.escape(cat)}</span></td>
                <td><code style="font-size:11px;">{html.escape(m['source'])}</code></td>
                <td style="white-space:nowrap;">{status_badge}</td>
                <td style="white-space:nowrap;">{toggle_btn}</td>
            </tr>"""

    cat_options = "".join(
        f'<option value="{html.escape(c)}">{html.escape(c)}</option>'
        for c in categories_order
        if grouped_modules.get(c)
    )

    core_rows = ""
    for m in core_modules:
        core_rows += f"""
        <tr>
            <td><b>🧱 {html.escape(m['name'])}</b> <span style="font-size:11px;color:#64748b;">(<code>{html.escape(m['id'])}</code>)</span><br>
            <span style="font-size:12px;color:#475569;">{html.escape(m['description'])}</span></td>
            <td><code style="font-size:11px;">{html.escape(m['source'])}</code></td>
            <td><span class="badge bg-blue">Geschützter Kern</span></td>
            <td><span class="badge bg-green">🟢 Immer aktiv</span></td>
        </tr>"""

    return f"""
    <div id="admin-plugins-panel" data-admin-refresh>
        <div class="card" style="background:linear-gradient(135deg,#0f172a,#1e3a8a);color:#fff;">
            <div class="admin-head-bar" style="margin-bottom:0;">
                <div>
                    <h2 style="color:#fff;margin:0 0 4px 0;">🔌 Modul- &amp; Plugin-Verwaltung</h2>
                    <div style="font-size:13px;color:#cbd5e1;">
                        <b>{toggleable_active}/{toggleable_total}</b> Fachmodule aktiv · <b>{len(LOADED_PLUGINS)}</b> dynamische Plugins erkannt.
                        Änderungen greifen sofort per AJAX ohne Seiten-Reload.
                    </div>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
                    <button type="button" class="btn-success" data-dialog-open="dlg-upload-plugin" style="padding:8px 14px;font-size:13px;">⬆️ Plugin hochladen</button>
                    <form method="post" action="/admin/plugins/scan" data-admin-ajax data-refresh-target="admin-plugins-panel" data-success-msg="Plugin-Ordner neu gescannt" style="margin:0;">
                        <button type="submit" class="btn-cyan" style="padding:8px 14px;font-size:13px;">🔄 Neu scannen</button>
                    </form>
                </div>
            </div>
        </div>

        <div class="card">
            <div class="admin-head-bar">
                <div>
                    <h3 style="margin:0;">🧩 Schaltbare System- &amp; Fachmodule (<span data-filter-count="modules-tbody">{toggleable_total}</span>/{toggleable_total})</h3>
                    <div class="admin-head-sub">Deaktivierte Module blenden Menüs aus und sperren ihre Routen (HTTP 503). Daten bleiben erhalten.</div>
                </div>
            </div>
            <div class="admin-toolbar">
                <input id="modules-search-inp" type="search" data-admin-search="modules-tbody" placeholder="🔍 Modul suchen (Name, ID, Datei) …" aria-label="Module suchen">
                <select id="modules-cat-sel" data-admin-role-filter="modules-tbody" aria-label="Kategorie filtern">
                    <option value="">Alle Kategorien</option>
                    {cat_options}
                </select>
            </div>
            <div class="admin-table-wrap">
                <table class="admin-table">
                    <thead><tr><th>Modul &amp; Funktion</th><th>Kategorie</th><th>Dateien</th><th>Status</th><th>Aktion</th></tr></thead>
                    <tbody id="modules-tbody">{all_module_rows}</tbody>
                </table>
            </div>
        </div>

        <div class="card">
            <div class="admin-head-bar">
                <h3 style="margin:0;">🔌 Dynamische Plugins ({len(LOADED_PLUGINS)})</h3>
                <button type="button" class="btn-secondary" data-dialog-open="dlg-upload-plugin" style="padding:6px 12px;font-size:12px;">＋ Plugin installieren</button>
            </div>
            <div class="admin-table-wrap">
                <table class="admin-table">
                    <thead><tr><th>Plugin &amp; Beschreibung</th><th>Datei</th><th>Einbindung</th><th>Status</th><th>Aktionen</th></tr></thead>
                    <tbody>{plugin_rows or '<tr><td colspan="5" style="text-align:center;color:#64748b;padding:20px;">Noch keine Plugins gefunden.</td></tr>'}</tbody>
                </table>
            </div>
        </div>

        <div class="card">
            <details>
                <summary style="cursor:pointer;font-weight:700;font-size:14px;">🧱 Fester Systemkern ({len(core_modules)} geschützte Module – immer aktiv)</summary>
                <div class="admin-table-wrap" style="margin-top:10px;">
                    <table class="admin-table">
                        <thead><tr><th>Kernmodul</th><th>Dateien</th><th>Typ</th><th>Status</th></tr></thead>
                        <tbody>{core_rows}</tbody>
                    </table>
                </div>
            </details>
        </div>

        <dialog id="dlg-upload-plugin" class="sal-modal" aria-labelledby="dlg-upload-plugin-title">
            <div class="sal-modal-head">
                <h3 id="dlg-upload-plugin-title">⬆️ Neues Plugin hochladen (.zip oder .py)</h3>
                <button type="button" class="sal-modal-close" data-dialog-close aria-label="Schließen">×</button>
            </div>
            <div class="sal-modal-body">
                <p style="margin-top:0;font-size:13px;color:#475569;">
                    Die hochgeladene Datei wird direkt in <code>plugins/</code> abgelegt, gescannt und ohne Container-Neubau eingebunden.
                </p>
                <form method="post" action="/admin/plugins/upload" enctype="multipart/form-data" data-admin-ajax data-admin-reset data-refresh-target="admin-plugins-panel" data-success-msg="Plugin installiert">
                    <div class="sal-modal-field" style="margin-bottom:12px;">
                        <label>Plugin-Datei (.zip oder .py) *</label>
                        <input type="file" name="plugin_file" accept=".zip,.py" required>
                    </div>
                    <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px;font-size:11.5px;color:#334155;line-height:1.5;">
                        <b>Plugin-Aufbau:</b><br>
                        <code>PLUGIN_META = {{"id": "mein_tool", "name": "Mein Tool", "nav_tab": ("mein_tool", "🛠️ Tool"), "route_prefixes": ("/mein_tool",)}}</code><br>
                        <code>def render_page(request, user, db): ...</code> oder <code>def register_plugin(app, SessionLocal, get_current_user): ...</code>
                    </div>
                    <div class="sal-modal-footer">
                        <output class="admin-status-out" data-admin-status style="margin-right:auto;"></output>
                        <button type="button" class="btn-secondary" data-dialog-close>Abbrechen</button>
                        <button type="submit" class="btn-success">📦 Plugin installieren</button>
                    </div>
                </form>
            </div>
        </dialog>
    </div>
    """
