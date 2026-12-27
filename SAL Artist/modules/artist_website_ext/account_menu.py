"""Künstler-Website Konto-Bereich oben rechts (Login / Registrieren / Profilmenü / SAL Login / Backend-Sync)."""
import hashlib
import hmac
import html
import os
import re
import urllib.parse
from typing import Optional

import bcrypt
import jwt
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import text

from modules.artist_website_ext.common import (
    fmt_dt,
    public_root_for_request,
    safe_rollback,
)

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]{3,40}$")
COOKIE_NAME = "sal_site_acct"
COOKIE_TTL = 30 * 24 * 3600


def _secret() -> str:
    return (os.getenv("SECRET_SALT") or os.getenv("SAL_SHIRTEE_STORAGE_SECRET") or "SalAgencyAccountSecret#2026").strip()


def _hash_pw(pw: str) -> str:
    return bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _verify_pw(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode("utf-8"), (hashed or "").encode("utf-8"))
    except Exception:
        return False


def _sign_session(account_id: int, pw_hash: str) -> str:
    import time
    ts = int(time.time())
    raw = f"{int(account_id)}.{ts}"
    sig = hashlib.sha256(f"{raw}.{(pw_hash or '')[:24]}.{_secret()}".encode("utf-8")).hexdigest()[:32]
    return f"{raw}.{sig}"


def _verify_session(token: str, db) -> Optional[dict]:
    import time
    if not token or "." not in token:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        aid = int(parts[0])
        ts = int(parts[1])
    except ValueError:
        return None
    if ts > int(time.time()) + 60 or (int(time.time()) - ts) > COOKIE_TTL:
        return None
    row = db.execute(
        text(
            "SELECT id, username, email, display_name, password_hash, avatar_url, "
            "origin_artist_id, origin_artist_name, origin_site_slug, origin_domain, portal_user_id "
            "FROM agency_site_accounts WHERE id = :id AND active = TRUE LIMIT 1"
        ),
        {"id": aid},
    ).fetchone()
    if not row:
        return None
    expected = hashlib.sha256(f"{aid}.{ts}.{(row[4] or '')[:24]}.{_secret()}".encode("utf-8")).hexdigest()[:32]
    if not hmac.compare_digest(parts[2], expected):
        return None
    return {
        "id": int(row[0]),
        "username": str(row[1] or ""),
        "email": str(row[2] or ""),
        "display_name": str(row[3] or row[1] or ""),
        "avatar_url": str(row[5] or ""),
        "origin_artist_id": int(row[6] or 0),
        "origin_artist_name": str(row[7] or ""),
        "origin_site_slug": str(row[8] or ""),
        "origin_domain": str(row[9] or ""),
        "portal_user_id": int(row[10]) if row[10] else None,
        "source": "site_account",
    }


def ensure_account_tables(db) -> None:
    stmts = (
        """CREATE TABLE IF NOT EXISTS agency_artist_account_menu (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            show_sal_login BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_site_accounts (
            id SERIAL PRIMARY KEY,
            username VARCHAR(60) NOT NULL UNIQUE,
            email VARCHAR(254) NOT NULL UNIQUE,
            display_name VARCHAR(100) NOT NULL DEFAULT '',
            password_hash VARCHAR(255) NOT NULL,
            avatar_url VARCHAR(500) NOT NULL DEFAULT '',
            origin_artist_id INTEGER NOT NULL DEFAULT 0,
            origin_artist_name VARCHAR(160) NOT NULL DEFAULT '',
            origin_site_slug VARCHAR(120) NOT NULL DEFAULT '',
            origin_domain VARCHAR(253) NOT NULL DEFAULT '',
            portal_user_id INTEGER NULL,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW()
        );""",
        # Bestehende Installationen können die Kontotabelle bereits aus einer
        # älteren Version besitzen. Die Spaltenmigration verhindert, dass die
        # öffentliche Kontoansicht dort mit einem fehlenden Feld ausfällt.
        "ALTER TABLE agency_artist_account_menu ADD COLUMN IF NOT EXISTS show_sal_login BOOLEAN NOT NULL DEFAULT TRUE;",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS display_name VARCHAR(100) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS avatar_url VARCHAR(500) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS origin_artist_id INTEGER NOT NULL DEFAULT 0;",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS origin_artist_name VARCHAR(160) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS origin_site_slug VARCHAR(120) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS origin_domain VARCHAR(253) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS portal_user_id INTEGER NULL;",
        "ALTER TABLE agency_site_accounts ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE;",
    )
    for sql in stmts:
        try:
            db.execute(text(sql))
        except Exception:
            safe_rollback(db)
    try:
        db.commit()
    except Exception:
        safe_rollback(db)


