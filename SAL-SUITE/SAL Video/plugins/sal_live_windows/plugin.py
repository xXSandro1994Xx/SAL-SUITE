"""SAL Live-Zeitfenster — Livestream-Freigabe-Zeitfenster für alle Gratis-Mitglieder oder einzelne Benutzer."""
import datetime as dt
import hashlib
import html
import re
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

PLUGIN_DIR = Path(__file__).resolve().parent
BERLIN_TZ = ZoneInfo("Europe/Berlin")

PLUGIN_META = {
    "id": "sal_live_windows",
    "name": "SAL Live-Zeitfenster",
    "version": "1.0.0",
    "description": (
        "Livestream-Freigabe-Zeitfenster für alle Gratis-Mitglieder oder einzelne Benutzer. "
        "Schaltet das Live-Studio für das Zeitfenster automatisch frei und zeigt oben einen schmalen roten Banner "
        "(wegklickbar bis zum nächsten Login)."
    ),
    "route_prefixes": ("/admin/live-windows", "/api/live-windows", "/live-windows/"),
}

ADMIN_PATH = "/admin/live-windows"
_CURRENT_CHECK_UID: ContextVar[Optional[int]] = ContextVar("sal_live_window_uid", default=None)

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
    ".admin-content table{width:100%;border-collapse:collapse}"
    ".admin-content th,.admin-content td{text-align:left;padding:10px;border-bottom:1px solid #8884;vertical-align:top}"
    "@media(max-width:820px){.admin-layout{grid-template-columns:150px minmax(0,1fr);gap:14px}.admin-nav{padding:6px}.admin-nav a{padding:9px 8px;font-size:14px}}"
    "</style>"
)


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, PLUGIN_META["id"]))
    except Exception:
        return True


def _require_admin(request: Request, current):
    user = current(request)
    if not user or request.session.get("impersonator_id"):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    is_admin = bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time())
    if not is_admin:
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    return user


