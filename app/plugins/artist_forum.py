"""SAL Agency Plugin: Künstler-Mini-Forum v2.0.0 — Kategorien -> Foren -> Themen -> Antworten."""
import html
import re
import urllib.parse
from typing import List, Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import text

PLUGIN_NAME = "Künstler-Mini-Forum (Website-Modul)"
PLUGIN_VERSION = "2.0.0"
PLUGIN_DESCRIPTION = (
    "Aktiviert pro Künstler in der Künstlerverwaltung (Website verwalten → Module) ein vollständiges Mini-Forum "
    "mit 3-stufiger Struktur (Kategorien → Foren → Themen → Antworten), AJAX-Verwaltung für Kategorien & Foren, "
    "Anpinnen, Sperren, optionaler Moderation und eigenem Menüpunkt auf der Künstler-Website."
)
PLUGIN_NAV = None
PLUGIN_ADMIN = None
PLUGIN_META = {
    "id": "artist_forum",
    "name": PLUGIN_NAME,
    "version": PLUGIN_VERSION,
    "author": "SAL Agency",
    "description": PLUGIN_DESCRIPTION,
    "nav_tab": None,
    "admin_sec": None,
    "route_prefixes": ("/api/artist-forum", "/agency/artist-forum"),
}

router = APIRouter()


