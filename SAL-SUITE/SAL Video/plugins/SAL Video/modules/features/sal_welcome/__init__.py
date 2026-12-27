"""SAL Welcome — Automatische Begrüßung neuer Mitglieder (sehr geringer Ressourcenbedarf)."""
import html
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Set
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_welcome",
    "name": "SAL Welcome",
    "version": "1.0.0",
    "description": "Automatische Begrüßung neuer Mitglieder (Benachrichtigung, optionaler Willkommens-Banner und Admin-Einstellungen) mit sehr geringem Ressourcenbedarf.",
    "route_prefixes": (
        "/admin/welcome",
        "/api/welcome",
        "/welcome/",
    ),
}

ADMIN_PATH = "/admin/welcome"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "notification_enabled": True,
    "banner_enabled": True,
    "message": "Willkommen bei {site}! Schön, dass du dabei bist — entdecke Videos, Channels und die Community.",
    "target_url": "",
}

_ADMIN_SECTIONS = [
    ("general", "Allgemeine Einstellungen"),
    ("mail", "Mail Server"),
    ("users", "👥 Benutzer & Mitgliedschaften"),
    ("youtube", "YouTube-Schnittstelle"),
    ("channels", "Channel Verwaltung"),
    ("channel_list", "Kanalliste"),
    ("videos", "Videoliste"),
    ("movies", "🎬 SAL Movies"),
    ("statistics", "Video-Statistiken"),
    ("storage", "💾 Speicher & Komprimierung"),
    ("ads", "Werbekampagnen"),
    ("monetization", "🪙 SAL Coins & Nachweise"),
    ("modules", "🧩 Module & Plugins"),
]

_ADMIN_LAYOUT_CSS = (
    "<style>"
    ".layout main{min-width:0}"
    ".admin-layout{display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}"
    ".admin-nav{background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:10px;position:sticky;top:80px}"
    ".admin-nav a{display:block;padding:11px 14px;border-radius:8px;color:#334155;font-weight:600;text-decoration:none}"
    ".admin-nav a.active,.admin-nav a:hover{background:#ffe8ee;color:#be123c}"
    ".admin-content{min-width:0;margin:0}"
    "@media(max-width:820px){.admin-layout{grid-template-columns:150px minmax(0,1fr);gap:14px}.admin-nav{padding:6px}.admin-nav a{padding:9px 8px;font-size:14px}}"
    "</style>"
)


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _require_admin(request: Request, current):
    user = current(request)
    if not user or request.session.get("impersonator_id"):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    if not bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time()):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    return user