def is_account_menu_enabled(db, artist_id: int) -> tuple[bool, bool]:
    if not artist_id:
        return False, True
    try:
        row = db.execute(
            text("SELECT enabled, show_sal_login FROM agency_artist_account_menu WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if not row:
            return False, True
        return bool(row[0]), bool(row[1])
    except Exception:
        safe_rollback(db)
        return False, True


def get_active_site_session(db, request: Optional[Request], portal_user=None) -> Optional[dict]:
    if request is not None:
        tok = request.cookies.get(COOKIE_NAME, "")
        if tok:
            try:
                acc = _verify_session(tok, db)
                if acc:
                    return acc
            except Exception:
                safe_rollback(db)
    if portal_user is not None:
        uname = str(getattr(portal_user, "username", "") or "")
        dname = str(getattr(portal_user, "display_name", "") or "") or uname
        pimg = str(getattr(portal_user, "profile_image", "") or "")
        av = f"/profile-images/{urllib.parse.quote(pimg)}" if pimg else ""
        return {
            "id": 0,
            "username": uname,
            "email": str(getattr(portal_user, "email", "") or ""),
            "display_name": dname,
            "avatar_url": av,
            "origin_artist_id": 0,
            "origin_artist_name": "",
            "origin_site_slug": "",
            "origin_domain": "",
            "portal_user_id": int(getattr(portal_user, "id", 0) or 0),
            "source": "portal",
        }
    return None


def _backend_origin() -> str:
    pub = (os.getenv("SAL_PUBLIC_URL") or "https://sal-sys.de").strip().rstrip("/")
    return pub if pub.startswith(("http://", "https://")) else "https://sal-sys.de"


def _backend_sso_url(return_to: str) -> str:
    return f"{_backend_origin()}/artist-account/sso?return_to={urllib.parse.quote(return_to or '/', safe='')}"


def _account_base_path(db, artist_id: int, root: str) -> str:
    if root:
        return f"{root}/konto"
    try:
        row = db.execute(text("SELECT slug FROM agency_artist_websites WHERE artist_id=:aid LIMIT 1"), {"aid": int(artist_id)}).fetchone()
        if row and row[0]:
            return f"/@{urllib.parse.quote(str(row[0]), safe='')}/konto"
    except Exception:
        safe_rollback(db)
    return "/konto"


def _initials(name: str) -> str:
    parts = [p[0] for p in (name or "?").strip().split() if p]
    return ("".join(parts[:2]) or "?").upper()


ACCOUNT_MENU_CSS = """
.sal-acct-wrap{position:relative;display:inline-flex;align-items:center;gap:8px;flex-shrink:0}
.sal-acct-btn{display:inline-flex;align-items:center;gap:7px;padding:8px 12px;border-radius:999px;border:1px solid var(--line);background:var(--surface);color:var(--text);font:inherit;font-size:.86rem;font-weight:700;text-decoration:none;cursor:pointer;transition:border-color .15s,background .15s}
.sal-acct-btn:hover{border-color:var(--accent);color:var(--accent)}
.sal-acct-btn.is-primary{background:var(--accent);color:#211324;border-color:transparent}
.sal-acct-btn.is-primary:hover{filter:brightness(1.05);color:#211324}
.sal-acct-avatar-btn{display:inline-flex;align-items:center;gap:8px;padding:3px 11px 3px 4px;border-radius:999px;border:1px solid var(--line);background:var(--surface);color:var(--text);font:inherit;font-size:.86rem;font-weight:700;cursor:pointer}
.sal-acct-avatar-btn:hover{border-color:var(--accent)}
.sal-acct-avatar{width:34px;height:34px;border-radius:50%;object-fit:cover;display:inline-grid;place-items:center;background:linear-gradient(135deg,#f9b38e,#7c3aed);color:#fff;font-size:.78rem;font-weight:800;flex:none;border:2px solid rgba(255,255,255,0.22)}
.sal-acct-dropdown{position:absolute;right:0;top:calc(100% + 8px);min-width:235px;background:#14182b;border:1px solid rgba(255,255,255,0.16);border-radius:14px;box-shadow:0 18px 42px rgba(0,0,0,0.55);padding:8px;z-index:1200;display:flex;flex-direction:column;gap:4px}
.sal-acct-dropdown[hidden]{display:none !important}
.sal-acct-drop-head{padding:8px 10px;border-bottom:1px solid rgba(255,255,255,0.1);margin-bottom:4px}
.sal-acct-drop-head strong{display:block;font-size:.92rem;color:#fff}
.sal-acct-drop-head span{display:block;font-size:.76rem;color:var(--muted)}
.sal-acct-dropdown a,.sal-acct-dropdown button{display:flex;align-items:center;gap:8px;width:100%;padding:9px 11px;border-radius:9px;border:0;background:transparent;color:var(--text);font:inherit;font-size:.86rem;font-weight:650;text-align:left;text-decoration:none;cursor:pointer}
.sal-acct-dropdown a:hover,.sal-acct-dropdown button:hover{background:rgba(255,255,255,0.08);color:var(--accent)}
.sal-acct-dropdown .is-danger{color:#fca5a5}
.sal-acct-dropdown .is-danger:hover{background:rgba(239,68,68,0.14);color:#fecaca}
.sal-acct-modal{position:fixed;inset:0;z-index:1300;background:rgba(6,8,18,0.82);backdrop-filter:blur(5px);display:grid;place-items:center;padding:18px}
.sal-acct-modal[hidden]{display:none !important}
.sal-acct-modal-card{width:min(460px,100%);background:#161a2e;border:1px solid rgba(255,255,255,0.16);border-radius:18px;padding:24px;box-shadow:0 24px 64px rgba(0,0,0,0.65);color:var(--text)}
.sal-acct-modal-head{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px}
.sal-acct-modal-head h2{margin:0;font-size:1.35rem;font-family:Georgia,serif}
.sal-acct-close{width:34px;height:34px;border-radius:9px;border:1px solid var(--line);background:rgba(255,255,255,0.06);color:var(--text);font-size:1rem;cursor:pointer;display:grid;place-items:center}
.sal-acct-form{display:grid;gap:12px}
.sal-acct-form[hidden]{display:none !important}
.sal-acct-form label{display:grid;gap:5px;font-size:.86rem;font-weight:700;color:var(--muted)}
.sal-acct-form input{width:100%;padding:10px 12px;border-radius:9px;border:1px solid rgba(255,255,255,0.2);background:#0d1020;color:var(--text);font:inherit}
.sal-acct-err{padding:10px 12px;border-radius:9px;background:rgba(239,68,68,0.16);border:1px solid rgba(239,68,68,0.45);color:#fecaca;font-size:.85rem;font-weight:650}
.sal-acct-sep{display:flex;align-items:center;gap:10px;color:var(--muted);font-size:.78rem;margin:4px 0}
.sal-acct-sep::before,.sal-acct-sep::after{content:"";flex:1;height:1px;background:rgba(255,255,255,0.14)}
.sal-acct-sal-btn{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;padding:10px 14px;border-radius:9px;background:#1e3a8a;color:#fff;text-decoration:none;font-weight:750;font-size:.9rem;border:1px solid #3b82f6}
.sal-acct-sal-btn:hover{background:#2563eb}
.sal-acct-page-card{max-width:560px;margin:28px auto;background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:24px}
"""


def build_header_account_html(db, artist_id: int, root: str, active_session: Optional[dict], current_url: str = "") -> str:
    enabled, show_sal = is_account_menu_enabled(db, artist_id)
    if not enabled:
        return ""
    base_acct = _account_base_path(db, artist_id, root)
    ret_q = urllib.parse.quote(current_url or (root or "/"), safe="")
    sal_login_url = _backend_sso_url(base_acct) if show_sal else ""

    if active_session:
        dname = active_session.get("display_name") or active_session.get("username") or "Konto"
        av_url = active_session.get("avatar_url") or ""
        if av_url:
            av_html = f'<img class="sal-acct-avatar" src="{html.escape(av_url, quote=True)}" alt="{html.escape(dname, quote=True)}">'
        else:
            av_html = f'<span class="sal-acct-avatar" aria-hidden="true">{html.escape(_initials(dname))}</span>'
        origin_note = ""
        if active_session.get("origin_artist_name"):
            origin_note = f'<span>Über: {html.escape(active_session["origin_artist_name"])}</span>'
        elif active_session.get("source") == "portal":
            origin_note = "<span>SAL Backend-Konto</span>"
        return (
            '<div class="sal-acct-wrap" data-sal-acct-wrap>'
            f'<button type="button" class="sal-acct-avatar-btn" data-sal-acct-toggle aria-expanded="false" aria-haspopup="menu">'
            f'{av_html}<span>{html.escape(dname)}</span><span aria-hidden="true">▾</span></button>'
            '<div class="sal-acct-dropdown" data-sal-acct-menu hidden role="menu">'
            f'<div class="sal-acct-drop-head"><strong>{html.escape(dname)}</strong>'
            f'<span>@{html.escape(active_session.get("username") or "")}</span>{origin_note}</div>'
            f'<a href="{html.escape(base_acct, quote=True)}" role="menuitem">👤 Mein Konto</a>'
            + (f'<a href="{html.escape(sal_login_url, quote=True)}" role="menuitem">🔐 SAL Login</a>' if sal_login_url else "")
            + f'<form method="post" action="{html.escape(base_acct, quote=True)}/logout" style="margin:0">'
            f'<input type="hidden" name="return_to" value="{html.escape(current_url or (root or "/"), quote=True)}">'
            '<button type="submit" class="is-danger" role="menuitem">🚪 Abmelden</button></form>'
            '</div></div>'
        )

    sal_btn = (
        f'<a class="sal-acct-btn" href="{html.escape(sal_login_url, quote=True)}" title="Mit SAL Backend anmelden">🔐 SAL Login</a>'
        if sal_login_url else ""
    )
    return (
        '<div class="sal-acct-wrap" data-sal-acct-wrap>'
        f'{sal_btn}'
        '<button type="button" class="sal-acct-btn" data-open-acct-modal="login" title="Anmelden">'
        '<span aria-hidden="true">🔑</span><span>Login</span></button>'
        '<button type="button" class="sal-acct-btn is-primary" data-open-acct-modal="register" title="Konto registrieren">'
        '<span aria-hidden="true">✨</span><span>Registrieren</span></button>'
        '</div>'
    )


def build_account_modal_html(db, artist_id: int, root: str, current_url: str = "") -> str:
    enabled, show_sal = is_account_menu_enabled(db, artist_id)
    if not enabled:
        return ""
    base_acct = _account_base_path(db, artist_id, root)
    ret_val = _account_base_path(db, artist_id, root)
    sal_block = ""
    if show_sal:
        sal_url = _backend_sso_url(ret_val)
        sal_block = (
            '<div class="sal-acct-sep">oder mit SAL Backend</div>'
            f'<a class="sal-acct-sal-btn" href="{html.escape(sal_url, quote=True)}">🔐 SAL Login (Backend)</a>'
        )
    return f"""
    <div class="sal-acct-modal" data-sal-acct-modal hidden role="dialog" aria-modal="true" aria-labelledby="sal-acct-modal-title">
      <div class="sal-acct-modal-card">
        <div class="sal-acct-modal-head">
          <h2 id="sal-acct-modal-title" data-acct-modal-heading>Login</h2>
          <button type="button" class="sal-acct-close" data-close-acct-modal aria-label="Schließen">✕</button>
        </div>
        <div class="sal-acct-err" data-acct-modal-err hidden></div>

        <form class="sal-acct-form" data-acct-login-form method="post" action="{html.escape(base_acct, quote=True)}/login">
          <input type="hidden" name="return_to" value="{html.escape(ret_val, quote=True)}">
          <label>Benutzername oder E-Mail
            <input name="login" required autocomplete="username" placeholder="Benutzername oder E-Mail">
          </label>
          <label>Passwort
            <input type="password" name="password" required autocomplete="current-password" placeholder="Passwort">
          </label>
          <button type="submit" class="button" style="justify-content:center">🔑 Anmelden</button>
          <p style="margin:4px 0 0;font-size:.82rem;color:var(--muted)">Noch kein Konto? <a href="#" data-switch-acct-mode="register" style="color:var(--accent);font-weight:700">Jetzt registrieren</a></p>
        </form>

        <form class="sal-acct-form" data-acct-register-form method="post" action="{html.escape(base_acct, quote=True)}/register" hidden>
          <input type="hidden" name="return_to" value="{html.escape(ret_val, quote=True)}">
          <label>Benutzername *
            <input name="username" required minlength="3" maxlength="40" pattern="[A-Za-z0-9._-]{{3,40}}" placeholder="z. B. alex_fan">
          </label>
          <label>Anzeigename (optional)
            <input name="display_name" maxlength="100" placeholder="Wie soll dein Name angezeigt werden?">
          </label>
          <label>E-Mail-Adresse *
            <input type="email" name="email" required maxlength="254" placeholder="name@beispiel.de">
          </label>
          <label>Passwort *
            <input type="password" name="password" required minlength="8" maxlength="256" placeholder="Mindestens 8 Zeichen">
          </label>
          <button type="submit" class="button" style="justify-content:center">✨ Konto erstellen</button>
          <p style="margin:4px 0 0;font-size:.82rem;color:var(--muted)">Schon ein Konto? <a href="#" data-switch-acct-mode="login" style="color:var(--accent);font-weight:700">Hier anmelden</a></p>
        </form>

        {sal_block}
      </div>
    </div>
    <script src="/artist-website/account-menu.js" defer></script>
    """


def _sync_account_to_backend_users(db, username: str, email: str, pw_hash: str, artist_name: str, site_slug: str, primary_domain: str) -> Optional[int]:
    """Legt den neuen Account auch im Backend (users-Tabelle) an und vermerkt die Herkunfts-Künstlerseite."""
    origin_label = primary_domain or (f"/@{site_slug}" if site_slug else "") or artist_name
    note_line = f"Künstlerseite: {artist_name} ({origin_label})"
    try:
        cols = {c["name"] for c in db.execute(text("PRAGMA table_info(users)")).fetchall()} if "sqlite" in str(db.get_bind().url) else {
            r[0] for r in db.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'users'")).fetchall()
        }
    except Exception:
        cols = set()

    try:
        existing = db.execute(
            text("SELECT id, department FROM users WHERE lower(username) = lower(:u) OR lower(COALESCE(email,'')) = lower(:e) LIMIT 1"),
            {"u": username, "e": email},
        ).fetchone()
        if existing:
            uid = int(existing[0])
            cur_dept = str(existing[1] or "")
            if note_line not in cur_dept and "department" in cols:
                new_dept = (cur_dept + " | " + note_line).strip(" |")[:250]
                db.execute(text("UPDATE users SET department = :d WHERE id = :id"), {"d": new_dept, "id": uid})
            return uid

        insert_cols = ["username", "password_hash", "role"]
        params = {"u": username, "pw": pw_hash, "role": "view"}
        if "email" in cols:
            insert_cols.append("email")
            params["em"] = email
        if "department" in cols:
            insert_cols.append("department")
            params["dp"] = note_line[:250]
        if "allowed_views" in cols:
            insert_cols.append("allowed_views")
            params["av"] = "cloud,help"
        if "allowed_groups" in cols:
            insert_cols.append("allowed_groups")
            params["ag"] = ""

        col_sql = ", ".join(insert_cols)
        val_sql = ", ".join(":" + (
            "u" if c == "username" else
            "pw" if c == "password_hash" else
            "role" if c == "role" else
            "em" if c == "email" else
            "dp" if c == "department" else
            "av" if c == "allowed_views" else "ag"
        ) for c in insert_cols)
        row = db.execute(text(f"INSERT INTO users ({col_sql}) VALUES ({val_sql}) RETURNING id"), params).fetchone()
        return int(row[0]) if row else None
    except Exception:
        safe_rollback(db)
        return None


def register_account_menu_routes(app, get_db, get_current_user, website_manager, workspace, render_public, Artist, ArtistWebsite):
    class _Ctx:
        def __init__(self):
            self._gen = get_db()
            self.db = next(self._gen)

        def close(self):
            try:
                self._gen.close()
            except Exception:
                pass

        def __getattr__(self, name):
            return getattr(self.db, name)

    db_init = _Ctx()
    try:
        ensure_account_tables(db_init)
    finally:
        db_init.close()

    @app.post("/api/artist-account-menu/{artist_id}/toggle")
    def api_acct_menu_toggle(artist_id: int, enabled: str = Form("0"), user=Depends(website_manager)):
        db = _Ctx()
        try:
            ensure_account_tables(db)
            want = enabled.strip().lower() in ("1", "true", "yes", "on")
            db.execute(
                text("""
                    INSERT INTO agency_artist_account_menu (artist_id, enabled, updated_at)
                    VALUES (:aid, :en, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()
                """),
                {"aid": int(artist_id), "en": want},
            )
            db.commit()
            return JSONResponse({"ok": True, "enabled": want})
        finally:
            db.close()

    @app.get("/agency/artists/{artist_id}/website/konto-menu")
    def acct_menu_backpanel(artist_id: int, request: Request, msg: str = "", user=Depends(website_manager)):
        db = _Ctx()
        try:
            ensure_account_tables(db)
            artist = db.get(Artist, artist_id)
            if not artist:
                raise HTTPException(404)
            row = db.execute(
                text("SELECT enabled, show_sal_login FROM agency_artist_account_menu WHERE artist_id = :aid"),
                {"aid": int(artist_id)},
            ).fetchone()
            enabled = bool(row[0]) if row else False
            show_sal = bool(row[1]) if row else True

            recent_users = db.execute(
                text(
                    "SELECT id, username, email, display_name, origin_site_slug, origin_domain, created_at "
                    "FROM agency_site_accounts WHERE origin_artist_id = :aid ORDER BY id DESC LIMIT 30"
                ),
                {"aid": int(artist_id)},
            ).fetchall()
            u_rows = "".join(
                f"<tr><td><strong>{html.escape(str(r[1]))}</strong></td><td>{html.escape(str(r[3] or '—'))}</td>"
                f"<td>{html.escape(str(r[2]))}</td><td><code>{html.escape(str(r[5] or ('/@' + str(r[4]))))}</code></td>"
                f"<td style='font-size:12px;color:#64748b'>{fmt_dt(r[6])}</td></tr>"
                for r in recent_users
            )

            body = f"""
            <p style="font-size:13.5px;color:#475569;margin-top:0;">
                Aktiviert rechts neben dem Website-Menü den Bereich <strong>Mein Konto</strong>:
                Ausgeloggt erscheinen <b>Login</b> und <b>Registrieren</b> (sowie optional <b>SAL Login</b> zum Backend).
                Eingeloggt erscheint ein <b>rundes Profilbild</b> mit Profilmenü. Neu registrierte Accounts werden automatisch auch im Backend angelegt und mit dieser Künstlerseite vermerkt.
            </p>
            <form method="post" action="/agency/artists/{artist_id}/website/konto-menu/save" style="display:flex;flex-direction:column;gap:12px;max-width:640px;margin-bottom:24px;">
                <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                    <input type="checkbox" name="enabled" value="1" {"checked" if enabled else ""} style="width:auto;">
                    Kontobereich oben rechts neben dem Menü aktivieren
                </label>
                <label style="display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:13px;cursor:pointer;">
                    <input type="checkbox" name="show_sal_login" value="1" {"checked" if show_sal else ""} style="width:auto;">
                    „SAL Login“ (Backend-Login) im Login-Dialog und Menü anzeigen
                </label>
                <div><button type="submit" class="btn-success">💾 Einstellungen speichern</button></div>
            </form>
            <h3>👥 Über diese Künstlerseite registrierte Accounts ({len(recent_users)})</h3>
            <div style="overflow-x:auto;">
                <table>
                    <thead><tr><th>Benutzername</th><th>Anzeigename</th><th>E-Mail</th><th>Herkunftsseite</th><th>Erstellt</th></tr></thead>
                    <tbody>{u_rows or '<tr><td colspan="5" style="text-align:center;color:#64748b;padding:16px;">Noch keine Registrierungen über diese Künstlerseite.</td></tr>'}</tbody>
                </table>
            </div>
            """
            p_user = get_current_user(request, db)
            return workspace(db.db, p_user, artist_id, "konto-menu", f"Konto-Menü · {artist.name}", body, msg)
        finally:
            db.close()

    @app.post("/agency/artists/{artist_id}/website/konto-menu/save")
    def acct_menu_save(artist_id: int, enabled: str = Form(""), show_sal_login: str = Form(""), user=Depends(website_manager)):
        db = _Ctx()
        try:
            ensure_account_tables(db)
            db.execute(
                text("""
                    INSERT INTO agency_artist_account_menu (artist_id, enabled, show_sal_login, updated_at)
                    VALUES (:aid, :en, :sal, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET
                        enabled = EXCLUDED.enabled,
                        show_sal_login = EXCLUDED.show_sal_login,
                        updated_at = NOW()
                """),
                {"aid": int(artist_id), "en": bool(enabled), "sal": bool(show_sal_login)},
            )
            db.commit()
            return RedirectResponse(f"/agency/artists/{artist_id}/website/konto-menu?msg=Einstellungen+gespeichert", status_code=303)
        finally:
            db.close()

    def _resolve_artist_for_slug(db, slug: str):
        row = db.execute(
            text(
                "SELECT a.id, a.name, w.slug, w.published, w.primary_domain "
                "FROM agency_artist_websites w JOIN agency_artists a ON a.id = w.artist_id "
                "WHERE lower(w.slug) = lower(:s) AND w.published = TRUE LIMIT 1"
            ),
            {"s": slug.strip()},
        ).fetchone()
        if not row:
            raise HTTPException(404)
        return {"id": int(row[0]), "name": str(row[1] or ""), "slug": str(row[2] or ""), "primary_domain": str(row[4] or "")}

    def _artist_slug_for_request(request: Request) -> str:
        """Löst Künstlerseiten auf, die über eine eigene Domain geöffnet werden.

        Auf einer Custom-Domain lautet die URL nicht /@slug/konto, deshalb
        benötigen die Konto-Formulare zusätzlich die kurzen /konto-Routen.
        """
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
        host = host.split(",", 1)[0].split(":", 1)[0].strip().lower()
        if not host:
            raise HTTPException(404)
        db = _Ctx()
        try:
            row = db.execute(
                text(
                    "SELECT w.slug FROM agency_artist_websites w "
                    "WHERE w.published = TRUE AND "
                    "(lower(w.primary_domain) = :host OR lower(w.alias_domains) LIKE :pattern) "
                    "LIMIT 1"
                ),
                {"host": host, "pattern": f"%{host}%"},
            ).fetchone()
            if not row or not row[0]:
                raise HTTPException(404)
            return str(row[0])
        finally:
            db.close()

    def _safe_redirect_target(raw_ret: str, fallback: str) -> str:
        t = (raw_ret or "").strip()
        if not t:
            return fallback
        if t.startswith("/") and not t.startswith("//"):
            return t
        try:
            p = urllib.parse.urlsplit(t)
            if p.scheme in ("http", "https") and p.netloc and "sal-sys.de" in p.netloc.lower():
                return t
        except Exception:
            pass
        return fallback

    def _do_register(db, art_info: dict, username: str, email: str, password: str, display_name: str, avatar_url: str):
        ensure_account_tables(db)
        u_clean = (username or "").strip()
        e_clean = (email or "").strip().lower()
        p_raw = password or ""
        d_clean = (display_name or "").strip()[:100] or u_clean
        av_clean = (avatar_url or "").strip()[:500]
        if av_clean and not av_clean.startswith(("/", "https://")):
            av_clean = ""
        if not USER_RE.fullmatch(u_clean):
            raise HTTPException(422, "Benutzername: 3–40 Zeichen (Buchstaben, Zahlen, ., _, -).")
        if not EMAIL_RE.fullmatch(e_clean):
            raise HTTPException(422, "Bitte eine gültige E-Mail-Adresse angeben.")
        if len(p_raw) < 8 or len(p_raw.encode("utf-8")) > 72:
            raise HTTPException(422, "Passwort muss mindestens 8 Zeichen lang sein.")
        dup = db.execute(
            text("SELECT id FROM agency_site_accounts WHERE lower(username) = lower(:u) OR lower(email) = lower(:e) LIMIT 1"),
            {"u": u_clean, "e": e_clean},
        ).fetchone()
        if dup:
            raise HTTPException(409, "Benutzername oder E-Mail ist bereits vergeben.")

        pw_hash = _hash_pw(p_raw)
        portal_uid = _sync_account_to_backend_users(
            db,
            username=u_clean,
            email=e_clean,
            pw_hash=pw_hash,
            artist_name=art_info["name"],
            site_slug=art_info["slug"],
            primary_domain=art_info["primary_domain"],
        )
        row = db.execute(
            text("""
                INSERT INTO agency_site_accounts
                (username, email, display_name, password_hash, avatar_url,
                 origin_artist_id, origin_artist_name, origin_site_slug, origin_domain, portal_user_id, active)
                VALUES (:u, :e, :d, :pw, :av, :aid, :aname, :slug, :dom, :puid, TRUE)
                RETURNING id, password_hash
            """),
            {
                "u": u_clean,
                "e": e_clean,
                "d": d_clean,
                "pw": pw_hash,
                "av": av_clean,
                "aid": art_info["id"],
                "aname": art_info["name"][:160],
                "slug": art_info["slug"][:120],
                "dom": art_info["primary_domain"][:253],
                "puid": portal_uid,
            },
        ).fetchone()
        db.commit()
        return int(row[0]), str(row[1])

    def _do_login(db, login_val: str, password: str) -> Optional[dict]:
        ensure_account_tables(db)
        ident = (login_val or "").strip()
        if not ident or not (password or ""):
            return None
        row = db.execute(
            text(
                "SELECT id, username, email, display_name, password_hash, avatar_url, "
                "origin_artist_id, origin_artist_name, origin_site_slug, origin_domain, portal_user_id "
                "FROM agency_site_accounts WHERE active = TRUE AND (lower(username) = lower(:i) OR lower(email) = lower(:i)) LIMIT 1"
            ),
            {"i": ident},
        ).fetchone()
        if not row or not _verify_pw(password, str(row[4] or "")):
            return None
        return {
            "id": int(row[0]),
            "username": str(row[1] or ""),
            "email": str(row[2] or ""),
            "display_name": str(row[3] or row[1] or ""),
            "password_hash": str(row[4] or ""),
            "avatar_url": str(row[5] or ""),
            "origin_artist_id": int(row[6] or 0),
            "origin_artist_name": str(row[7] or ""),
            "origin_site_slug": str(row[8] or ""),
            "origin_domain": str(row[9] or ""),
            "portal_user_id": int(row[10]) if row[10] else None,
        }

    def _wants_json(request: Request) -> bool:
        return "application/json" in (request.headers.get("accept") or "").lower()

    def _consume_sal_sso(db, token: str, art_info: dict) -> Optional[tuple[int, str]]:
        """Übernimmt einen kurzlebigen SAL-Backend-SSO-Token in den Website-Cookie."""
        if not token:
            return None
        try:
            claims = jwt.decode(token, _secret(), algorithms=["HS256"], audience="sal-artist-site",
                               issuer="sal-agency", options={"require": ["sub", "exp", "iat", "return_to"]})
            portal_uid = int(claims["sub"])
        except Exception:
            return None
        row = db.execute(text("SELECT id, username, email, display_name, profile_image FROM users WHERE id=:id LIMIT 1"), {"id": portal_uid}).fetchone()
        if not row:
            return None
        existing = db.execute(text("SELECT id, password_hash FROM agency_site_accounts WHERE portal_user_id=:uid OR lower(username)=lower(:u) LIMIT 1"), {"uid": portal_uid, "u": str(row[1] or "")}).fetchone()
        avatar = f"/profile-images/{urllib.parse.quote(str(row[4]))}" if row[4] else ""
        if existing:
            account_id, password_hash = int(existing[0]), str(existing[1] or "")
            db.execute(text("UPDATE agency_site_accounts SET portal_user_id=:uid,email=:e,display_name=:d,avatar_url=:av,origin_artist_id=:aid,origin_artist_name=:an,origin_site_slug=:slug,origin_domain=:dom WHERE id=:id"),
                       {"uid": portal_uid, "e": str(row[2] or ""), "d": str(row[3] or row[1] or ""), "av": avatar,
                        "aid": int(art_info["id"]), "an": art_info["name"][:160], "slug": art_info["slug"][:120], "dom": art_info["primary_domain"][:253], "id": account_id})
        else:
            inserted = db.execute(text("""INSERT INTO agency_site_accounts
                (username,email,display_name,password_hash,avatar_url,origin_artist_id,origin_artist_name,origin_site_slug,origin_domain,portal_user_id,active)
                VALUES (:u,:e,:d,'',:av,:aid,:an,:slug,:dom,:uid,TRUE) RETURNING id,password_hash"""),
                {"u": str(row[1] or f"sal_{portal_uid}"), "e": str(row[2] or f"sal-{portal_uid}@sal-sys.de"), "d": str(row[3] or row[1] or ""), "av": avatar,
                 "aid": int(art_info["id"]), "an": art_info["name"][:160], "slug": art_info["slug"][:120], "dom": art_info["primary_domain"][:253], "uid": portal_uid}).fetchone()
            if not inserted:
                return None
            account_id, password_hash = int(inserted[0]), str(inserted[1] or "")
        db.commit()
        return account_id, password_hash

    @app.post("/@{slug}/konto/register")
    def site_acct_register(
        slug: str,
        request: Request,
        username: str = Form(...),
        email: str = Form(...),
        password: str = Form(...),
        display_name: str = Form(""),
        avatar_url: str = Form(""),
        return_to: str = Form(""),
    ):
        db = _Ctx()
        try:
            art_info = _resolve_artist_for_slug(db, slug)
            root = public_root_for_request(request, art_info["slug"], art_info["primary_domain"])
            target = _safe_redirect_target(return_to, f"{root}/konto" if root else "/konto")
            try:
                aid, pw_hash = _do_register(db, art_info, username, email, password, display_name, avatar_url)
            except HTTPException as exc:
                if _wants_json(request):
                    return JSONResponse({"ok": False, "detail": exc.detail}, status_code=exc.status_code)
                sep = "&" if "?" in target else "?"
                return RedirectResponse(f"{target}{sep}err=" + urllib.parse.quote(str(exc.detail)), status_code=303)
            resp = JSONResponse({"ok": True, "redirect": target}) if _wants_json(request) else RedirectResponse(target, status_code=303)
            resp.set_cookie(COOKIE_NAME, _sign_session(aid, pw_hash), max_age=COOKIE_TTL, httponly=True, samesite="lax")
            return resp
        finally:
            db.close()

    @app.post("/@{slug}/konto/login")
    def site_acct_login(
        slug: str,
        request: Request,
        login: str = Form(...),
        password: str = Form(...),
        return_to: str = Form(""),
    ):
        db = _Ctx()
        try:
            art_info = _resolve_artist_for_slug(db, slug)
            root = public_root_for_request(request, art_info["slug"], art_info["primary_domain"])
            target = _safe_redirect_target(return_to, f"{root}/konto" if root else "/konto")
            acc = _do_login(db, login, password)
            if not acc:
                msg = "Benutzername/E-Mail oder Passwort ist falsch."
                if _wants_json(request):
                    return JSONResponse({"ok": False, "detail": msg}, status_code=401)
                sep = "&" if "?" in target else "?"
                return RedirectResponse(f"{target}{sep}err=" + urllib.parse.quote(msg), status_code=303)
            resp = JSONResponse({"ok": True, "redirect": target}) if _wants_json(request) else RedirectResponse(target, status_code=303)
            resp.set_cookie(COOKIE_NAME, _sign_session(acc["id"], acc["password_hash"]), max_age=COOKIE_TTL, httponly=True, samesite="lax")
            return resp
        finally:
            db.close()

    @app.post("/@{slug}/konto/logout")
    def site_acct_logout(slug: str, request: Request, return_to: str = Form("")):
        db = _Ctx()
        try:
            art_info = _resolve_artist_for_slug(db, slug)
            root = public_root_for_request(request, art_info["slug"], art_info["primary_domain"])
            target = _safe_redirect_target(return_to, root or "/")
            resp = RedirectResponse(target, status_code=303)
            resp.delete_cookie(COOKIE_NAME)
            return resp
        finally:
            db.close()

    # Custom-Domain-Alias: dort gibt es keinen /@slug/-Pfad.
    @app.post("/konto/register")
    def site_acct_register_custom(request: Request, username: str = Form(...), email: str = Form(...),
                                  password: str = Form(...), display_name: str = Form(""),
                                  avatar_url: str = Form(""), return_to: str = Form("")):
        return site_acct_register(_artist_slug_for_request(request), request, username, email, password,
                                  display_name, avatar_url, return_to)

    @app.post("/konto/login")
    def site_acct_login_custom(request: Request, login: str = Form(...), password: str = Form(...),
                               return_to: str = Form("")):
        return site_acct_login(_artist_slug_for_request(request), request, login, password, return_to)

    @app.post("/konto/logout")
    def site_acct_logout_custom(request: Request, return_to: str = Form("")):
        return site_acct_logout(_artist_slug_for_request(request), request, return_to)

    @app.get("/@{slug}/konto", response_class=HTMLResponse)
    def site_acct_page(slug: str, request: Request, err: str = "", saved: str = "", sal_sso: str = ""):
        from types import SimpleNamespace
        db = _Ctx()
        try:
            art_info = _resolve_artist_for_slug(db, slug)
            enabled, show_sal = is_account_menu_enabled(db, art_info["id"])
            if not enabled:
                raise HTTPException(404)
            root = public_root_for_request(request, art_info["slug"], art_info["primary_domain"])
            base_acct = f"{root}/konto" if root else "/konto"
            p_user = get_current_user(request, db)
            sso_cookie = _consume_sal_sso(db, sal_sso, art_info)
            sess = get_active_site_session(db, request, portal_user=p_user)
            if sso_cookie:
                sess = _verify_session(_sign_session(sso_cookie[0], sso_cookie[1]), db)

            err_box = f'<div class="sal-acct-err" style="margin-bottom:14px">{html.escape(err)}</div>' if err else ""
            ok_box = '<div class="np-ok">✅ Profil gespeichert!</div>' if saved == "1" else ""
            sal_url = _backend_sso_url(base_acct)
            sal_btn = f'<div class="sal-acct-sep">oder</div><a class="sal-acct-sal-btn" href="{html.escape(sal_url, quote=True)}">🔐 SAL Login (Backend)</a>' if show_sal else ""

            if not sess:
                content = f"""
                <section class="sal-acct-page-card">
                  <h1 style="margin:0 0 14px;font-size:2rem">Mein Konto</h1>
                  {err_box}
                  <h2 style="font-size:1.25rem;margin:0 0 10px">Anmelden</h2>
                  <form class="sal-acct-form" method="post" action="{html.escape(base_acct, quote=True)}/login">
                    <label>Benutzername oder E-Mail<input name="login" required></label>
                    <label>Passwort<input type="password" name="password" required></label>
                    <button type="submit" class="button">🔑 Anmelden</button>
                  </form>
                  <hr style="border:0;border-top:1px solid var(--line);margin:20px 0">
                  <h2 style="font-size:1.25rem;margin:0 0 10px">Neues Konto registrieren</h2>
                  <form class="sal-acct-form" method="post" action="{html.escape(base_acct, quote=True)}/register">
                    <label>Benutzername *<input name="username" required minlength="3" maxlength="40" pattern="[A-Za-z0-9._-]{{3,40}}"></label>
                    <label>Anzeigename<input name="display_name" maxlength="100"></label>
                    <label>E-Mail *<input type="email" name="email" required maxlength="254"></label>
                    <label>Passwort *<input type="password" name="password" required minlength="8" maxlength="256"></label>
                    <button type="submit" class="button">✨ Konto erstellen</button>
                  </form>
                  {sal_btn}
                </section>
                """
            else:
                dname = sess.get("display_name") or sess.get("username") or ""
                av_url = sess.get("avatar_url") or ""
                av_big = (
                    f'<img class="sal-acct-avatar" style="width:64px;height:64px;font-size:1.25rem" src="{html.escape(av_url, quote=True)}" alt="">'
                    if av_url else
                    f'<span class="sal-acct-avatar" style="width:64px;height:64px;font-size:1.25rem">{html.escape(_initials(dname))}</span>'
                )
                origin_badge = ""
                if sess.get("origin_artist_name"):
                    origin_badge = f'<p style="font-size:.85rem;color:var(--muted);margin:6px 0 0">Registriert über: <strong>{html.escape(sess["origin_artist_name"])}</strong></p>'
                elif sess.get("source") == "portal":
                    origin_badge = '<p style="font-size:.85rem;color:var(--muted);margin:6px 0 0">Eingeloggt mit <strong>SAL Backend-Konto</strong></p>'

                edit_form = ""
                if sess.get("source") == "site_account":
                    edit_form = f"""
                    <form class="sal-acct-form" method="post" action="{html.escape(base_acct, quote=True)}/profile" style="margin-top:16px">
                      <label>Anzeigename<input name="display_name" maxlength="100" value="{html.escape(dname, quote=True)}"></label>
                      <label>Profilbild-URL (optional)<input name="avatar_url" maxlength="500" value="{html.escape(av_url, quote=True)}" placeholder="https://... oder /uploads/..."></label>
                      <button type="submit" class="button">💾 Profil speichern</button>
                    </form>
                    """
                content = f"""
                <section class="sal-acct-page-card">
                  {ok_box}{err_box}
                  <div style="display:flex;align-items:center;gap:14px">
                    {av_big}
                    <div>
                      <h1 style="margin:0;font-size:1.75rem">{html.escape(dname)}</h1>
                      <div style="font-size:.88rem;color:var(--muted)">@{html.escape(sess.get("username") or "")}{(" · " + html.escape(sess["email"])) if sess.get("email") else ""}</div>
                      {origin_badge}
                    </div>
                  </div>
                  {edit_form}
                  <form method="post" action="{html.escape(base_acct, quote=True)}/logout" style="margin-top:18px">
                    <button type="submit" class="sal-acct-btn is-danger">🚪 Abmelden</button>
                  </form>
                </section>
                """

            artist_obj = SimpleNamespace(id=art_info["id"], name=art_info["name"])
            response = render_public(db.db, artist_obj, root, content, page="startseite", title=f"Mein Konto · {art_info['name']}")
            if sso_cookie:
                response.set_cookie(COOKIE_NAME, _sign_session(sso_cookie[0], sso_cookie[1]), max_age=COOKIE_TTL, httponly=True, samesite="lax")
            return response
        finally:
            db.close()

    @app.get("/konto", response_class=HTMLResponse)
    def site_acct_page_custom(request: Request, err: str = "", saved: str = "", sal_sso: str = ""):
        return site_acct_page(_artist_slug_for_request(request), request, err, saved, sal_sso)

    @app.post("/@{slug}/konto/profile")
    def site_acct_profile_save(
        slug: str,
        request: Request,
        display_name: str = Form(""),
        avatar_url: str = Form(""),
    ):
        db = _Ctx()
        try:
            art_info = _resolve_artist_for_slug(db, slug)
            root = public_root_for_request(request, art_info["slug"], art_info["primary_domain"])
            base_acct = f"{root}/konto" if root else "/konto"
            sess = get_active_site_session(db, request)
            if not sess or sess.get("source") != "site_account":
                return RedirectResponse(f"{base_acct}?err=" + urllib.parse.quote("Profilbearbeitung nur für Website-Accounts verfügbar."), status_code=303)
            d_clean = (display_name or "").strip()[:100] or sess["username"]
            av_clean = (avatar_url or "").strip()[:500]
            if av_clean and not av_clean.startswith(("/", "https://")):
                av_clean = ""
            db.execute(
                text("UPDATE agency_site_accounts SET display_name = :d, avatar_url = :av WHERE id = :id"),
                {"d": d_clean, "av": av_clean, "id": int(sess["id"])},
            )
            db.commit()
            return RedirectResponse(f"{base_acct}?saved=1", status_code=303)
        finally:
            db.close()

    @app.post("/konto/profile")
    def site_acct_profile_save_custom(request: Request, display_name: str = Form(""), avatar_url: str = Form("")):
        return site_acct_profile_save(_artist_slug_for_request(request), request, display_name, avatar_url)