def _ensure_table(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_live_access_windows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL DEFAULT 'all_free',
            target_user_id INTEGER,
            target_username TEXT NOT NULL DEFAULT '',
            starts_at INTEGER NOT NULL,
            ends_at INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        )"""
    )


def _format_window_label(starts_at: int, ends_at: int) -> str:
    start = dt.datetime.fromtimestamp(int(starts_at), BERLIN_TZ)
    end = dt.datetime.fromtimestamp(int(ends_at), BERLIN_TZ)
    end_fmt = "%H:%M" if start.date() == end.date() else "%d.%m.%Y, %H:%M"
    return f"{start:%d.%m.%Y, %H:%M} – {end.strftime(end_fmt)} Uhr (Berlin)"


def _parse_local_datetime(raw: str) -> int:
    val = (raw or "").strip()
    if not val:
        raise HTTPException(422, "Bitte Start- und Endzeit angeben.")
    try:
        parsed = dt.datetime.fromisoformat(val)
    except ValueError:
        raise HTTPException(422, "Ungültiges Datums-/Zeitformat.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BERLIN_TZ)
    return int(parsed.timestamp())


def _find_active_plugin_window(db, user_id: Optional[int], now_ts: Optional[int] = None) -> Optional[Dict[str, Any]]:
    _ensure_table(db)
    now = int(now_ts if now_ts is not None else time.time())
    if user_id is not None:
        row = db.execute(
            """SELECT * FROM sal_live_access_windows
               WHERE starts_at <= ? AND ends_at > ?
                 AND (scope = 'all_free' OR (scope = 'user' AND target_user_id = ?))
               ORDER BY CASE WHEN scope = 'user' THEN 0 ELSE 1 END, ends_at DESC
               LIMIT 1""",
            (now, now, int(user_id)),
        ).fetchone()
    else:
        row = db.execute(
            """SELECT * FROM sal_live_access_windows
               WHERE starts_at <= ? AND ends_at > ? AND scope = 'all_free'
               ORDER BY ends_at DESC
               LIMIT 1""",
            (now, now),
        ).fetchone()
    return dict(row) if row else None


def _find_banner_window(db, user_id: int, is_free_member: bool, is_admin: bool) -> Optional[Dict[str, Any]]:
    _ensure_table(db)
    now = int(time.time())
    # 1. Aktives persönliches Zeitfenster (gilt immer für den ausgewählten Benutzer)
    row = db.execute(
        """SELECT * FROM sal_live_access_windows
           WHERE scope = 'user' AND target_user_id = ? AND starts_at <= ? AND ends_at > ?
           ORDER BY ends_at DESC LIMIT 1""",
        (user_id, now, now),
    ).fetchone()
    if row:
        return dict(row)

    # 2. Aktives globales Zeitfenster für Gratis-Mitglieder (oder Admin-Vorschau)
    if is_free_member or is_admin:
        row = db.execute(
            """SELECT * FROM sal_live_access_windows
               WHERE scope = 'all_free' AND starts_at <= ? AND ends_at > ?
               ORDER BY ends_at DESC LIMIT 1""",
            (now, now),
        ).fetchone()
        if row:
            return dict(row)

    # 3. Nächstes geplantes persönliches Zeitfenster
    row = db.execute(
        """SELECT * FROM sal_live_access_windows
           WHERE scope = 'user' AND target_user_id = ? AND starts_at > ?
           ORDER BY starts_at ASC LIMIT 1""",
        (user_id, now),
    ).fetchone()
    if row:
        return dict(row)

    # 4. Nächstes geplantes globales Zeitfenster für Gratis-Mitglieder (oder Admin-Vorschau)
    if is_free_member or is_admin:
        row = db.execute(
            """SELECT * FROM sal_live_access_windows
               WHERE scope = 'all_free' AND starts_at > ?
               ORDER BY starts_at ASC LIMIT 1""",
            (now,),
        ).fetchone()
        if row:
            return dict(row)

    return None


def _install_livestream_hooks(database) -> None:
    """Erweitert modules.packages, damit globale UND benutzerbezogene Zeitfenster das Live-Studio freischalten."""
    import modules.packages as pkg

    if getattr(pkg, "_sal_live_windows_patched", False):
        return

    orig_entitlements = pkg.effective_user_entitlements
    orig_active_window = pkg.active_free_live_window
    orig_quota = pkg.get_livestream_quota_status

    def patched_entitlements(db, user_id: int):
        _CURRENT_CHECK_UID.set(int(user_id))
        ent = orig_entitlements(db, user_id)
        if _is_plugin_enabled(database) and not ent.get("livestream_enabled"):
            try:
                now_ts = int(time.time())
                # Wenn ein persönliches Zeitfenster aktiv ist, Livestream direkt freischalten
                win = _find_active_plugin_window(db, int(user_id), now_ts)
                if win and win.get("scope") == "user":
                    ent = dict(ent)
                    ent["livestream_enabled"] = True
            except Exception:
                pass
        return ent

    def patched_active_free_live_window(db, now_dt=None):
        if _is_plugin_enabled(database):
            try:
                now_ts = int(now_dt.timestamp()) if now_dt is not None else int(time.time())
                uid = _CURRENT_CHECK_UID.get()
                win = _find_active_plugin_window(db, uid, now_ts)
                if win:
                    return win
            except Exception:
                pass
        return orig_active_window(db, now_dt=now_dt)

    def patched_quota(db, user_id: int, now_dt=None, force_admin: bool = False):
        _CURRENT_CHECK_UID.set(int(user_id))
        if _is_plugin_enabled(database) and not force_admin:
            try:
                ent = orig_entitlements(db, user_id)
                if not ent.get("is_admin") and not ent.get("livestream_enabled"):
                    now_ts = int(now_dt.timestamp()) if now_dt is not None else int(time.time())
                    win = _find_active_plugin_window(db, int(user_id), now_ts)
                    if win and (win.get("scope") == "user" or ent.get("membership_slug") == "free"):
                        week = pkg.current_week_key(now_dt)
                        return {
                            "allowed": True,
                            "reason": "",
                            "unlimited": False,
                            "week_key": week,
                            "used_seconds": 0,
                            "limit_seconds": max(60, int(win["ends_at"] - win["starts_at"])),
                            "remaining_seconds": max(0, int(win["ends_at"] - now_ts)),
                            "window_start": "",
                            "window_end": "",
                            "window_label": _format_window_label(win["starts_at"], win["ends_at"]),
                            "in_window": True,
                            "free_window_ends_at": int(win["ends_at"]),
                        }
            except Exception:
                pass
        return orig_quota(db, user_id, now_dt=now_dt, force_admin=force_admin)

    pkg.effective_user_entitlements = patched_entitlements
    pkg.active_free_live_window = patched_active_free_live_window
    pkg.get_livestream_quota_status = patched_quota
    pkg._sal_live_windows_patched = True


def _render_admin_shell(database, prefix: str, content_html: str) -> str:
    disabled_secs = set()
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
    links.append(
        f'<a href="{html.escape(prefix + ADMIN_PATH, quote=True)}" class="active">🔴 Live-Zeitfenster</a>'
    )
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
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/live-windows/")):
        return True
    return False


def _inject_html(html_text: str, prefix: str, is_admin_route: bool) -> str:
    if is_admin_route:
        target_href = f"{prefix}{ADMIN_PATH}"
        if target_href not in html_text:
            link = f'<a href="{html.escape(target_href, quote=True)}">🔴 Live-Zeitfenster</a>'
            html_text = re.sub(
                r'(<nav\s+class="admin-nav"[^>]*>.*?)(</nav>)',
                lambda m: m.group(1) + link + m.group(2),
                html_text,
                count=1,
                flags=re.DOTALL,
            )
    if "/live-windows/livewindows.js" not in html_text:
        tags = (
            f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/live-windows/livewindows.css?v=1.0.0">'
            f'<script src="{html.escape(prefix, quote=True)}/live-windows/livewindows.js?v=1.0.0" defer></script>'
        )
        if "</body>" in html_text:
            html_text = html_text.replace("</body>", tags + "</body>", 1)
        else:
            html_text += tags
    return html_text


def register_plugin(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_table(db)
    except Exception:
        pass

    _install_livestream_hooks(database)

    # Bestehende GET-Routen direkt wrappen (funktioniert sofort beim Live-Upload ohne app.middleware)
    for route in list(getattr(app.router, "routes", [])):
        rpath = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if "GET" not in methods or not rpath:
            continue
        if _is_excluded_path(rpath, prefix):
            continue
        if getattr(route, "_sal_live_windows_hooked", False):
            continue
        orig_app = getattr(route, "app", None)
        if orig_app is None:
            continue
        is_admin_route = rpath == "/admin"

        def _make_wrapped(wrapped_orig, admin_flag):
            async def live_windows_wrapped(scope, receive, send):
                if scope.get("type") != "http":
                    await wrapped_orig(scope, receive, send)
                    return
                req_path = scope.get("path", "/")
                if _is_excluded_path(req_path, prefix) or not _is_plugin_enabled(database):
                    await wrapped_orig(scope, receive, send)
                    return
                has_session = False
                for hk, hv in scope.get("headers") or []:
                    if hk.lower() == b"cookie" and b"sal_video_session=" in hv:
                        has_session = True
                        break
                if not has_session:
                    await wrapped_orig(scope, receive, send)
                    return

                start_message = None
                chunks = []

                async def capture_send(message):
                    nonlocal start_message
                    if message["type"] == "http.response.start":
                        start_message = message
                    elif message["type"] == "http.response.body":
                        chunks.append(message.get("body", b""))
                        if not message.get("more_body", False):
                            raw = b"".join(chunks)
                            status = start_message.get("status", 200) if start_message else 200
                            headers = list(start_message.get("headers", [])) if start_message else []
                            ctype = ""
                            for k, v in headers:
                                if k.lower() == b"content-type":
                                    ctype = v.decode("latin1", errors="ignore").lower()
                                    break
                            if status == 200 and "text/html" in ctype:
                                try:
                                    patched = _inject_html(raw.decode("utf-8"), prefix, admin_flag)
                                    raw = patched.encode("utf-8")
                                    headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
                                    headers.append((b"content-length", str(len(raw)).encode("ascii")))
                                    start_message = {**start_message, "headers": headers}
                                except Exception:
                                    pass
                            await send(start_message)
                            await send({"type": "http.response.body", "body": raw, "more_body": False})
                    else:
                        await send(message)

                await wrapped_orig(scope, receive, capture_send)

            return live_windows_wrapped

        route.app = _make_wrapped(orig_app, is_admin_route)
        route._sal_live_windows_hooked = True

    @router.get("/live-windows/livewindows.css")
    def lw_css_asset():
        f = PLUGIN_DIR / "livewindows.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(
            content=f.read_text(encoding="utf-8"),
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @router.get("/live-windows/livewindows.js")
    def lw_js_asset():
        f = PLUGIN_DIR / "livewindows.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(
            content=f.read_text(encoding="utf-8"),
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @router.get("/api/live-windows/banner")
    def api_banner(request: Request):
        user = current(request)
        if not user:
            return JSONResponse({"show": False})
        uid = int(user["id"])
        is_admin = bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time())
        raw_cookie = request.cookies.get("sal_video_session", "")
        session_key = hashlib.sha256(f"{uid}:{raw_cookie}".encode()).hexdigest()[:16]

        from modules.packages import effective_user_entitlements
        with database() as db:
            _ensure_table(db)
            ent = effective_user_entitlements(db, uid)
            is_free = ent.get("membership_slug") == "free"
            win = _find_banner_window(db, uid, is_free, is_admin)

        if not win:
            return JSONResponse({"show": False}, headers={"Cache-Control": "no-store"})

        now = int(time.time())
        is_active = int(win["starts_at"]) <= now < int(win["ends_at"])
        if win["scope"] == "user":
            headline = "🔴 Persönliche Livestream-Freigabe aktiv" if is_active else "🕒 Deine nächste Livestream-Freigabe"
        else:
            headline = "🔴 Livestream-Freigabe für Gratis-Mitglieder aktiv" if is_active else "🕒 Nächste Livestream-Freigabe für Gratis-Mitglieder"

        return JSONResponse(
            {
                "show": True,
                "session_key": session_key,
                "window": {
                    "id": int(win["id"]),
                    "scope": str(win["scope"]),
                    "is_active": is_active,
                    "headline": headline,
                    "time_label": _format_window_label(win["starts_at"], win["ends_at"]),
                    "note": str(win["note"] or ""),
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.get(ADMIN_PATH)
    def admin_live_windows_page(request: Request, msg: str = "", err: str = ""):
        user = _require_admin(request, current)
        now = int(time.time())
        with database() as db:
            _ensure_table(db)
            rows = db.execute(
                "SELECT * FROM sal_live_access_windows ORDER BY ends_at DESC, id DESC LIMIT 100"
            ).fetchall()
            users = db.execute(
                "SELECT id, username FROM users WHERE status = 'active' ORDER BY LOWER(username) ASC LIMIT 300"
            ).fetchall()

        user_options = "".join(
            f'<option value="{html.escape(str(u["username"]), quote=True)}">'
            for u in users
        )

        now_dt = dt.datetime.now(BERLIN_TZ).replace(second=0, microsecond=0)
        default_start = now_dt.strftime("%Y-%m-%dT%H:%M")
        default_end = (now_dt + dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")

        table_rows = []
        for r in rows:
            s_ts, e_ts = int(r["starts_at"]), int(r["ends_at"])
            if s_ts <= now < e_ts:
                status_html = '<span style="color:#16a34a;font-weight:700">🟢 Aktiv</span>'
            elif now < s_ts:
                status_html = '<span style="color:#2563eb;font-weight:700">🕒 Geplant</span>'
            else:
                status_html = '<span style="color:#64748b">⏹ Abgelaufen</span>'
            target_html = (
                "<strong>Alle Gratis-Mitglieder</strong>"
                if r["scope"] == "all_free"
                else f'👤 Benutzer: <strong>{html.escape(str(r["target_username"] or ("#" + str(r["target_user_id"]))))}</strong>'
            )
            table_rows.append(
                f"""<tr>
                  <td>{target_html}</td>
                  <td>{html.escape(_format_window_label(s_ts, e_ts))}</td>
                  <td>{html.escape(str(r["note"] or "—"))}</td>
                  <td>{status_html}</td>
                  <td>
                    <form method="post" action="{prefix}{ADMIN_PATH}/delete" style="margin:0"
                          onsubmit="return confirm('Zeitfenster wirklich löschen?');">
                      <input type="hidden" name="window_id" value="{r['id']}">
                      <button type="submit" class="danger" style="padding:5px 10px;font-size:12px">🗑 Löschen</button>
                    </form>
                  </td>
                </tr>"""
            )

        banners = ""
        if msg:
            banners += f'<div style="background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(msg)}</div>'
        if err:
            banners += f'<div style="background:#fef2f2;border:1px solid #ef4444;color:#991b1b;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(err)}</div>'

        content = f"""
        <div>
          {banners}
          <h2 style="margin-top:0">🔴 Livestream-Freigabe-Zeitfenster</h2>
          <p style="color:#64748b;margin-top:4px">
            Lege Zeitfenster fest, in denen <strong>alle Gratis-Mitglieder</strong> oder <strong>einzelne Benutzer</strong> kurzzeitig live streamen dürfen.
            Oben auf der Seite erscheint automatisch ein schmaler roter Hinweis-Banner (wegklickbar bis zum nächsten Login).
          </p>

          <div class="admin-panel-box" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0">
            <h3 style="margin-top:0">➕ Neues Zeitfenster anlegen</h3>
            <form method="post" action="{prefix}{ADMIN_PATH}/add" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;align-items:end">
              <label>Freigabe für
                <select name="scope" id="lw-scope-select" onchange="document.getElementById('lw-user-wrap').style.display=this.value==='user'?'block':'none';">
                  <option value="all_free">Alle Gratis-Mitglieder</option>
                  <option value="user">Einzelner Benutzer</option>
                </select>
              </label>
              <label id="lw-user-wrap" style="display:none">Benutzername
                <input name="username" list="lw-users-datalist" placeholder="Benutzername wählen …" autocomplete="off">
                <datalist id="lw-users-datalist">{user_options}</datalist>
              </label>
              <label>Start (Berlin)
                <input type="datetime-local" name="starts_at" value="{default_start}" required>
              </label>
              <label>Ende (Berlin)
                <input type="datetime-local" name="ends_at" value="{default_end}" required>
              </label>
              <label>Kurzer Hinweis (optional)
                <input type="text" name="note" maxlength="120" placeholder="z. B. Open-Mic Abend">
              </label>
              <div><button type="submit" style="padding:10px 16px;font-weight:700">✓ Zeitfenster freigeben</button></div>
            </form>
          </div>

          <h3>Aktive &amp; geplante Zeitfenster</h3>
          <div style="overflow-x:auto">
            <table>
              <thead><tr><th>Zielgruppe</th><th>Zeitraum</th><th>Hinweis</th><th>Status</th><th>Aktion</th></tr></thead>
              <tbody>{"".join(table_rows) or '<tr><td colspan="5">Noch keine Zeitfenster angelegt.</td></tr>'}</tbody>
            </table>
          </div>
        </div>
        """
        resp = page("Admin CP · Live-Zeitfenster", _render_admin_shell(database, prefix, content), user["username"])
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @router.post(ADMIN_PATH + "/add")
    def admin_live_windows_add(
        request: Request,
        scope: str = Form("all_free"),
        username: str = Form(""),
        starts_at: str = Form(...),
        ends_at: str = Form(...),
        note: str = Form(""),
    ):
        admin_user = _require_admin(request, current)
        if scope not in ("all_free", "user"):
            return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": "Ungültige Zielgruppe."}), status_code=303)
        try:
            s_ts = _parse_local_datetime(starts_at)
            e_ts = _parse_local_datetime(ends_at)
        except HTTPException as exc:
            return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": str(exc.detail)}), status_code=303)
        if e_ts <= s_ts:
            return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": "Die Endzeit muss nach der Startzeit liegen."}), status_code=303)

        target_uid = None
        target_uname = ""
        with database() as db:
            _ensure_table(db)
            if scope == "user":
                uname = username.strip()
                if not uname:
                    return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": "Bitte einen Benutzernamen eingeben."}), status_code=303)
                row = db.execute("SELECT id, username FROM users WHERE LOWER(username) = LOWER(?)", (uname,)).fetchone()
                if not row:
                    return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": f"Benutzer '{uname}' nicht gefunden."}), status_code=303)
                target_uid = int(row["id"])
                target_uname = str(row["username"])

            now_str = dt.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d %H:%M")
            db.execute(
                """INSERT INTO sal_live_access_windows
                   (scope, target_user_id, target_username, starts_at, ends_at, note, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (scope, target_uid, target_uname, s_ts, e_ts, note.strip()[:120], str(admin_user["username"]), now_str),
            )
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Livestream-Zeitfenster erfolgreich angelegt."}), status_code=303)

    @router.post(ADMIN_PATH + "/delete")
    def admin_live_windows_delete(request: Request, window_id: int = Form(...)):
        _require_admin(request, current)
        with database() as db:
            _ensure_table(db)
            db.execute("DELETE FROM sal_live_access_windows WHERE id = ?", (window_id,))
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Zeitfenster gelöscht."}), status_code=303)

    app.include_router(router)