def _ensure_table(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_welcome_greeted (
            user_id INTEGER PRIMARY KEY,
            banner_dismissed INTEGER NOT NULL DEFAULT 0,
            greeted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )


def _get_config(db) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    try:
        row = db.execute("SELECT value FROM video_settings WHERE key = 'sal_welcome_cfg'").fetchone()
        if row and row["value"]:
            parsed = json.loads(row["value"])
            if isinstance(parsed, dict):
                cfg.update(parsed)
    except Exception:
        pass
    cfg["enabled"] = bool(cfg.get("enabled", True))
    cfg["notification_enabled"] = bool(cfg.get("notification_enabled", True))
    cfg["banner_enabled"] = bool(cfg.get("banner_enabled", True))
    cfg["message"] = str(cfg.get("message") or DEFAULT_CONFIG["message"]).strip()[:300]
    cfg["target_url"] = str(cfg.get("target_url") or "").strip()[:200]
    return cfg


def _save_config(db, cfg: Dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO video_settings (key, value) VALUES ('sal_welcome_cfg', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(cfg, ensure_ascii=False),),
    )


def _site_name(db) -> str:
    try:
        row = db.execute("SELECT value FROM video_settings WHERE key = 'site_title'").fetchone()
        if row and row["value"]:
            return str(row["value"]).strip()
    except Exception:
        pass
    return "SAL Videos"


def _format_welcome_msg(template: str, username: str, site_title: str) -> str:
    return (
        template
        .replace("{user}", username or "Mitglied")
        .replace("{username}", username or "Mitglied")
        .replace("{site}", site_title or "SAL Videos")
        .strip()
    )


def _process_new_user_greeting(db, user: Dict[str, Any], prefix: str) -> bool:
    """Legt einmalig Begrüßungs-Benachrichtigung & Willkommens-Eintrag für neue Nutzer an. Gibt True zurück, falls Banner gezeigt werden soll."""
    cfg = _get_config(db)
    if not cfg.get("enabled"):
        return False
    uid = int(user["id"])
    uname = str(user.get("username") or "")
    site_title = _site_name(db)
    msg = _format_welcome_msg(cfg["message"], uname, site_title)
    if not msg:
        return False

    _ensure_table(db)
    existing = db.execute("SELECT user_id, banner_dismissed FROM sal_welcome_greeted WHERE user_id = ?", (uid,)).fetchone()
    if not existing:
        target = cfg.get("target_url") or f"{prefix}/my"
        if cfg.get("notification_enabled"):
            try:
                db.execute(
                    "INSERT INTO notifications (user_id, message, target_url) VALUES (?, ?, ?)",
                    (uid, msg, target),
                )
            except Exception:
                pass
        db.execute(
            "INSERT INTO sal_welcome_greeted (user_id, banner_dismissed) VALUES (?, 0)",
            (uid,),
        )
        return bool(cfg.get("banner_enabled"))

    return bool(cfg.get("banner_enabled")) and not bool(existing["banner_dismissed"])


def _render_admin_shell(database, prefix: str, content_html: str) -> str:
    disabled_secs: Set[str] = set()
    try:
        from module_manager import get_disabled_admin_sections
        with database() as db:
            disabled_secs = get_disabled_admin_sections(db)
    except Exception:
        pass
    links = [
        f'<a href="{html.escape(prefix, quote=True)}/admin?section={key}">{html.escape(label)}</a>'
        for key, label in _ADMIN_SECTIONS
        if key not in disabled_secs
    ]
    links.append(f'<a href="{html.escape(prefix + ADMIN_PATH, quote=True)}" class="active">👋 SAL Welcome</a>')
    return (
        _ADMIN_LAYOUT_CSS
        + '<div class="admin-layout">'
        + '<nav class="admin-nav" aria-label="Admin-Menü">'
        + "".join(links)
        + '</nav>'
        + '<div class="card admin-content" id="admin-content">'
        + content_html
        + '</div></div>'
    )


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/welcome/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str, is_admin_route: bool) -> str:
    if is_admin_route:
        target_href = f"{prefix}{ADMIN_PATH}"
        if target_href not in html_text:
            link = f'<a href="{html.escape(target_href, quote=True)}">👋 SAL Welcome</a>'
            html_text = re.sub(
                r'(<nav\s+class="admin-nav"[^>]*>.*?)(</nav>)',
                lambda m: m.group(1) + link + m.group(2),
                html_text,
                count=1,
                flags=re.DOTALL,
            )
    if "/welcome/welcome.js" not in html_text:
        tags = (
            f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/welcome/welcome.css?v=1.0.0">'
            f'<script src="{html.escape(prefix, quote=True)}/welcome/welcome.js?v=1.0.0" defer></script>'
        )
        if "</body>" in html_text:
            html_text = html_text.replace("</body>", tags + "</body>", 1)
        else:
            html_text += tags
    return html_text


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_table(db)
    except Exception:
        pass



    @router.get("/welcome/welcome.css")
    def wl_css_asset():
        f = ASSET_DIR / "welcome.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/welcome/welcome.js")
    def wl_js_asset():
        f = ASSET_DIR / "welcome.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/welcome/status")
    def api_welcome_status(request: Request):
        user = current(request)
        if not user:
            return JSONResponse({"ok": True, "show_banner": False})
        with database() as db:
            cfg = _get_config(db)
            show = _process_new_user_greeting(db, dict(user), prefix)
            msg = _format_welcome_msg(cfg["message"], str(user.get("username") or ""), _site_name(db))
        return JSONResponse({"ok": True, "show_banner": show, "message": msg}, headers={"Cache-Control": "no-store"})

    @router.post("/api/welcome/dismiss")
    def api_welcome_dismiss(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        uid = int(user["id"])
        with database() as db:
            _ensure_table(db)
            db.execute(
                """INSERT INTO sal_welcome_greeted (user_id, banner_dismissed) VALUES (?, 1)
                   ON CONFLICT(user_id) DO UPDATE SET banner_dismissed = 1""",
                (uid,),
            )
        return JSONResponse({"ok": True})

    @router.get(ADMIN_PATH)
    def admin_welcome_page(request: Request, msg: str = ""):
        user = _require_admin(request, current)
        with database() as db:
            _ensure_table(db)
            cfg = _get_config(db)
            row = db.execute("SELECT COUNT(*) AS cnt FROM sal_welcome_greeted").fetchone()
            greeted_cnt = int(row["cnt"] if hasattr(row, "keys") else row[0])

        def chk(key, label):
            checked = "checked" if cfg.get(key) else ""
            return f'<label style="display:flex;align-items:center;gap:8px;margin:8px 0;font-size:13.5px"><input type="checkbox" name="{key}" value="1" {checked} style="width:auto"> {html.escape(label)}</label>'

        banner = (
            f'<div style="background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(msg)}</div>'
            if msg else ""
        )

        content = f"""
        <div>
          {banner}
          <h2 style="margin-top:0">👋 SAL Welcome — Automatische Begrüßung neuer Mitglieder</h2>
          <p style="color:#64748b;margin-top:4px">
            Sehr geringer Ressourcenbedarf: Es läuft kein Hintergrund-Loop, sondern die Begrüßung wird erst beim ersten Aufruf des neuen Mitglieds ausgelöst. Bisher begrüßt: <strong>{greeted_cnt}</strong> Mitglieder.
          </p>

          <form method="post" action="{prefix}{ADMIN_PATH}/settings" style="display:grid;gap:12px;max-width:680px;margin-top:14px">
            {chk('enabled', 'Automatische Begrüßung aktivieren')}
            {chk('notification_enabled', 'Begrüßungs-Benachrichtigung ins Postfach / Glocke senden')}
            {chk('banner_enabled', 'Schmalen Willkommens-Banner oben auf der Seite anzeigen (schließbar)')}
            <label>Willkommensnachricht (Platzhalter: <code>{{user}}</code>, <code>{{site}}</code>)
              <textarea name="message" rows="3" maxlength="300" required>{html.escape(cfg['message'])}</textarea>
            </label>
            <label>Ziel-Link in der Benachrichtigung (optional)
              <input type="text" name="target_url" value="{html.escape(cfg['target_url'], quote=True)}" placeholder="{html.escape(prefix)}/my">
            </label>
            <div><button type="submit" style="padding:9px 16px;font-weight:700">💾 Einstellungen speichern</button></div>
          </form>
        </div>
        """
        resp = page("Admin CP · SAL Welcome", _render_admin_shell(database, prefix, content), user["username"])
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @router.post(ADMIN_PATH + "/settings")
    def admin_welcome_save(
        request: Request,
        enabled: str = Form(""),
        notification_enabled: str = Form(""),
        banner_enabled: str = Form(""),
        message: str = Form(...),
        target_url: str = Form(""),
    ):
        _require_admin(request, current)
        clean_msg = message.strip()[:300] or DEFAULT_CONFIG["message"]
        cfg = {
            "enabled": bool(enabled),
            "notification_enabled": bool(notification_enabled),
            "banner_enabled": bool(banner_enabled),
            "message": clean_msg,
            "target_url": target_url.strip()[:200],
        }
        with database() as db:
            _ensure_table(db)
            _save_config(db, cfg)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "SAL Welcome Einstellungen gespeichert."}), status_code=303)

    app.include_router(router)