def _safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def ensure_forum_tables(db) -> None:
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_forum_settings (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            require_approval BOOLEAN NOT NULL DEFAULT FALSE,
            intro_text TEXT NOT NULL DEFAULT 'Willkommen im Community-Forum! Tauscht euch aus, stellt Fragen und bleibt respektvoll.',
            updated_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_forum_categories (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            name VARCHAR(100) NOT NULL,
            description VARCHAR(240) NOT NULL DEFAULT '',
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (artist_id, name)
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_forum_boards (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            category_id INTEGER NOT NULL REFERENCES agency_forum_categories(id) ON DELETE CASCADE,
            name VARCHAR(100) NOT NULL,
            description VARCHAR(240) NOT NULL DEFAULT '',
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (category_id, name)
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_forum_threads (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            category_id INTEGER NULL,
            category_name VARCHAR(100) NOT NULL DEFAULT 'Allgemein',
            board_id INTEGER NULL,
            board_name VARCHAR(100) NOT NULL DEFAULT 'Allgemeines Forum',
            author_name VARCHAR(100) NOT NULL,
            is_artist BOOLEAN NOT NULL DEFAULT FALSE,
            title VARCHAR(180) NOT NULL,
            body TEXT NOT NULL,
            is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
            is_locked BOOLEAN NOT NULL DEFAULT FALSE,
            is_approved BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW(),
            last_activity_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_forum_posts (
            id SERIAL PRIMARY KEY,
            thread_id INTEGER NOT NULL REFERENCES agency_forum_threads(id) ON DELETE CASCADE,
            artist_id INTEGER NOT NULL,
            author_name VARCHAR(100) NOT NULL,
            is_artist BOOLEAN NOT NULL DEFAULT FALSE,
            body TEXT NOT NULL,
            is_approved BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW()
        );
    """))
    # Migration für bestehende v1.0.0-Installationen
    for sql_mig in (
        "ALTER TABLE agency_forum_threads ADD COLUMN IF NOT EXISTS board_id INTEGER NULL;",
        "ALTER TABLE agency_forum_threads ADD COLUMN IF NOT EXISTS board_name VARCHAR(100) NOT NULL DEFAULT 'Allgemeines Forum';",
    ):
        try:
            db.execute(text(sql_mig))
        except Exception:
            _safe_rollback(db)
    db.commit()


def _ensure_default_structure(db, artist_id: int) -> tuple[int, int]:
    """Stellt sicher, dass mindestens eine Standard-Kategorie ('Allgemein') und ein Standard-Forum existieren."""
    ensure_forum_tables(db)
    crow = db.execute(
        text("SELECT id FROM agency_forum_categories WHERE artist_id = :aid AND lower(name) = 'allgemein' LIMIT 1"),
        {"aid": artist_id},
    ).fetchone()
    if not crow:
        db.execute(
            text(
                "INSERT INTO agency_forum_categories (artist_id, name, description, is_default) "
                "VALUES (:aid, 'Allgemein', 'Allgemeine Foren der Community', TRUE) "
                "ON CONFLICT (artist_id, name) DO NOTHING"
            ),
            {"aid": artist_id},
        )
        db.commit()
        crow = db.execute(
            text("SELECT id FROM agency_forum_categories WHERE artist_id = :aid AND lower(name) = 'allgemein' LIMIT 1"),
            {"aid": artist_id},
        ).fetchone()
    cat_id = int(crow[0]) if crow else 0

    brow = db.execute(
        text("SELECT id FROM agency_forum_boards WHERE artist_id = :aid AND category_id = :cid AND is_default = TRUE LIMIT 1"),
        {"aid": artist_id, "cid": cat_id},
    ).fetchone()
    if not brow and cat_id:
        db.execute(
            text(
                "INSERT INTO agency_forum_boards (artist_id, category_id, name, description, is_default) "
                "VALUES (:aid, :cid, 'Allgemeines Forum', 'Offener Austausch, Fragen und Neuigkeiten', TRUE) "
                "ON CONFLICT (category_id, name) DO NOTHING"
            ),
            {"aid": artist_id, "cid": cat_id},
        )
        db.commit()
        brow = db.execute(
            text("SELECT id FROM agency_forum_boards WHERE artist_id = :aid AND category_id = :cid LIMIT 1"),
            {"aid": artist_id, "cid": cat_id},
        ).fetchone()
    board_id = int(brow[0]) if brow else 0

    # Ältere Themen ohne board_id automatisch dem Standard-Forum zuordnen
    if board_id:
        db.execute(
            text(
                "UPDATE agency_forum_threads SET board_id = :bid, board_name = 'Allgemeines Forum' "
                "WHERE artist_id = :aid AND board_id IS NULL"
            ),
            {"bid": board_id, "aid": artist_id},
        )
        db.commit()
    return cat_id, board_id


def _get_settings(db, artist_id: int) -> dict:
    ensure_forum_tables(db)
    _ensure_default_structure(db, artist_id)
    row = db.execute(
        text("SELECT enabled, require_approval, intro_text FROM agency_forum_settings WHERE artist_id = :aid"),
        {"aid": artist_id},
    ).fetchone()
    if not row:
        return {
            "enabled": False,
            "require_approval": False,
            "intro_text": "Willkommen im Community-Forum! Tauscht euch aus, stellt Fragen und bleibt respektvoll.",
        }
    return {
        "enabled": bool(row[0]),
        "require_approval": bool(row[1]),
        "intro_text": str(row[2] or ""),
    }


def _get_structure(db, artist_id: int) -> List[dict]:
    """Liefert Kategorien inkl. ihrer untergeordneten Foren (Boards)."""
    _ensure_default_structure(db, artist_id)
    crows = db.execute(
        text(
            "SELECT id, name, description, is_default FROM agency_forum_categories "
            "WHERE artist_id = :aid ORDER BY is_default DESC, id ASC"
        ),
        {"aid": artist_id},
    ).fetchall()
    brows = db.execute(
        text(
            "SELECT id, category_id, name, description, is_default FROM agency_forum_boards "
            "WHERE artist_id = :aid ORDER BY is_default DESC, id ASC"
        ),
        {"aid": artist_id},
    ).fetchall()
    by_cat: dict[int, List[dict]] = {}
    for b in brows:
        by_cat.setdefault(int(b[1]), []).append({
            "id": int(b[0]),
            "category_id": int(b[1]),
            "name": str(b[2]),
            "description": str(b[3] or ""),
            "is_default": bool(b[4]),
        })
    result = []
    for c in crows:
        cid = int(c[0])
        result.append({
            "id": cid,
            "name": str(c[1]),
            "description": str(c[2] or ""),
            "is_default": bool(c[3]),
            "boards": by_cat.get(cid, []),
        })
    return result


def _user_can_manage_artist(db, user, artist_id: int) -> bool:
    if not user:
        return False
    if getattr(user, "role", "") == "admin":
        return True
    try:
        row = db.execute(
            text("SELECT 1 FROM agency_artist_managers WHERE user_id = :uid AND artist_id = :aid LIMIT 1"),
            {"uid": int(user.id), "aid": int(artist_id)},
        ).fetchone()
        return bool(row)
    except Exception:
        _safe_rollback(db)
        return False


def _get_artist_by_id(db, artist_id: int) -> Optional[dict]:
    try:
        row = db.execute(
            text(
                "SELECT a.id, a.name, w.slug, w.published, w.primary_domain "
                "FROM agency_artists a "
                "LEFT JOIN agency_artist_websites w ON w.artist_id = a.id "
                "WHERE a.id = :aid LIMIT 1"
            ),
            {"aid": int(artist_id)},
        ).fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "name": str(row[1] or f"Künstler #{row[0]}"),
            "slug": str(row[2] or ""),
            "published": bool(row[3]),
            "primary_domain": str(row[4] or ""),
        }
    except Exception:
        _safe_rollback(db)
        return None


def _get_artist_by_slug(db, slug: str) -> Optional[dict]:
    try:
        row = db.execute(
            text(
                "SELECT a.id, a.name, w.slug, w.published, w.primary_domain "
                "FROM agency_artist_websites w "
                "JOIN agency_artists a ON a.id = w.artist_id "
                "WHERE lower(w.slug) = lower(:slug) AND w.published = TRUE LIMIT 1"
            ),
            {"slug": slug.strip()},
        ).fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "name": str(row[1] or ""),
            "slug": str(row[2] or ""),
            "published": bool(row[3]),
            "primary_domain": str(row[4] or ""),
        }
    except Exception:
        _safe_rollback(db)
        return None


def _public_root(request: Request, slug: str) -> str:
    if request.scope.get("sal_custom_domain"):
        return ""
    return f"/@{slug}"


def _fmt_dt(val) -> str:
    if hasattr(val, "strftime"):
        return val.strftime("%d.%m.%Y %H:%M")
    return str(val or "")


def _build_board_optgroup_html(structure: List[dict]) -> str:
    parts = []
    for cat in structure:
        if not cat["boards"]:
            continue
        opts = "".join(
            f'<option value="{b["id"]}" {"selected" if b["is_default"] else ""}>{html.escape(b["name"])}</option>'
            for b in cat["boards"]
        )
        parts.append(f'<optgroup label="{html.escape(cat["name"], quote=True)}">{opts}</optgroup>')
    return "".join(parts)


def _render_website_sidebar(artist: dict, enabled: bool) -> str:
    aid = artist["id"]
    path = f"/agency/artists/{aid}/website"
    site_open = f"https://{artist['primary_domain']}" if artist.get("primary_domain") else (f"/@{artist['slug']}" if artist.get("slug") else "")
    pub_link = (
        f'<hr style="border:0;border-top:1px solid #334155;margin:8px 0">'
        f'<a href="{html.escape(site_open, quote=True)}" target="_blank" rel="noopener noreferrer">Website öffnen ↗</a>'
        if site_open and artist.get("published") else ""
    )
    return f"""
    <nav class="admin-subnav" aria-label="Website und Shop verwalten">
        <a href="/agency/artists/{aid}/releases" style="background:#1e3a8a;color:#fff;font-weight:700;margin-bottom:8px">← Zurück zur Künstlerverwaltung</a>
        <div class="admin-menu-title">Website verwalten</div>
        <a href="{path}">Website &amp; Kontakt</a>
        <a href="{path}/mail">Mail-Server</a>
        <a href="{path}/module">Module</a>
        <a href="{path}/menue">Menü verwalten</a>
        <a href="{path}/seiten/startseite">Startseite</a>
        <a href="{path}/seiten/geschichte">Meine Geschichte</a>
        <a href="{path}/seiten/musik">Musik</a>
        <a href="{path}/seiten/videos">Videos</a>
        <a href="{path}/fotos">Fotos / Galerie</a>
        <a href="/agency/website-news?artist_id={aid}">Website-News</a>
        <a href="{path}/forum" class="active" aria-current="page">Forum</a>
        <hr style="border:0;border-top:1px solid #334155;margin:8px 0">
        <div class="admin-menu-title">Künstler-Shop</div>
        <a href="/agency/artists/{aid}/shop">Shop-Einstellungen</a>
        <a href="/agency/artists/{aid}/shop?section=products">Artikel</a>
        <a href="/agency/artists/{aid}/shop?section=categories">Kategorien</a>
        <a href="/agency/artists/{aid}/shop?section=orders">Bestellungen</a>
        {pub_link}
    </nav>
    """


def _render_artist_forum_backpanel(artist: dict, db, msg: str = "") -> str:
    aid = artist["id"]
    aname = artist["name"]
    settings = _get_settings(db, aid)
    structure = _get_structure(db, aid)

    threads = db.execute(
        text("""
            SELECT t.id, t.category_name, t.board_name, t.author_name, t.is_artist, t.title, t.body,
                   t.is_pinned, t.is_locked, t.is_approved, t.created_at, t.last_activity_at,
                   (SELECT COUNT(*) FROM agency_forum_posts p WHERE p.thread_id = t.id) AS reply_count
            FROM agency_forum_threads t
            WHERE t.artist_id = :aid
            ORDER BY t.is_pinned DESC, t.last_activity_at DESC, t.id DESC
            LIMIT 120
        """),
        {"aid": aid},
    ).fetchall()

    pending_posts = db.execute(
        text("""
            SELECT p.id, p.thread_id, t.title, p.author_name, p.body, p.created_at
            FROM agency_forum_posts p
            JOIN agency_forum_threads t ON t.id = p.thread_id
            WHERE p.artist_id = :aid AND p.is_approved = FALSE
            ORDER BY p.id DESC LIMIT 50
        """),
        {"aid": aid},
    ).fetchall()

    board_opts = _build_board_optgroup_html(structure)
    public_url = (
        f"https://{artist['primary_domain']}/forum"
        if artist.get("primary_domain")
        else (f"/@{artist['slug']}/forum" if artist.get("slug") else "")
    )
    public_btn = (
        f'<a href="{html.escape(public_url, quote=True)}" target="_blank" rel="noopener" class="btn btn-secondary" style="padding:6px 12px;font-size:12px;">🌐 Forum auf Website öffnen ↗</a>'
        if public_url else ""
    )
    status_badge = (
        '<span class="badge bg-green">🟢 Auf Website aktiv</span>'
        if settings["enabled"]
        else '<span class="badge bg-slate">⚪ Aktuell deaktiviert</span>'
    )
    alert_html = f'<div class="alert">✅ {html.escape(msg)}</div>' if msg else ""

    pending_threads = [t for t in threads if not bool(t[9])]
    approved_threads = [t for t in threads if bool(t[9])]

    def _render_thread_card(t) -> str:
        tid, cat_name, board_name, author, is_art, title, body, pinned, locked, approved, created, last_act, rcnt = t
        badges = [f'<span class="badge bg-cyan">📁 {html.escape(str(cat_name))} → {html.escape(str(board_name))}</span>']
        if pinned:
            badges.append('<span class="badge bg-purple">📌 Angepinnt</span>')
        if locked:
            badges.append('<span class="badge bg-slate">🔒 Gesperrt</span>')
        if is_art:
            badges.append('<span class="badge bg-blue">🎤 Künstler</span>')
        if not approved:
            badges.append('<span class="badge bg-amber">⏳ Wartet auf Freigabe</span>')

        posts = db.execute(
            text(
                "SELECT id, author_name, is_artist, body, is_approved, created_at "
                "FROM agency_forum_posts WHERE thread_id = :tid ORDER BY id ASC LIMIT 50"
            ),
            {"tid": tid},
        ).fetchall()

        replies_html = ""
        for p in posts:
            pid, pauth, pis_art, pbody, papp, pcr = p
            p_badge = '<span class="badge bg-blue">🎤 Künstler</span>' if pis_art else ''
            p_app_badge = '' if papp else '<span class="badge bg-amber">⏳ Offen</span>'
            approve_btn = (
                f'<form method="post" action="/agency/artists/{aid}/website/forum/post-action" style="display:inline;margin:0;">'
                f'<input type="hidden" name="post_id" value="{pid}"><input type="hidden" name="action" value="approve">'
                '<button type="submit" class="btn-success" style="padding:3px 8px;font-size:11px;">✓ Freigeben</button></form>'
                if not papp else ""
            )
            replies_html += f"""
            <div style="background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:9px 11px;margin-top:6px;">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px;font-size:12px;">
                    <span><strong>{html.escape(str(pauth))}</strong> {p_badge} {p_app_badge}</span>
                    <span style="color:#64748b;">{_fmt_dt(pcr)}
                        {approve_btn}
                        <form method="post" action="/agency/artists/{aid}/website/forum/post-action" style="display:inline;margin:0;" onsubmit="return confirm('Antwort löschen?');">
                            <input type="hidden" name="post_id" value="{pid}"><input type="hidden" name="action" value="delete">
                            <button type="submit" class="btn-danger" style="padding:2px 7px;font-size:11px;">🗑</button>
                        </form>
                    </span>
                </div>
                <div style="white-space:pre-wrap;font-size:13px;">{html.escape(str(pbody))}</div>
            </div>
            """

        t_link = f"{public_url}/thema/{tid}" if public_url else ""
        view_btn = f'<a href="{html.escape(t_link, quote=True)}" target="_blank" class="btn btn-secondary" style="padding:4px 9px;font-size:11.5px;">Ansehen ↗</a>' if t_link else ""
        approve_t_btn = (
            f'<form method="post" action="/agency/artists/{aid}/website/forum/thread-action" style="margin:0;">'
            f'<input type="hidden" name="thread_id" value="{tid}"><input type="hidden" name="action" value="approve">'
            '<button type="submit" class="btn-success" style="padding:4px 9px;font-size:11.5px;">✓ Freigeben</button></form>'
            if not approved else ""
        )

        return f"""
        <details style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;margin-bottom:10px;overflow:hidden;">
            <summary style="list-style:none;cursor:pointer;padding:12px 14px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;background:#fff;">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0;flex:1;">
                    <span>▸</span>
                    <strong style="font-size:14px;">{html.escape(str(title))}</strong>
                    {"".join(badges)}
                </div>
                <div style="font-size:11.5px;color:#64748b;display:flex;gap:10px;align-items:center;">
                    <span>von <b>{html.escape(str(author))}</b></span>
                    <span>💬 {int(rcnt)}</span>
                    <span>{_fmt_dt(last_act)}</span>
                </div>
            </summary>
            <div style="padding:14px;border-top:1px solid #e2e8f0;">
                <div style="background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:10px 12px;margin-bottom:10px;white-space:pre-wrap;font-size:13.5px;">{html.escape(str(body))}</div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px;">
                    {view_btn}
                    <form method="post" action="/agency/artists/{aid}/website/forum/thread-action" style="margin:0;">
                        <input type="hidden" name="thread_id" value="{tid}"><input type="hidden" name="action" value="toggle_pin">
                        <button type="submit" class="btn-secondary" style="padding:4px 9px;font-size:11.5px;">{"📌 Lösen" if pinned else "📌 Anpinnen"}</button>
                    </form>
                    <form method="post" action="/agency/artists/{aid}/website/forum/thread-action" style="margin:0;">
                        <input type="hidden" name="thread_id" value="{tid}"><input type="hidden" name="action" value="toggle_lock">
                        <button type="submit" class="btn-secondary" style="padding:4px 9px;font-size:11.5px;">{"🔓 Entsperren" if locked else "🔒 Sperren"}</button>
                    </form>
                    {approve_t_btn}
                    <form method="post" action="/agency/artists/{aid}/website/forum/thread-action" style="margin:0;" onsubmit="return confirm('Thema inkl. aller Antworten löschen?');">
                        <input type="hidden" name="thread_id" value="{tid}"><input type="hidden" name="action" value="delete">
                        <button type="submit" class="btn-danger" style="padding:4px 9px;font-size:11.5px;">🗑 Thema löschen</button>
                    </form>
                </div>
                {f'<div style="margin-bottom:12px;"><strong style="font-size:12.5px;">Antworten ({len(posts)}):</strong>{replies_html}</div>' if replies_html else ''}
                <form method="post" action="/agency/artists/{aid}/website/forum/reply" style="display:flex;flex-direction:column;gap:8px;margin:0;">
                    <input type="hidden" name="thread_id" value="{tid}">
                    <textarea name="body" rows="2" required placeholder="Offizielle Antwort als {html.escape(aname)} schreiben …"></textarea>
                    <div><button type="submit" class="btn-success" style="padding:6px 12px;font-size:12px;">🎤 Als {html.escape(aname)} antworten</button></div>
                </form>
            </div>
        </details>
        """

    approved_html = "".join(_render_thread_card(t) for t in approved_threads) or '<div style="color:#64748b;padding:20px;text-align:center;background:#f8fafc;border-radius:8px;">Noch keine Themen im Forum.</div>'
    pending_t_html = "".join(_render_thread_card(t) for t in pending_threads)
    pending_p_html = "".join(
        f"""<div style="background:#fffbeb;border:1px solid #fde68a;border-radius:8px;padding:10px 12px;margin-bottom:8px;">
            <div style="display:flex;justify-content:space-between;gap:8px;font-size:12px;margin-bottom:4px;">
                <span>Antwort von <strong>{html.escape(str(p[3]))}</strong> in <em>{html.escape(str(p[2]))}</em></span>
                <span>{_fmt_dt(p[5])}</span>
            </div>
            <div style="white-space:pre-wrap;font-size:13px;margin-bottom:8px;">{html.escape(str(p[4]))}</div>
            <div style="display:flex;gap:6px;">
                <form method="post" action="/agency/artists/{aid}/website/forum/post-action" style="margin:0;">
                    <input type="hidden" name="post_id" value="{p[0]}"><input type="hidden" name="action" value="approve">
                    <button type="submit" class="btn-success" style="padding:4px 10px;font-size:11.5px;">✓ Freigeben</button>
                </form>
                <form method="post" action="/agency/artists/{aid}/website/forum/post-action" style="margin:0;">
                    <input type="hidden" name="post_id" value="{p[0]}"><input type="hidden" name="action" value="delete">
                    <button type="submit" class="btn-danger" style="padding:4px 10px;font-size:11.5px;">🗑 Löschen</button>
                </form>
            </div>
        </div>"""
        for p in pending_posts
    )
    pending_total = len(pending_threads) + len(pending_posts)
    pending_combined = (pending_t_html + pending_p_html) or '<div style="color:#64748b;padding:20px;text-align:center;background:#f8fafc;border-radius:8px;">Keine ausstehenden Freigaben.</div>'

    sidebar = _render_website_sidebar(artist, settings["enabled"])
    return f"""
    {alert_html}
    <div class="admin-workspace">
        {sidebar}
        <div>
            <div class="card">
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
                    <div>
                        <h2 style="margin:0;">💬 Mini-Forum · {html.escape(aname)}</h2>
                        <div style="margin-top:6px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                            {status_badge}
                            {public_btn}
                        </div>
                    </div>
                    <button type="button" class="btn-cyan" id="af-open-struct-btn">🗂️ Kategorien &amp; Foren verwalten (AJAX)</button>
                </div>

                <form method="post" action="/agency/artists/{aid}/website/forum/settings" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;display:flex;flex-direction:column;gap:10px;margin-bottom:18px;">
                    <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                        <input type="checkbox" name="enabled" value="1" {"checked" if settings["enabled"] else ""} style="width:auto;">
                        Mini-Forum auf der Künstler-Website aktivieren (erscheint als eigener Menüpunkt)
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:13px;cursor:pointer;">
                        <input type="checkbox" name="require_approval" value="1" {"checked" if settings["require_approval"] else ""} style="width:auto;">
                        Moderation: Neue Themen &amp; Antworten von Besuchern erst nach Freigabe anzeigen
                    </label>
                    <label style="font-size:12px;font-weight:700;">Begrüßungstext im Forum:
                        <input name="intro_text" value="{html.escape(settings['intro_text'], quote=True)}" style="width:100%;margin-top:4px;">
                    </label>
                    <div><button type="submit" class="btn-success">💾 Einstellungen speichern</button></div>
                </form>

                <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:10px;padding:14px;margin-bottom:20px;">
                    <h3 style="margin:0 0 8px 0;color:#166534;">➕ Neues offizielles Thema erstellen (als {html.escape(aname)})</h3>
                    <form method="post" action="/agency/artists/{aid}/website/forum/create-thread" style="display:flex;flex-direction:column;gap:10px;margin:0;">
                        <div style="display:grid;grid-template-columns:1fr 240px;gap:10px;">
                            <label style="font-size:12px;font-weight:700;">Themen-Titel *
                                <input name="title" required maxlength="180" placeholder="z. B. Willkommen im neuen Community-Forum!" style="width:100%;margin-top:4px;">
                            </label>
                            <label style="font-size:12px;font-weight:700;">Forum (Kategorie → Forum)
                                <select name="board_id" data-af-board-select style="width:100%;margin-top:4px;">{board_opts}</select>
                            </label>
                        </div>
                        <label style="font-size:12px;font-weight:700;">Beitrag *
                            <textarea name="body" rows="3" required placeholder="Schreibe deinen ersten Beitrag …"></textarea>
                        </label>
                        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
                            <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:700;cursor:pointer;">
                                <input type="checkbox" name="is_pinned" value="1" style="width:auto;">
                                📌 Thema oben anpinnen
                            </label>
                            <button type="submit" class="btn-success">＋ Thema veröffentlichen</button>
                        </div>
                    </form>
                </div>

                <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;border-bottom:1px solid #e2e8f0;padding-bottom:10px;">
                    <button type="button" class="btn" data-af-tab-btn="active" style="background:#2563eb;color:#fff;">
                        💬 Aktive Themen ({len(approved_threads)})
                    </button>
                    <button type="button" class="btn btn-secondary" data-af-tab-btn="pending">
                        ⏳ Zur Freigabe ({pending_total})
                    </button>
                </div>

                <div data-af-tab-pane="active">{approved_html}</div>
                <div data-af-tab-pane="pending" style="display:none;">{pending_combined}</div>
            </div>
        </div>
    </div>

    <dialog id="af-struct-modal" style="width:min(640px,95vw);max-height:88vh;padding:0;border-radius:12px;border:1px solid #cbd5e1;box-shadow:0 20px 50px rgba(15,23,42,.35);overflow:hidden;">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;background:#0f172a;color:#fff;font-weight:700;">
            <span>🗂️ Kategorien &amp; Foren verwalten (Kategorie → Forum → Themen)</span>
            <button type="button" id="af-struct-close" style="background:transparent;border:1px solid #475569;color:#fff;padding:3px 9px;">✕</button>
        </div>
        <div style="padding:16px;overflow-y:auto;max-height:calc(88vh - 54px);">
            <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px;margin-bottom:14px;">
                <strong style="font-size:13px;display:block;margin-bottom:8px;">1. Neue Kategorie anlegen</strong>
                <form id="af-add-cat-form" style="display:flex;gap:8px;flex-wrap:wrap;">
                    <input type="text" id="af-new-cat-name" placeholder="z. B. Musik & Releases" maxlength="100" required style="flex:1;min-width:180px;">
                    <input type="text" id="af-new-cat-desc" placeholder="Beschreibung (optional)" maxlength="240" style="flex:1;min-width:180px;">
                    <button type="submit" class="btn-success">＋ Kategorie</button>
                </form>
            </div>

            <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:10px;padding:12px;margin-bottom:14px;">
                <strong style="font-size:13px;display:block;margin-bottom:8px;color:#166534;">2. Neues Forum (Unterforum) in einer Kategorie anlegen</strong>
                <form id="af-add-board-form" style="display:grid;grid-template-columns:180px 1fr;gap:8px;">
                    <select id="af-board-cat-sel" required></select>
                    <input type="text" id="af-new-board-name" placeholder="Name des Forums (z. B. Song-Wünsche)" maxlength="100" required>
                    <input type="text" id="af-new-board-desc" placeholder="Kurze Beschreibung des Forums (optional)" maxlength="240" style="grid-column:1 / -1;">
                    <div style="grid-column:1 / -1;"><button type="submit" class="btn-success">＋ Forum anlegen</button></div>
                </form>
            </div>

            <div id="af-struct-msg" style="font-size:12px;font-weight:700;margin-bottom:8px;color:#15803d;"></div>
            <div id="af-struct-list" style="display:flex;flex-direction:column;gap:10px;">Lade Struktur …</div>
        </div>
    </dialog>

    <script>
    (() => {{
        const artistId = {aid};
        const tabBtns = document.querySelectorAll('[data-af-tab-btn]');
        const tabPanes = document.querySelectorAll('[data-af-tab-pane]');
        function switchTab(name) {{
            tabPanes.forEach(p => {{ p.style.display = p.dataset.afTabPane === name ? '' : 'none'; }});
            tabBtns.forEach(b => {{ b.style.background = b.dataset.afTabBtn === name ? '#2563eb' : '#475569'; }});
        }}
        tabBtns.forEach(b => b.addEventListener('click', () => switchTab(b.dataset.afTabBtn)));

        const dlg = document.getElementById('af-struct-modal');
        const listEl = document.getElementById('af-struct-list');
        const msgEl = document.getElementById('af-struct-msg');
        const catSel = document.getElementById('af-board-cat-sel');

        function esc(s) {{
            return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
        }}

        function syncBoardSelects(structure) {{
            const htmlOpts = structure.filter(c => c.boards && c.boards.length).map(c =>
                `<optgroup label="${{esc(c.name)}}">` +
                c.boards.map(b => `<option value="${{b.id}}">${{esc(b.name)}}</option>`).join('') +
                `</optgroup>`
            ).join('');
            document.querySelectorAll('select[data-af-board-select]').forEach(sel => {{
                const cur = sel.value;
                sel.innerHTML = htmlOpts;
                if (cur) sel.value = cur;
            }});
            if (catSel) {{
                const curC = catSel.value;
                catSel.innerHTML = structure.map(c => `<option value="${{c.id}}">${{esc(c.name)}}</option>`).join('');
                if (curC && structure.some(c => String(c.id) === String(curC))) catSel.value = curC;
            }}
        }}

        async function loadStructure() {{
            const r = await fetch(`/api/artist-forum/${{artistId}}/structure`, {{ cache: 'no-store' }});
            if (!r.ok) return;
            const d = await r.json();
            const structure = d.structure || [];
            syncBoardSelects(structure);

            listEl.innerHTML = structure.map(c => `
                <div style="border:1px solid #cbd5e1;border-radius:10px;overflow:hidden;background:#fff;">
                    <div style="display:flex;justify-content:space-between;align-items:center;padding:9px 12px;background:#f1f5f9;border-bottom:1px solid #e2e8f0;">
                        <div>
                            <strong>📁 ${{esc(c.name)}}</strong> ${{c.is_default ? '<small style="color:#64748b;">(Standard)</small>' : ''}}
                            ${{c.description ? `<div style="font-size:11.5px;color:#64748b;">${{esc(c.description)}}</div>` : ''}}
                        </div>
                        ${{c.is_default ? '' : `<button type="button" class="btn-danger" data-del-cat="${{c.id}}" style="padding:3px 8px;font-size:11px;">🗑 Kategorie</button>`}}
                    </div>
                    <div style="padding:8px 12px;display:flex;flex-direction:column;gap:6px;">
                        ${{(c.boards || []).length ? c.boards.map(b => `
                            <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 10px;border:1px solid #e2e8f0;border-radius:8px;background:#f8fafc;">
                                <div>
                                    <span>↳ <strong>💬 ${{esc(b.name)}}</strong> ${{b.is_default ? '<small style="color:#64748b;">(Standard)</small>' : ''}}</span>
                                    ${{b.description ? `<div style="font-size:11px;color:#64748b;margin-left:14px;">${{esc(b.description)}}</div>` : ''}}
                                </div>
                                ${{b.is_default ? '' : `<button type="button" class="btn-danger" data-del-board="${{b.id}}" style="padding:2px 7px;font-size:11px;">🗑</button>`}}
                            </div>
                        `).join('') : '<div style="font-size:12px;color:#94a3b8;">Noch kein Forum in dieser Kategorie.</div>'}}
                    </div>
                </div>
            `).join('');

            listEl.querySelectorAll('[data-del-cat]').forEach(btn => {{
                btn.addEventListener('click', async () => {{
                    if (!confirm('Kategorie und darin liegende Foren entfernen? (Themen wandern ins Standard-Forum)')) return;
                    const fd = new FormData();
                    fd.append('category_id', btn.dataset.delCat);
                    const res = await fetch(`/api/artist-forum/${{artistId}}/categories/delete`, {{ method: 'POST', body: fd }});
                    if (res.ok) {{ msgEl.textContent = 'Kategorie entfernt.'; await loadStructure(); }}
                }});
            }});
            listEl.querySelectorAll('[data-del-board]').forEach(btn => {{
                btn.addEventListener('click', async () => {{
                    if (!confirm('Forum entfernen? (Themen wandern ins Standard-Forum)')) return;
                    const fd = new FormData();
                    fd.append('board_id', btn.dataset.delBoard);
                    const res = await fetch(`/api/artist-forum/${{artistId}}/boards/delete`, {{ method: 'POST', body: fd }});
                    if (res.ok) {{ msgEl.textContent = 'Forum entfernt.'; await loadStructure(); }}
                }});
            }});
        }}

        document.getElementById('af-open-struct-btn')?.addEventListener('click', () => {{
            msgEl.textContent = '';
            dlg.showModal();
            loadStructure();
        }});
        document.getElementById('af-struct-close')?.addEventListener('click', () => dlg.close());
        dlg?.addEventListener('click', ev => {{ if (ev.target === dlg) dlg.close(); }});

        document.getElementById('af-add-cat-form')?.addEventListener('submit', async ev => {{
            ev.preventDefault();
            const n = document.getElementById('af-new-cat-name');
            const d = document.getElementById('af-new-cat-desc');
            if (!n.value.trim()) return;
            const fd = new FormData();
            fd.append('name', n.value.trim());
            fd.append('description', d.value.trim());
            const r = await fetch(`/api/artist-forum/${{artistId}}/categories`, {{ method: 'POST', body: fd }});
            if (r.ok) {{ n.value = ''; d.value = ''; msgEl.textContent = '✓ Kategorie angelegt!'; await loadStructure(); }}
        }});

        document.getElementById('af-add-board-form')?.addEventListener('submit', async ev => {{
            ev.preventDefault();
            const n = document.getElementById('af-new-board-name');
            const d = document.getElementById('af-new-board-desc');
            if (!n.value.trim() || !catSel.value) return;
            const fd = new FormData();
            fd.append('category_id', catSel.value);
            fd.append('name', n.value.trim());
            fd.append('description', d.value.trim());
            const r = await fetch(`/api/artist-forum/${{artistId}}/boards`, {{ method: 'POST', body: fd }});
            if (r.ok) {{ n.value = ''; d.value = ''; msgEl.textContent = '✓ Forum angelegt!'; await loadStructure(); }}
        }});
    }})();
    </script>
    """


MODULE_TOGGLE_JS = r"""(() => {
  if (window.__salAfModuleToggleBound) return;
  window.__salAfModuleToggleBound = true;
  document.addEventListener('change', async (ev) => {
    const cb = ev.target.closest('input[data-af-module-toggle]');
    if (!cb) return;
    const aid = cb.dataset.afArtistId;
    const badge = document.querySelector('[data-af-module-badge]');
    const manageLink = document.querySelector('[data-af-manage-link]');
    const sideLink = document.querySelector('[data-af-sidebar-link]');
    const want = cb.checked;
    cb.disabled = true;
    try {
      const fd = new FormData();
      fd.append('enabled', want ? '1' : '0');
      const r = await fetch(`/api/artist-forum/${encodeURIComponent(aid)}/toggle`, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
      });
      if (r.ok) {
        if (badge) {
          badge.textContent = want ? 'Aktiv' : 'Aus';
          badge.style.background = want ? '#dcfce7' : '#f1f5f9';
          badge.style.color = want ? '#166534' : '#64748b';
        }
        if (manageLink) manageLink.style.display = want ? '' : 'none';
        if (sideLink) sideLink.style.display = want ? '' : 'none';
      } else {
        cb.checked = !want;
      }
    } catch (_) {
      cb.checked = !want;
    } finally {
      cb.disabled = false;
    }
  });
})();
"""


def _patch_agency_html(body_txt: str, artist_id: int, enabled: bool) -> str:
    path = f"/agency/artists/{artist_id}/website"

    if f'{path}/forum' not in body_txt and 'aria-label="Website und Shop verwalten"' in body_txt:
        disp = "" if enabled else ' style="display:none"'
        side_link = f'<a href="{path}/forum" data-af-sidebar-link="1"{disp}>Forum</a>'
        body_txt = re.sub(
            r'(<a href="/agency/website-news\?artist_id=\d+"[^>]*>Website-News</a>)',
            lambda m: m.group(1) + side_link,
            body_txt,
            count=1,
        )

    if "data-af-module-toggle" not in body_txt and "Website-Seiten &amp; Module" in body_txt:
        checked = " checked" if enabled else ""
        badge = (
            '<span data-af-module-badge style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>'
            if enabled else
            '<span data-af-module-badge style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aus</span>'
        )
        manage_disp = "" if enabled else ' style="display:none"'
        card = (
            '<label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer">'
            f'<input type="checkbox" data-af-module-toggle="1" data-af-artist-id="{artist_id}"{checked} style="width:18px;height:18px;margin-top:2px">'
            f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">Mini-Forum {badge}</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">Eigenes Community-Forum mit Kategorien, Foren, Themen, Antworten &amp; Moderation.'
            f'<span data-af-manage-link{manage_disp}> · <a href="{path}/forum">Forum verwalten →</a></span>'
            '</small></span></label>'
        )
        marker = '<h2 style="margin:14px 0 0">🛍️ Shop-Anbieter &amp; Print-on-Demand</h2>'
        if marker in body_txt:
            body_txt = body_txt.replace(marker, card + marker, 1)
        script_tag = '<script src="/api/artist-forum/module-toggle.js?v=2.0.0" defer></script>'
        if script_tag not in body_txt:
            body_txt = body_txt.replace("</body>", script_tag + "</body>", 1) if "</body>" in body_txt else (body_txt + script_tag)

    return body_txt


def _patch_public_nav(body_txt: str, root: str, active: bool = False) -> str:
    href = f"{root}/forum"
    act_attr = ' aria-current="page"' if active else ""
    link = f'<a href="{html.escape(href, quote=True)}"{act_attr}>Forum</a>'

    def _repl(m):
        nav_inner = m.group(1)
        if f'href="{href}"' in nav_inner:
            return m.group(0)
        return nav_inner + link + m.group(2)

    return re.sub(
        r'(<nav\s+aria-label="Website"[^>]*>.*?)(</nav>)',
        _repl,
        body_txt,
        count=1,
        flags=re.DOTALL,
    )


def _render_public_forum_response(aw, aname: str, root: str, content: str, title: str, desc: str) -> HTMLResponse:
    from types import SimpleNamespace
    resp = aw.public_page(
        SimpleNamespace(name=aname),
        root,
        content,
        page="kontakt",
        title=title,
        description=desc[:160],
        logo=f"{root}/bild",
        extra_style=FORUM_PUBLIC_CSS,
    )
    patched_html = resp.body.decode("utf-8").replace(' aria-current="page">Kontakt</a>', '>Kontakt</a>', 1)
    patched_html = _patch_public_nav(patched_html, root, active=True)
    # WICHTIG: alten content-length Header entfernen, sonst bricht Uvicorn ab (weiße Seite)!
    clean_headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
    return HTMLResponse(content=patched_html, status_code=200, headers=clean_headers)


def _install_route_hooks(app, SessionLocal) -> None:
    for route in list(getattr(app.router, "routes", [])):
        rpath = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if "GET" not in methods or not rpath:
            continue
        is_backpanel = (
            rpath.startswith("/agency/artists/{artist_id}/website")
            or rpath.startswith("/agency/artists/{artist_id}/shop")
            or rpath == "/agency/website-news"
        )
        is_public = rpath in ("/@{slug}", "/@{slug}/{page}", "/@{slug}/impressum", "/@{slug}/kummerkasten")
        if not (is_backpanel or is_public):
            continue
        if getattr(route, "_sal_af_v2_hooked", False):
            continue
        orig_app = getattr(route, "app", None)
        if orig_app is None:
            continue

        def _make_wrapped(wrapped_orig, bp_flag, pub_flag):
            async def af_wrapped(scope, receive, send):
                if scope.get("type") != "http":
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
                                    body_txt = raw.decode("utf-8")
                                    req_path = scope.get("path", "")
                                    if bp_flag:
                                        m_aid = re.search(r"/agency/artists/(\d+)/", req_path)
                                        if not m_aid:
                                            qs = (scope.get("query_string") or b"").decode("latin1", errors="ignore")
                                            mq = re.search(r"(?:^|&)artist_id=(\d+)", qs)
                                            aid = int(mq.group(1)) if mq else 0
                                        else:
                                            aid = int(m_aid.group(1))
                                        if aid > 0:
                                            db = SessionLocal()
                                            try:
                                                st = _get_settings(db, aid)
                                                body_txt = _patch_agency_html(body_txt, aid, st["enabled"])
                                            finally:
                                                db.close()
                                    elif pub_flag:
                                        m_slug = re.match(r"^/@([^/]+)", req_path)
                                        if m_slug:
                                            slug = urllib.parse.unquote(m_slug.group(1))
                                            db = SessionLocal()
                                            try:
                                                art = _get_artist_by_slug(db, slug)
                                                if art:
                                                    st = _get_settings(db, art["id"])
                                                    if st["enabled"]:
                                                        root = "" if scope.get("sal_custom_domain") else f"/@{art['slug']}"
                                                        body_txt = _patch_public_nav(body_txt, root, active=False)
                                            finally:
                                                db.close()
                                    raw = body_txt.encode("utf-8")
                                    headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
                                    headers.append((b"content-length", str(len(raw)).encode("ascii")))
                                    start_message = {**start_message, "headers": headers}
                                except Exception:
                                    pass
                            if start_message is not None:
                                await send(start_message)
                            await send({"type": "http.response.body", "body": raw, "more_body": False})
                    else:
                        await send(message)

                await wrapped_orig(scope, receive, capture_send)

            return af_wrapped

        route.app = _make_wrapped(orig_app, is_backpanel, is_public)
        route._sal_af_v2_hooked = True


FORUM_PUBLIC_CSS = """
.af-wrap{max-width:920px;margin:0 auto;padding:12px 0 40px}
.af-hero{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:22px;margin-bottom:20px}
.af-cat-box{background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.12);border-radius:16px;overflow:hidden;margin-bottom:18px}
.af-cat-head{padding:13px 18px;background:rgba(255,255,255,0.05);border-bottom:1px solid rgba(255,255,255,0.1)}
.af-cat-head h2{margin:0;font-size:17px}
.af-cat-head p{margin:3px 0 0;font-size:12.5px;opacity:.72}
.af-board-row{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding:14px 18px;text-decoration:none;color:inherit;border-bottom:1px solid rgba(255,255,255,0.08);transition:background .15s}
.af-board-row:last-child{border-bottom:none}
.af-board-row:hover{background:rgba(255,255,255,0.05)}
.af-thread{display:block;text-decoration:none;color:inherit;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:15px 18px;margin-bottom:10px;transition:border-color .15s}
.af-thread:hover{border-color:var(--accent,#f6b488)}
.af-thread-top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px}
.af-tag{padding:3px 9px;border-radius:999px;font-size:11px;font-weight:700;background:rgba(246,180,136,0.18);color:var(--accent,#f6b488)}
.af-tag.is-artist{background:rgba(59,130,246,0.22);color:#93c5fd}
.af-tag.is-pin{background:rgba(168,85,247,0.22);color:#d8b4fe}
.af-tag.is-lock{background:rgba(148,163,184,0.22);color:#cbd5e1}
.af-post{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:16px 18px;margin-bottom:12px}
.af-post.is-artist{border-left:3px solid #38bdf8;background:rgba(56,189,248,0.06)}
.af-form{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:14px;padding:18px;margin-top:18px}
.af-form label{display:flex;flex-direction:column;gap:5px;font-size:13px;font-weight:700}
.af-form input,.af-form select,.af-form textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.18);background:rgba(15,23,42,0.65);color:inherit;font:inherit}
.af-ok{padding:12px 15px;border-radius:12px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.45);margin-bottom:16px;font-weight:700}
.af-crumb{font-size:13px;margin:0 0 14px;opacity:.85}
.af-crumb a{color:var(--accent,#f6b488);text-decoration:none;font-weight:700}
"""


def register_plugin(app, SessionLocal, get_current_user):
    db_init = SessionLocal()
    try:
        ensure_forum_tables(db_init)
    finally:
        db_init.close()

    _install_route_hooks(app, SessionLocal)

    @router.get("/api/artist-forum/module-toggle.js")
    def api_af_module_toggle_js():
        return HTMLResponse(
            content=MODULE_TOGGLE_JS,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @router.post("/api/artist-forum/{artist_id}/toggle")
    def api_af_toggle(artist_id: int, enabled: str = Form("0"), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            ensure_forum_tables(db)
            _ensure_default_structure(db, artist_id)
            want = enabled.strip().lower() in ("1", "true", "yes", "on")
            db.execute(
                text("""
                    INSERT INTO agency_forum_settings (artist_id, enabled, updated_at)
                    VALUES (:aid, :en, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()
                """),
                {"aid": artist_id, "en": want},
            )
            db.commit()
            return JSONResponse({"ok": True, "enabled": want})
        finally:
            db.close()

    # --- AJAX-Struktur (Kategorien & Foren) ---
    @router.get("/api/artist-forum/{artist_id}/structure")
    def api_af_structure(artist_id: int, request: Request):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            return JSONResponse({"ok": True, "structure": _get_structure(db, artist_id)}, headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/api/artist-forum/{artist_id}/categories")
    def api_af_add_cat(artist_id: int, name: str = Form(...), description: str = Form(""), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            clean = name.strip()[:100]
            if not clean:
                raise HTTPException(400, "Bitte einen Kategorienamen eingeben.")
            _ensure_default_structure(db, artist_id)
            db.execute(
                text(
                    "INSERT INTO agency_forum_categories (artist_id, name, description, is_default) "
                    "VALUES (:aid, :n, :d, FALSE) ON CONFLICT (artist_id, name) DO NOTHING"
                ),
                {"aid": artist_id, "n": clean, "d": description.strip()[:240]},
            )
            db.commit()
            return JSONResponse({"ok": True, "structure": _get_structure(db, artist_id)})
        finally:
            db.close()

    @router.post("/api/artist-forum/{artist_id}/categories/delete")
    def api_af_del_cat(artist_id: int, category_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            def_cid, def_bid = _ensure_default_structure(db, artist_id)
            if int(category_id) == def_cid:
                raise HTTPException(400, "Die Standard-Kategorie 'Allgemein' kann nicht gelöscht werden.")
            db.execute(
                text(
                    "UPDATE agency_forum_threads SET category_id = :dc, category_name = 'Allgemein', "
                    "board_id = :dbid, board_name = 'Allgemeines Forum' "
                    "WHERE artist_id = :aid AND category_id = :cid"
                ),
                {"dc": def_cid, "dbid": def_bid, "aid": artist_id, "cid": int(category_id)},
            )
            db.execute(
                text("DELETE FROM agency_forum_categories WHERE id = :cid AND artist_id = :aid AND is_default = FALSE"),
                {"cid": int(category_id), "aid": artist_id},
            )
            db.commit()
            return JSONResponse({"ok": True, "structure": _get_structure(db, artist_id)})
        finally:
            db.close()

    @router.post("/api/artist-forum/{artist_id}/boards")
    def api_af_add_board(artist_id: int, category_id: int = Form(...), name: str = Form(...), description: str = Form(""), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            clean = name.strip()[:100]
            if not clean:
                raise HTTPException(400, "Bitte einen Namen für das Forum eingeben.")
            _ensure_default_structure(db, artist_id)
            crow = db.execute(
                text("SELECT id FROM agency_forum_categories WHERE id = :cid AND artist_id = :aid"),
                {"cid": int(category_id), "aid": artist_id},
            ).fetchone()
            if not crow:
                raise HTTPException(404, "Kategorie nicht gefunden.")
            db.execute(
                text(
                    "INSERT INTO agency_forum_boards (artist_id, category_id, name, description, is_default) "
                    "VALUES (:aid, :cid, :n, :d, FALSE) ON CONFLICT (category_id, name) DO NOTHING"
                ),
                {"aid": artist_id, "cid": int(category_id), "n": clean, "d": description.strip()[:240]},
            )
            db.commit()
            return JSONResponse({"ok": True, "structure": _get_structure(db, artist_id)})
        finally:
            db.close()

    @router.post("/api/artist-forum/{artist_id}/boards/delete")
    def api_af_del_board(artist_id: int, board_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            def_cid, def_bid = _ensure_default_structure(db, artist_id)
            if int(board_id) == def_bid:
                raise HTTPException(400, "Das Standard-Forum kann nicht gelöscht werden.")
            db.execute(
                text(
                    "UPDATE agency_forum_threads SET category_id = :dc, category_name = 'Allgemein', "
                    "board_id = :dbid, board_name = 'Allgemeines Forum' "
                    "WHERE artist_id = :aid AND board_id = :bid"
                ),
                {"dc": def_cid, "dbid": def_bid, "aid": artist_id, "bid": int(board_id)},
            )
            db.execute(
                text("DELETE FROM agency_forum_boards WHERE id = :bid AND artist_id = :aid AND is_default = FALSE"),
                {"bid": int(board_id), "aid": artist_id},
            )
            db.commit()
            return JSONResponse({"ok": True, "structure": _get_structure(db, artist_id)})
        finally:
            db.close()

    # --- Backpanel in der Künstler-Website-Verwaltung ---
    @router.get("/agency/artists/{artist_id}/website/forum", response_class=HTMLResponse)
    def artist_forum_backpanel(artist_id: int, request: Request, msg: str = ""):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not user:
                return RedirectResponse("/", status_code=303)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            artist = _get_artist_by_id(db, artist_id)
            if not artist:
                raise HTTPException(404, "Künstler nicht gefunden.")
            content = _render_artist_forum_backpanel(artist, db, msg=msg)
            import main as app_main
            return HTMLResponse(app_main.render_layout(user, db, "artists", content), headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/agency/artists/{artist_id}/website/forum/settings")
    def artist_af_save_settings(
        artist_id: int,
        enabled: str = Form(""),
        require_approval: str = Form(""),
        intro_text: str = Form(""),
        request: Request = None,
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            ensure_forum_tables(db)
            _ensure_default_structure(db, artist_id)
            db.execute(
                text("""
                    INSERT INTO agency_forum_settings (artist_id, enabled, require_approval, intro_text, updated_at)
                    VALUES (:aid, :en, :app, :intro, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET
                        enabled = EXCLUDED.enabled,
                        require_approval = EXCLUDED.require_approval,
                        intro_text = EXCLUDED.intro_text,
                        updated_at = NOW()
                """),
                {"aid": artist_id, "en": bool(enabled), "app": bool(require_approval), "intro": intro_text.strip()[:500]},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/forum?msg=Forum-Einstellungen+gespeichert", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/forum/create-thread")
    def artist_af_create_thread(
        artist_id: int,
        title: str = Form(...),
        board_id: int = Form(0),
        body: str = Form(...),
        is_pinned: str = Form(""),
        request: Request = None,
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            artist = _get_artist_by_id(db, artist_id)
            if not artist:
                raise HTTPException(404)
            def_cid, def_bid = _ensure_default_structure(db, artist_id)
            bid = int(board_id) if board_id else def_bid
            brow = db.execute(
                text(
                    "SELECT b.id, b.name, c.id, c.name FROM agency_forum_boards b "
                    "JOIN agency_forum_categories c ON c.id = b.category_id "
                    "WHERE b.id = :bid AND b.artist_id = :aid"
                ),
                {"bid": bid, "aid": artist_id},
            ).fetchone()
            b_id, b_name, c_id, c_name = (int(brow[0]), str(brow[1]), int(brow[2]), str(brow[3])) if brow else (def_bid, "Allgemeines Forum", def_cid, "Allgemein")
            db.execute(
                text("""
                    INSERT INTO agency_forum_threads
                    (artist_id, category_id, category_name, board_id, board_name, author_name, is_artist, title, body, is_pinned, is_locked, is_approved)
                    VALUES (:aid, :cid, :cname, :bid, :bname, :aname, TRUE, :t, :b, :pin, FALSE, TRUE)
                """),
                {
                    "aid": artist_id,
                    "cid": c_id,
                    "cname": c_name,
                    "bid": b_id,
                    "bname": b_name,
                    "aname": artist["name"][:100],
                    "t": title.strip()[:180],
                    "b": body.strip()[:6000],
                    "pin": bool(is_pinned),
                },
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/forum?msg=Thema+erstellt", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/forum/reply")
    def artist_af_reply(artist_id: int, thread_id: int = Form(...), body: str = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            artist = _get_artist_by_id(db, artist_id)
            if not artist:
                raise HTTPException(404)
            db.execute(
                text("""
                    INSERT INTO agency_forum_posts (thread_id, artist_id, author_name, is_artist, body, is_approved)
                    VALUES (:tid, :aid, :aname, TRUE, :b, TRUE)
                """),
                {"tid": int(thread_id), "aid": artist_id, "aname": artist["name"][:100], "b": body.strip()[:4000]},
            )
            db.execute(
                text("UPDATE agency_forum_threads SET last_activity_at = NOW() WHERE id = :tid AND artist_id = :aid"),
                {"tid": int(thread_id), "aid": artist_id},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/forum?msg=Antwort+veroeffentlicht", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/forum/thread-action")
    def artist_af_thread_action(artist_id: int, thread_id: int = Form(...), action: str = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            if action == "toggle_pin":
                db.execute(text("UPDATE agency_forum_threads SET is_pinned = NOT is_pinned WHERE id = :tid AND artist_id = :aid"), {"tid": int(thread_id), "aid": artist_id})
            elif action == "toggle_lock":
                db.execute(text("UPDATE agency_forum_threads SET is_locked = NOT is_locked WHERE id = :tid AND artist_id = :aid"), {"tid": int(thread_id), "aid": artist_id})
            elif action == "approve":
                db.execute(text("UPDATE agency_forum_threads SET is_approved = TRUE WHERE id = :tid AND artist_id = :aid"), {"tid": int(thread_id), "aid": artist_id})
            elif action == "delete":
                db.execute(text("DELETE FROM agency_forum_threads WHERE id = :tid AND artist_id = :aid"), {"tid": int(thread_id), "aid": artist_id})
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/forum?msg=Aktion+ausgefuehrt", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/forum/post-action")
    def artist_af_post_action(artist_id: int, post_id: int = Form(...), action: str = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            if action == "approve":
                db.execute(text("UPDATE agency_forum_posts SET is_approved = TRUE WHERE id = :pid AND artist_id = :aid"), {"pid": int(post_id), "aid": artist_id})
            elif action == "delete":
                db.execute(text("DELETE FROM agency_forum_posts WHERE id = :pid AND artist_id = :aid"), {"pid": int(post_id), "aid": artist_id})
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/forum?msg=Beitrag+aktualisiert", status_code=303)

    # --- Öffentliche Mini-Forum-Seiten (Kategorien -> Foren -> Themen -> Antworten) ---
    public_router = APIRouter()

    @public_router.get("/@{slug}/forum", response_class=HTMLResponse)
    def public_artist_forum_index(slug: str, request: Request, info: str = ""):
        from modules import agency_artist_website as aw

        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            structure = _get_structure(db, art["id"])
            # Statistiken pro Forum (Anzahl Themen & letzte Aktivität)
            stat_rows = db.execute(
                text("""
                    SELECT board_id, COUNT(*) AS tcnt, MAX(last_activity_at) AS last_act
                    FROM agency_forum_threads
                    WHERE artist_id = :aid AND is_approved = TRUE AND board_id IS NOT NULL
                    GROUP BY board_id
                """),
                {"aid": art["id"]},
            ).fetchall()
            stats = {int(r[0]): (int(r[1]), r[2]) for r in stat_rows}
        finally:
            db.close()

        root = _public_root(request, art["slug"])
        base_f = f"{root}/forum"
        aname = art["name"]

        info_box = ""
        if info == "pending":
            info_box = '<div class="af-ok">⏳ Dein Thema wurde eingereicht und erscheint nach kurzer Freigabe.</div>'

        cat_blocks = ""
        for cat in structure:
            boards_html = ""
            for b in cat["boards"]:
                tcnt, last_act = stats.get(b["id"], (0, None))
                last_str = f" · Zuletzt: {_fmt_dt(last_act)}" if last_act else ""
                boards_html += f"""
                <a class="af-board-row" href="{base_f}/board/{b['id']}">
                    <div>
                        <strong style="font-size:15.5px">💬 {html.escape(b['name'])}</strong>
                        {f'<div style="font-size:13px;opacity:.75;margin-top:2px">{html.escape(b["description"])}</div>' if b["description"] else ''}
                    </div>
                    <div style="font-size:12.5px;opacity:.8;white-space:nowrap">
                        <strong>{tcnt}</strong> {'Thema' if tcnt == 1 else 'Themen'}{last_str} →
                    </div>
                </a>"""
            if not boards_html:
                boards_html = '<div style="padding:14px 18px;font-size:13px;opacity:.65">Noch keine Foren in dieser Kategorie.</div>'
            cat_blocks += f"""
            <div class="af-cat-box">
                <div class="af-cat-head">
                    <h2>📁 {html.escape(cat['name'])}</h2>
                    {f'<p>{html.escape(cat["description"])}</p>' if cat["description"] else ''}
                </div>
                {boards_html}
            </div>"""

        content = f"""
        <section class="af-wrap">
            {info_box}
            <div class="af-hero">
                <h1 style="margin:0 0 8px">💬 Community-Forum</h1>
                <p style="margin:0;opacity:.85;line-height:1.55">{html.escape(settings['intro_text'])}</p>
            </div>
            {cat_blocks}
        </section>
        """
        return _render_public_forum_response(aw, aname, root, content, f"Forum · {aname}", settings["intro_text"])

    @public_router.get("/@{slug}/forum/board/{board_id}", response_class=HTMLResponse)
    def public_artist_forum_board(slug: str, board_id: int, request: Request, info: str = ""):
        from modules import agency_artist_website as aw

        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            brow = db.execute(
                text(
                    "SELECT b.id, b.name, b.description, c.name "
                    "FROM agency_forum_boards b JOIN agency_forum_categories c ON c.id = b.category_id "
                    "WHERE b.id = :bid AND b.artist_id = :aid LIMIT 1"
                ),
                {"bid": int(board_id), "aid": art["id"]},
            ).fetchone()
            if not brow:
                raise HTTPException(404)
            threads = db.execute(
                text("""
                    SELECT t.id, t.author_name, t.is_artist, t.title, t.is_pinned, t.is_locked, t.last_activity_at,
                           (SELECT COUNT(*) FROM agency_forum_posts p WHERE p.thread_id = t.id AND p.is_approved = TRUE) AS rcnt
                    FROM agency_forum_threads t
                    WHERE t.artist_id = :aid AND t.board_id = :bid AND t.is_approved = TRUE
                    ORDER BY t.is_pinned DESC, t.last_activity_at DESC, t.id DESC LIMIT 100
                """),
                {"aid": art["id"], "bid": int(board_id)},
            ).fetchall()
        finally:
            db.close()

        root = _public_root(request, art["slug"])
        base_f = f"{root}/forum"
        aname = art["name"]
        bid, bname, bdesc, cname = int(brow[0]), str(brow[1]), str(brow[2] or ""), str(brow[3])

        info_box = ""
        if info == "pending":
            info_box = '<div class="af-ok">⏳ Dein Thema wurde eingereicht und erscheint nach kurzer Freigabe.</div>'

        thread_list = "".join(
            f"""<a class="af-thread" href="{base_f}/thema/{int(t[0])}">
                <div class="af-thread-top">
                    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                        <strong style="font-size:15.5px">{html.escape(str(t[3]))}</strong>
                        {'<span class="af-tag is-pin">📌 Angepinnt</span>' if t[4] else ''}
                        {'<span class="af-tag is-lock">🔒 Gesperrt</span>' if t[5] else ''}
                        {'<span class="af-tag is-artist">🎤 Künstler</span>' if t[2] else ''}
                    </div>
                    <span style="font-size:12px;opacity:.75">💬 {int(t[7])} Antworten</span>
                </div>
                <div style="font-size:12.5px;opacity:.75">
                    Gestartet von <strong>{html.escape(str(t[1]))}</strong> · Letzte Aktivität: {_fmt_dt(t[6])}
                </div>
            </a>"""
            for t in threads
        ) or '<p style="opacity:.75;text-align:center;margin:24px 0">Noch keine Themen in diesem Forum. Starte gerne das erste Thema!</p>'

        content = f"""
        <section class="af-wrap">
            <p class="af-crumb"><a href="{base_f}">💬 Forum</a> → {html.escape(cname)} → <strong>{html.escape(bname)}</strong></p>
            {info_box}
            <div class="af-hero">
                <h1 style="margin:0 0 6px">{html.escape(bname)}</h1>
                {f'<p style="margin:0;opacity:.85">{html.escape(bdesc)}</p>' if bdesc else ''}
            </div>
            {thread_list}
            <div class="af-form">
                <h2 style="margin:0 0 12px;font-size:18px">➕ Neues Thema in „{html.escape(bname)}“ starten</h2>
                <form method="post" action="{base_f}/board/{bid}/neu" style="display:grid;gap:12px">
                    <label>Dein Name / Spitzname *
                        <input name="author_name" required maxlength="100" placeholder="z. B. Alex">
                    </label>
                    <label>Titel des Themas *
                        <input name="title" required maxlength="180" placeholder="Worum geht es?">
                    </label>
                    <label>Dein Beitrag *
                        <textarea name="body" rows="4" required maxlength="6000" placeholder="Schreibe deinen Beitrag …"></textarea>
                    </label>
                    <div><button type="submit" class="button">💬 Thema veröffentlichen</button></div>
                </form>
            </div>
        </section>
        """
        return _render_public_forum_response(aw, aname, root, content, f"{bname} · Forum · {aname}", bdesc or settings["intro_text"])

    @public_router.post("/@{slug}/forum/board/{board_id}/neu")
    def public_artist_forum_create(
        slug: str,
        board_id: int,
        request: Request,
        author_name: str = Form(...),
        title: str = Form(...),
        body: str = Form(...),
    ):
        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            brow = db.execute(
                text(
                    "SELECT b.id, b.name, c.id, c.name FROM agency_forum_boards b "
                    "JOIN agency_forum_categories c ON c.id = b.category_id "
                    "WHERE b.id = :bid AND b.artist_id = :aid LIMIT 1"
                ),
                {"bid": int(board_id), "aid": art["id"]},
            ).fetchone()
            if not brow:
                raise HTTPException(404)
            approved = not settings["require_approval"]
            res = db.execute(
                text("""
                    INSERT INTO agency_forum_threads
                    (artist_id, category_id, category_name, board_id, board_name, author_name, is_artist, title, body, is_pinned, is_locked, is_approved)
                    VALUES (:aid, :cid, :cname, :bid, :bname, :aname, FALSE, :t, :b, FALSE, FALSE, :app)
                    RETURNING id
                """),
                {
                    "aid": art["id"],
                    "cid": int(brow[2]),
                    "cname": str(brow[3]),
                    "bid": int(brow[0]),
                    "bname": str(brow[1]),
                    "aname": author_name.strip()[:100],
                    "t": title.strip()[:180],
                    "b": body.strip()[:6000],
                    "app": approved,
                },
            ).fetchone()
            db.commit()
            new_tid = int(res[0]) if res else 0
            root = _public_root(request, art["slug"])
        finally:
            db.close()
        if approved and new_tid:
            return RedirectResponse(f"{root}/forum/thema/{new_tid}?info=created", status_code=303)
        return RedirectResponse(f"{root}/forum/board/{board_id}?info=pending", status_code=303)

    @public_router.get("/@{slug}/forum/thema/{thread_id}", response_class=HTMLResponse)
    def public_artist_forum_thread(slug: str, thread_id: int, request: Request, info: str = ""):
        from modules import agency_artist_website as aw

        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            trow = db.execute(
                text(
                    "SELECT id, category_name, board_id, board_name, author_name, is_artist, title, body, is_pinned, is_locked, created_at "
                    "FROM agency_forum_threads WHERE id = :tid AND artist_id = :aid AND is_approved = TRUE LIMIT 1"
                ),
                {"tid": int(thread_id), "aid": art["id"]},
            ).fetchone()
            if not trow:
                raise HTTPException(404)
            posts = db.execute(
                text(
                    "SELECT id, author_name, is_artist, body, created_at "
                    "FROM agency_forum_posts WHERE thread_id = :tid AND is_approved = TRUE ORDER BY id ASC LIMIT 200"
                ),
                {"tid": int(thread_id)},
            ).fetchall()
        finally:
            db.close()

        root = _public_root(request, art["slug"])
        base_f = f"{root}/forum"
        aname = art["name"]
        tid, cat_name, b_id, b_name, t_author, t_is_art, t_title, t_body, t_pinned, t_locked, t_created = trow

        info_box = ""
        if info == "created":
            info_box = '<div class="af-ok">✅ Dein Thema wurde erfolgreich veröffentlicht!</div>'
        elif info == "replied":
            info_box = '<div class="af-ok">✅ Deine Antwort wurde veröffentlicht!</div>'
        elif info == "pending":
            info_box = '<div class="af-ok">⏳ Deine Antwort wurde eingereicht und erscheint nach kurzer Freigabe.</div>'

        replies_html = "".join(
            f"""<article class="af-post{' is-artist' if p[2] else ''}">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;flex-wrap:wrap">
                    <span><strong>{html.escape(str(p[1]))}</strong> {'<span class="af-tag is-artist">🎤 Künstler-Antwort</span>' if p[2] else ''}</span>
                    <span style="font-size:12px;opacity:.7">{_fmt_dt(p[4])}</span>
                </div>
                <div style="white-space:pre-wrap;line-height:1.55;font-size:14.5px">{html.escape(str(p[3]))}</div>
            </article>"""
            for p in posts
        ) or '<p style="opacity:.75;margin:16px 0">Noch keine Antworten. Schreibe gerne die erste Antwort!</p>'

        reply_box = (
            '<div class="af-post" style="text-align:center;opacity:.8">🔒 Dieses Thema wurde geschlossen. Es sind keine weiteren Antworten möglich.</div>'
            if t_locked else f"""
            <div class="af-form">
                <h3 style="margin:0 0 12px">↩️ Antwort schreiben</h3>
                <form method="post" action="{base_f}/thema/{tid}/antwort" style="display:grid;gap:12px">
                    <label>Dein Name / Spitzname *
                        <input name="author_name" required maxlength="100" placeholder="z. B. Alex">
                    </label>
                    <label>Deine Antwort *
                        <textarea name="body" rows="4" required maxlength="4000" placeholder="Schreibe deine Antwort …"></textarea>
                    </label>
                    <div><button type="submit" class="button">💬 Antwort absenden</button></div>
                </form>
            </div>"""
        )

        board_crumb = f'<a href="{base_f}/board/{int(b_id)}">{html.escape(str(b_name))}</a>' if b_id else html.escape(str(b_name))
        content = f"""
        <section class="af-wrap">
            <p class="af-crumb"><a href="{base_f}">💬 Forum</a> → {html.escape(str(cat_name))} → {board_crumb}</p>
            {info_box}
            <article class="af-post{' is-artist' if t_is_art else ''}">
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">
                    <span class="af-tag">{html.escape(str(cat_name))} · {html.escape(str(b_name))}</span>
                    {'<span class="af-tag is-pin">📌 Angepinnt</span>' if t_pinned else ''}
                    {'<span class="af-tag is-lock">🔒 Gesperrt</span>' if t_locked else ''}
                    {'<span class="af-tag is-artist">🎤 Künstler</span>' if t_is_art else ''}
                </div>
                <h1 style="margin:0 0 8px;font-size:24px">{html.escape(str(t_title))}</h1>
                <div style="font-size:12.5px;opacity:.7;margin-bottom:14px">Von <strong>{html.escape(str(t_author))}</strong> · {_fmt_dt(t_created)}</div>
                <div style="white-space:pre-wrap;line-height:1.6;font-size:15px">{html.escape(str(t_body))}</div>
            </article>
            <h2 style="font-size:17px;margin:22px 0 10px">💬 Antworten ({len(posts)})</h2>
            {replies_html}
            {reply_box}
        </section>
        """
        return _render_public_forum_response(aw, aname, root, content, f"{t_title} · Forum · {aname}", str(t_body))

    @public_router.post("/@{slug}/forum/thema/{thread_id}/antwort")
    def public_artist_forum_reply(
        slug: str,
        thread_id: int,
        request: Request,
        author_name: str = Form(...),
        body: str = Form(...),
    ):
        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            trow = db.execute(
                text("SELECT is_locked FROM agency_forum_threads WHERE id = :tid AND artist_id = :aid AND is_approved = TRUE"),
                {"tid": int(thread_id), "aid": art["id"]},
            ).fetchone()
            if not trow or bool(trow[0]):
                raise HTTPException(403, "Thema ist gesperrt oder nicht vorhanden.")
            approved = not settings["require_approval"]
            db.execute(
                text("""
                    INSERT INTO agency_forum_posts (thread_id, artist_id, author_name, is_artist, body, is_approved)
                    VALUES (:tid, :aid, :aname, FALSE, :b, :app)
                """),
                {
                    "tid": int(thread_id),
                    "aid": art["id"],
                    "aname": author_name.strip()[:100],
                    "b": body.strip()[:4000],
                    "app": approved,
                },
            )
            if approved:
                db.execute(text("UPDATE agency_forum_threads SET last_activity_at = NOW() WHERE id = :tid"), {"tid": int(thread_id)})
            db.commit()
            root = _public_root(request, art["slug"])
        finally:
            db.close()
        flag = "replied" if approved else "pending"
        return RedirectResponse(f"{root}/forum/thema/{thread_id}?info={flag}", status_code=303)

    app.include_router(router)
    app.include_router(public_router)
    added_routes = app.router.routes[-len(public_router.routes):]
    del app.router.routes[-len(public_router.routes):]
    insert_idx = 0
    for idx, r in enumerate(app.router.routes):
        if getattr(r, "path", "") == "/@{slug}/{page}":
            insert_idx = idx
            break
    for offset, r in enumerate(added_routes):
        app.router.routes.insert(insert_idx + offset, r)
