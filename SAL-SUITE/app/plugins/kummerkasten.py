"""SAL Agency Plugin: Kummerkasten v2.0.0 — Nahtloses Künstler-Website-Modul & Backpanel."""
import html
import re
import urllib.parse
from typing import List, Optional, Tuple

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import text

PLUGIN_NAME = "Kummerkasten (Künstler-Website-Modul)"
PLUGIN_VERSION = "2.1.2"
PLUGIN_DESCRIPTION = (
    "Aktiviert pro Künstler in der Künstlerverwaltung (Website verwalten → Module) den Kummerkasten, "
    "bindet ihn automatisch als neuen Menüpunkt auf der eigenen Künstler-Website (inkl. Custom-Domain) ein "
    "und bietet im Künstler-Backpanel Themen per AJAX-Popup, eigene Beispiel-Anfragen und Antwortverwaltung."
)
PLUGIN_NAV = None
PLUGIN_ADMIN = None
PLUGIN_META = {
    "id": "kummerkasten",
    "name": PLUGIN_NAME,
    "version": PLUGIN_VERSION,
    "author": "SAL Agency",
    "description": PLUGIN_DESCRIPTION,
    "nav_tab": None,
    "admin_sec": None,
    "route_prefixes": ("/api/kummerkasten", "/agency/kummerkasten"),
}

router = APIRouter()


def _safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def ensure_kummerkasten_tables(db) -> None:
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_kummerkasten_settings (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            intro_text TEXT NOT NULL DEFAULT 'Hier kannst du mit deinem Namen oder Spitznamen deine Frage stellen. Niemand ist allein.',
            updated_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_kummerkasten_topics (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            name VARCHAR(100) NOT NULL,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (artist_id, name)
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_kummerkasten_entries (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            topic_id INTEGER NULL,
            topic_name VARCHAR(100) NOT NULL DEFAULT 'Sonstiges',
            sender_name VARCHAR(100) NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL DEFAULT '',
            is_published BOOLEAN NOT NULL DEFAULT FALSE,
            is_self_created BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            answered_at TIMESTAMP NULL
        );
    """))
    db.commit()


def _ensure_default_topic(db, artist_id: int) -> int:
    ensure_kummerkasten_tables(db)
    row = db.execute(
        text("SELECT id FROM agency_kummerkasten_topics WHERE artist_id = :aid AND lower(name) = 'sonstiges' LIMIT 1"),
        {"aid": artist_id},
    ).fetchone()
    if row:
        return int(row[0])
    db.execute(
        text(
            "INSERT INTO agency_kummerkasten_topics (artist_id, name, is_default) "
            "VALUES (:aid, 'Sonstiges', TRUE) ON CONFLICT (artist_id, name) DO NOTHING"
        ),
        {"aid": artist_id},
    )
    db.commit()
    row2 = db.execute(
        text("SELECT id FROM agency_kummerkasten_topics WHERE artist_id = :aid AND lower(name) = 'sonstiges' LIMIT 1"),
        {"aid": artist_id},
    ).fetchone()
    return int(row2[0]) if row2 else 0


def _get_artist_settings(db, artist_id: int) -> dict:
    ensure_kummerkasten_tables(db)
    _ensure_default_topic(db, artist_id)
    row = db.execute(
        text("SELECT enabled, intro_text FROM agency_kummerkasten_settings WHERE artist_id = :aid"),
        {"aid": artist_id},
    ).fetchone()
    if not row:
        return {
            "enabled": False,
            "intro_text": "Hier kannst du mit deinem Namen oder Spitznamen deine Frage stellen. Niemand ist allein.",
        }
    return {"enabled": bool(row[0]), "intro_text": str(row[1] or "")}


def _get_topics(db, artist_id: int) -> List[dict]:
    _ensure_default_topic(db, artist_id)
    rows = db.execute(
        text(
            "SELECT id, name, is_default FROM agency_kummerkasten_topics "
            "WHERE artist_id = :aid ORDER BY is_default DESC, lower(name) ASC"
        ),
        {"aid": artist_id},
    ).fetchall()
    return [{"id": int(r[0]), "name": str(r[1]), "is_default": bool(r[2])} for r in rows]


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
    cd = request.scope.get("sal_custom_domain")
    if cd:
        return ""
    return f"/@{slug}"


def _render_website_sidebar(artist: dict, enabled: bool, active_key: str = "kummerkasten") -> str:
    aid = artist["id"]
    path = f"/agency/artists/{aid}/website"
    site_open = f"https://{artist['primary_domain']}" if artist.get("primary_domain") else (f"/@{artist['slug']}" if artist.get("slug") else "")
    pub_link = (
        f'<hr style="border:0;border-top:1px solid #334155;margin:8px 0">'
        f'<a href="{html.escape(site_open, quote=True)}" target="_blank" rel="noopener noreferrer">Website öffnen ↗</a>'
        if site_open and artist.get("published") else ""
    )
    kk_link = f'<a href="{path}/kummerkasten" class="active" aria-current="page">Kummerkasten</a>' if enabled or active_key == "kummerkasten" else ""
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
        {kk_link}
        <hr style="border:0;border-top:1px solid #334155;margin:8px 0">
        <div class="admin-menu-title">Künstler-Shop</div>
        <a href="/agency/artists/{aid}/shop">Shop-Einstellungen</a>
        <a href="/agency/artists/{aid}/shop?section=products">Artikel</a>
        <a href="/agency/artists/{aid}/shop?section=categories">Kategorien</a>
        <a href="/agency/artists/{aid}/shop?section=orders">Bestellungen</a>
        {pub_link}
    </nav>
    """


def _render_artist_kummerkasten_backpanel(artist: dict, db, msg: str = "") -> str:
    aid = artist["id"]
    aname = artist["name"]
    settings = _get_artist_settings(db, aid)
    topics = _get_topics(db, aid)
    entries = db.execute(
        text(
            "SELECT id, topic_id, topic_name, sender_name, question, answer, is_published, is_self_created, created_at "
            "FROM agency_kummerkasten_entries WHERE artist_id = :aid ORDER BY id DESC LIMIT 150"
        ),
        {"aid": aid},
    ).fetchall()

    topic_opts = "".join(
        f'<option value="{t["id"]}" {"selected" if t["is_default"] else ""}>{html.escape(t["name"])}</option>'
        for t in topics
    )
    public_url = (
        f"https://{artist['primary_domain']}/kummerkasten"
        if artist.get("primary_domain")
        else (f"/@{artist['slug']}/kummerkasten" if artist.get("slug") else "")
    )
    public_btn = (
        f'<a href="{html.escape(public_url, quote=True)}" target="_blank" rel="noopener" class="btn btn-secondary" style="padding:6px 12px;font-size:12px;">🌐 Auf Website ansehen ↗</a>'
        if public_url else ""
    )
    status_badge = (
        '<span class="badge bg-green">🟢 Auf Website aktiv</span>'
        if settings["enabled"]
        else '<span class="badge bg-slate">⚪ Aktuell deaktiviert</span>'
    )
    alert_html = f'<div class="alert">✅ {html.escape(msg)}</div>' if msg else ""

    new_entries = [e for e in entries if not (e[5] or "").strip()]
    answered_entries = [e for e in entries if (e[5] or "").strip()]

    def _render_entry_body(e) -> str:
        eid, etopic_id, etopic_name, esender, equestion, eanswer, epub, eself, ecreated = e
        created_str = ecreated.strftime("%d.%m.%Y %H:%M") if hasattr(ecreated, "strftime") else str(ecreated or "")
        self_badge = '<span class="badge bg-purple">✨ Eigene Beispiel-Anfrage</span>' if eself else '<span class="badge bg-blue">👤 Website-Anfrage</span>'
        pub_badge = '<span class="badge bg-green">🌐 Veröffentlicht</span>' if epub else '<span class="badge bg-amber">🔒 Nur intern / Offen</span>'
        row_topic_opts = "".join(
            f'<option value="{t["id"]}" {"selected" if (etopic_id == t["id"] or (not etopic_id and t["is_default"])) else ""}>{html.escape(t["name"])}</option>'
            for t in topics
        )
        return f"""
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                    <strong style="font-size:14px;">#{eid} · {html.escape(str(esender))}</strong>
                    <span class="badge bg-cyan">🏷️ {html.escape(str(etopic_name or 'Sonstiges'))}</span>
                    {self_badge}
                    {pub_badge}
                </div>
                <span style="font-size:11.5px;color:#64748b;">{html.escape(created_str)}</span>
            </div>
            <div style="background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:10px 12px;margin-bottom:10px;white-space:pre-wrap;font-size:13.5px;">{html.escape(str(equestion))}</div>

            <form method="post" action="/agency/artists/{aid}/website/kummerkasten/answer" style="display:flex;flex-direction:column;gap:8px;margin:0;">
                <input type="hidden" name="entry_id" value="{eid}">
                <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;">
                    <label style="font-size:12px;font-weight:700;">Thema:
                        <select name="topic_id" data-kk-topic-select style="margin-left:4px;">{row_topic_opts}</select>
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:700;cursor:pointer;">
                        <input type="checkbox" name="is_published" value="1" {"checked" if epub else ""} style="width:auto;">
                        Auf der Website veröffentlichen
                    </label>
                </div>
                <textarea name="answer" rows="3" placeholder="Deine Antwort als {html.escape(aname)} …">{html.escape(str(eanswer or ''))}</textarea>
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                    <button type="submit" class="btn-success">💾 Antwort &amp; Thema speichern</button>
                </div>
            </form>
            <form method="post" action="/agency/artists/{aid}/website/kummerkasten/delete" onsubmit="return confirm('Anfrage #{eid} wirklich löschen?');" style="margin-top:8px;">
                <input type="hidden" name="entry_id" value="{eid}">
                <button type="submit" class="btn-danger" style="padding:5px 10px;font-size:11.5px;">🗑 Löschen</button>
            </form>
        """

    new_cards = "".join(
        f'<div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:14px;margin-bottom:12px;">{_render_entry_body(e)}</div>'
        for e in new_entries
    ) or '<div style="color:#64748b;padding:20px;text-align:center;background:#f8fafc;border-radius:8px;">Keine neuen, unbeantworteten Fragen vorhanden.</div>'

    answered_cards = ""
    for e in answered_entries:
        eid, etopic_id, etopic_name, esender, equestion, eanswer, epub, eself, ecreated = e
        created_str = ecreated.strftime("%d.%m.%Y %H:%M") if hasattr(ecreated, "strftime") else str(ecreated or "")
        q_flat = " ".join(str(equestion or "").split())
        q_short = (q_flat[:85].rstrip() + "…") if len(q_flat) > 85 else q_flat
        pub_icon = "🌐" if epub else "🔒"
        answered_cards += f"""
        <details style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;margin-bottom:10px;overflow:hidden;">
            <summary style="list-style:none;cursor:pointer;padding:12px 14px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;background:#fff;">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0;flex:1;">
                    <span>▸</span>
                    <strong style="font-size:13.5px;">{html.escape(str(esender))}</strong>
                    <span class="badge bg-cyan">{html.escape(str(etopic_name or 'Sonstiges'))}</span>
                    <span style="font-size:12.5px;color:#475569;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:420px;">{html.escape(q_short)}</span>
                </div>
                <div style="display:flex;align-items:center;gap:8px;font-size:11.5px;color:#64748b;flex:none;">
                    <span title="{'Veröffentlicht' if epub else 'Nur intern'}">{pub_icon}</span>
                    <span>{html.escape(created_str)}</span>
                </div>
            </summary>
            <div style="padding:14px;border-top:1px solid #e2e8f0;">
                {_render_entry_body(e)}
            </div>
        </details>
        """
    if not answered_cards:
        answered_cards = '<div style="color:#64748b;padding:20px;text-align:center;background:#f8fafc;border-radius:8px;">Noch keine beantworteten Fragen vorhanden.</div>'

    sidebar = _render_website_sidebar(artist, settings["enabled"], active_key="kummerkasten")
    return f"""
    {alert_html}
    <div class="admin-workspace">
        {sidebar}
        <div>
            <div class="card">
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
                    <div>
                        <h2 style="margin:0;">💌 Kummerkasten · {html.escape(aname)}</h2>
                        <div style="margin-top:6px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                            {status_badge}
                            {public_btn}
                        </div>
                    </div>
                    <button type="button" class="btn-cyan" id="kk-open-topics-btn">🏷️ Themen verwalten (AJAX)</button>
                </div>

                <form method="post" action="/agency/artists/{aid}/website/kummerkasten/settings" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;display:flex;flex-direction:column;gap:10px;margin-bottom:18px;">
                    <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                        <input type="checkbox" name="enabled" value="1" {"checked" if settings["enabled"] else ""} style="width:auto;">
                        Kummerkasten auf der Künstler-Website aktivieren (erscheint als eigener Menüpunkt)
                    </label>
                    <label style="font-size:12px;font-weight:700;">Begrüßungstext auf der Website:
                        <input name="intro_text" value="{html.escape(settings['intro_text'], quote=True)}" style="width:100%;margin-top:4px;">
                    </label>
                    <div><button type="submit" class="btn-success">💾 Einstellungen speichern</button></div>
                </form>

                <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:10px;padding:14px;margin-bottom:20px;">
                    <h3 style="margin:0 0 6px 0;color:#166534;">✨ Eigene Anfrage mit ausgedachtem Namen erstellen</h3>
                    <p style="margin:0 0 10px 0;font-size:12.5px;color:#166534;">
                        Erstelle eigene Fragen mit ausgedachtem Namen und deiner Antwort, um auch Menschen zu helfen, die sich nicht trauen selbst zu schreiben.
                    </p>
                    <form method="post" action="/agency/artists/{aid}/website/kummerkasten/create-self" style="display:flex;flex-direction:column;gap:10px;margin:0;">
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
                            <label style="font-size:12px;font-weight:700;">Ausgedachter Name *
                                <input name="sender_name" placeholder="z. B. Lena, 19 oder Ein stiller Mitleser" required maxlength="100" style="width:100%;margin-top:4px;">
                            </label>
                            <label style="font-size:12px;font-weight:700;">Thema (Standard: Sonstiges)
                                <select name="topic_id" data-kk-topic-select style="width:100%;margin-top:4px;">{topic_opts}</select>
                            </label>
                        </div>
                        <label style="font-size:12px;font-weight:700;">Frage / Anliegen *
                            <textarea name="question" rows="3" required placeholder="Welche Frage soll im Kummerkasten erscheinen?"></textarea>
                        </label>
                        <label style="font-size:12px;font-weight:700;">Deine Antwort (optional)
                            <textarea name="answer" rows="3" placeholder="Deine hilfreiche Antwort …"></textarea>
                        </label>
                        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
                            <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:700;cursor:pointer;">
                                <input type="checkbox" name="is_published" value="1" checked style="width:auto;">
                                Direkt auf der Website veröffentlichen
                            </label>
                            <button type="submit" class="btn-success">＋ Eigene Anfrage anlegen</button>
                        </div>
                    </form>
                </div>

                <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;border-bottom:1px solid #e2e8f0;padding-bottom:10px;">
                    <button type="button" class="btn" data-kk-tab-btn="new" style="background:#2563eb;color:#fff;">
                        📥 Neue Fragen ({len(new_entries)})
                    </button>
                    <button type="button" class="btn btn-secondary" data-kk-tab-btn="answered">
                        ✅ Beantwortete Fragen ({len(answered_entries)})
                    </button>
                </div>

                <div data-kk-tab-pane="new">
                    {new_cards}
                </div>
                <div data-kk-tab-pane="answered" style="display:none;">
                    {answered_cards}
                </div>
            </div>
        </div>
    </div>

    <dialog id="kk-topics-modal" style="width:min(500px,94vw);padding:0;border-radius:12px;border:1px solid #cbd5e1;box-shadow:0 20px 50px rgba(15,23,42,.35);">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;background:#0f172a;color:#fff;font-weight:700;">
            <span>🏷️ Themen / Kategorien verwalten</span>
            <button type="button" id="kk-topics-close" style="background:transparent;border:1px solid #475569;color:#fff;padding:3px 9px;">✕</button>
        </div>
        <div style="padding:16px;">
            <form id="kk-add-topic-form" style="display:flex;gap:8px;margin-bottom:12px;">
                <input type="text" id="kk-new-topic-name" placeholder="Neues Thema (z. B. Liebe, Schule, Mut)" maxlength="100" required style="flex:1;">
                <button type="submit" class="btn-success">＋ Hinzufügen</button>
            </form>
            <div id="kk-topics-msg" style="font-size:12px;font-weight:700;margin-bottom:8px;color:#15803d;"></div>
            <div id="kk-topics-list" style="display:flex;flex-direction:column;gap:6px;">Lade Themen …</div>
        </div>
    </dialog>

    <script>
    (() => {{
        const artistId = {aid};
        const tabBtns = document.querySelectorAll('[data-kk-tab-btn]');
        const tabPanes = document.querySelectorAll('[data-kk-tab-pane]');
        function switchKkTab(name) {{
            tabPanes.forEach(p => {{ p.style.display = p.dataset.kkTabPane === name ? '' : 'none'; }});
            tabBtns.forEach(b => {{
                const act = b.dataset.kkTabBtn === name;
                b.style.background = act ? '#2563eb' : '#475569';
            }});
            try {{ sessionStorage.setItem('sal_kk_tab_' + artistId, name); }} catch (_) {{}}
        }}
        tabBtns.forEach(b => b.addEventListener('click', () => switchKkTab(b.dataset.kkTabBtn)));
        try {{
            const savedTab = sessionStorage.getItem('sal_kk_tab_' + artistId);
            if (savedTab === 'answered' || savedTab === 'new') switchKkTab(savedTab);
        }} catch (_) {{}}
        const dlg = document.getElementById('kk-topics-modal');
        const listEl = document.getElementById('kk-topics-list');
        const msgEl = document.getElementById('kk-topics-msg');
        const inpEl = document.getElementById('kk-new-topic-name');

        function esc(s) {{
            return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
        }}

        function syncDropdowns(topics) {{
            document.querySelectorAll('select[data-kk-topic-select]').forEach(sel => {{
                const cur = sel.value;
                sel.innerHTML = topics.map(t => `<option value="${{t.id}}">${{esc(t.name)}}</option>`).join('');
                if (topics.some(t => String(t.id) === String(cur))) sel.value = cur;
                else {{
                    const def = topics.find(t => t.is_default);
                    if (def) sel.value = String(def.id);
                }}
            }});
        }}

        async function loadTopics() {{
            const r = await fetch(`/api/kummerkasten/${{artistId}}/topics`, {{ cache: 'no-store' }});
            if (!r.ok) return;
            const d = await r.json();
            const topics = d.topics || [];
            syncDropdowns(topics);
            listEl.innerHTML = topics.map(t => `
                <div style="display:flex;justify-content:space-between;align-items:center;padding:7px 10px;border:1px solid #e2e8f0;border-radius:8px;background:#f8fafc;">
                    <span><strong>${{esc(t.name)}}</strong> ${{t.is_default ? '<small style="color:#64748b;">(Standard)</small>' : ''}}</span>
                    ${{t.is_default ? '' : `<button type="button" class="btn-danger" data-del-topic="${{t.id}}" style="padding:4px 8px;font-size:11px;">🗑</button>`}}
                </div>
            `).join('');
            listEl.querySelectorAll('[data-del-topic]').forEach(btn => {{
                btn.addEventListener('click', async () => {{
                    const fd = new FormData();
                    fd.append('topic_id', btn.dataset.delTopic);
                    const res = await fetch(`/api/kummerkasten/${{artistId}}/topics/delete`, {{ method: 'POST', body: fd }});
                    if (res.ok) {{
                        msgEl.textContent = 'Thema entfernt.';
                        await loadTopics();
                    }}
                }});
            }});
        }}

        document.getElementById('kk-open-topics-btn')?.addEventListener('click', () => {{
            msgEl.textContent = '';
            dlg.showModal();
            loadTopics();
        }});
        document.getElementById('kk-topics-close')?.addEventListener('click', () => dlg.close());
        dlg?.addEventListener('click', ev => {{ if (ev.target === dlg) dlg.close(); }});

        document.getElementById('kk-add-topic-form')?.addEventListener('submit', async ev => {{
            ev.preventDefault();
            const name = (inpEl.value || '').trim();
            if (!name) return;
            const fd = new FormData();
            fd.append('name', name);
            const r = await fetch(`/api/kummerkasten/${{artistId}}/topics`, {{ method: 'POST', body: fd }});
            const d = await r.json();
            if (r.ok && d.ok) {{
                inpEl.value = '';
                msgEl.style.color = '#15803d';
                msgEl.textContent = '✓ Thema hinzugefügt!';
                await loadTopics();
            }} else {{
                msgEl.style.color = '#dc2626';
                msgEl.textContent = d.detail || 'Fehler beim Anlegen.';
            }}
        }});
    }})();
    </script>
    """


MODULE_TOGGLE_JS = r"""(() => {
  if (window.__salKkModuleToggleBound) return;
  window.__salKkModuleToggleBound = true;
  document.addEventListener('change', async (ev) => {
    const cb = ev.target.closest('input[data-kk-module-toggle]');
    if (!cb) return;
    const aid = cb.dataset.kkArtistId;
    const badge = document.querySelector('[data-kk-module-badge]');
    const manageLink = document.querySelector('[data-kk-manage-link]');
    const sideLink = document.querySelector('[data-kk-sidebar-link]');
    const want = cb.checked;
    cb.disabled = true;
    try {
      const fd = new FormData();
      fd.append('enabled', want ? '1' : '0');
      const r = await fetch(`/api/kummerkasten/${encodeURIComponent(aid)}/toggle`, {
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
    """Fügt serverseitig die Modul-Karte unter 'Website-Seiten & Module' und den Sidebar-Link 'Kummerkasten' ein."""
    path = f"/agency/artists/{artist_id}/website"

    # 1. Sidebar-Link "Kummerkasten" direkt nach "Website-News" einfügen
    if f'{path}/kummerkasten' not in body_txt and 'aria-label="Website und Shop verwalten"' in body_txt:
        disp = "" if enabled else ' style="display:none"'
        side_link = f'<a href="{path}/kummerkasten" data-kk-sidebar-link="1"{disp}>Kummerkasten</a>'
        body_txt = re.sub(
            r'(<a href="/agency/website-news\?artist_id=\d+"[^>]*>Website-News</a>)',
            lambda m: m.group(1) + side_link,
            body_txt,
            count=1,
        )

    # 2. Modul-Karte unter "Website-Seiten & Module" (direkt vor "Shop-Anbieter & Print-on-Demand") einfügen
    if "data-kk-module-toggle" not in body_txt and "Website-Seiten &amp; Module" in body_txt:
        checked = " checked" if enabled else ""
        badge = (
            '<span data-kk-module-badge style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>'
            if enabled else
            '<span data-kk-module-badge style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aus</span>'
        )
        manage_disp = "" if enabled else ' style="display:none"'
        card = (
            '<label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer">'
            f'<input type="checkbox" data-kk-module-toggle="1" data-kk-artist-id="{artist_id}"{checked} style="width:18px;height:18px;margin-top:2px">'
            f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">Kummerkasten {badge}</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">Besucher stellen Fragen mit Namen &amp; Thema auf der Website, Künstler antworten im Backpanel.'
            f'<span data-kk-manage-link{manage_disp}> · <a href="{path}/kummerkasten">Kummerkasten verwalten →</a></span>'
            '</small></span></label>'
        )
        marker = '<h2 style="margin:14px 0 0">🛍️ Shop-Anbieter &amp; Print-on-Demand</h2>'
        if marker in body_txt:
            body_txt = body_txt.replace(marker, card + marker, 1)
        script_tag = '<script src="/api/kummerkasten/module-toggle.js?v=2.1.2" defer></script>'
        if script_tag not in body_txt:
            body_txt = body_txt.replace("</body>", script_tag + "</body>", 1) if "</body>" in body_txt else (body_txt + script_tag)

    return body_txt


def _patch_public_nav(body_txt: str, root: str, active: bool = False) -> str:
    """Fügt den Menüpunkt 'Kummerkasten' serverseitig in die öffentliche Künstler-Website-Navigation ein."""
    href = f"{root}/kummerkasten"
    act_attr = ' aria-current="page"' if active else ""
    link = f'<a href="{html.escape(href, quote=True)}"{act_attr}>Kummerkasten</a>'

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


def _install_route_hooks(app, SessionLocal) -> None:
    for route in list(getattr(app.router, "routes", [])):
        rpath = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if "GET" not in methods or not rpath:
            continue
        is_artist_backpanel = rpath.startswith("/agency/artists/{artist_id}/website") or rpath.startswith("/agency/artists/{artist_id}/shop") or rpath == "/agency/website-news"
        is_public_site = rpath in ("/@{slug}", "/@{slug}/{page}", "/@{slug}/impressum")
        if not (is_artist_backpanel or is_public_site):
            continue
        if getattr(route, "_sal_kk_v2_hooked", False):
            continue
        orig_app = getattr(route, "app", None)
        if orig_app is None:
            continue

        def _make_wrapped(wrapped_orig, backpanel_flag, public_flag):
            async def kk_wrapped(scope, receive, send):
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
                                    if backpanel_flag:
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
                                                st = _get_artist_settings(db, aid)
                                                body_txt = _patch_agency_html(body_txt, aid, st["enabled"])
                                            finally:
                                                db.close()
                                    elif public_flag:
                                        m_slug = re.match(r"^/@([^/]+)", req_path)
                                        if m_slug:
                                            slug = urllib.parse.unquote(m_slug.group(1))
                                            db = SessionLocal()
                                            try:
                                                art = _get_artist_by_slug(db, slug)
                                                if art:
                                                    st = _get_artist_settings(db, art["id"])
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

            return kk_wrapped

        route.app = _make_wrapped(orig_app, is_artist_backpanel, is_public_site)
        route._sal_kk_v2_hooked = True


def register_plugin(app, SessionLocal, get_current_user):
    db_init = SessionLocal()
    try:
        ensure_kummerkasten_tables(db_init)
    finally:
        db_init.close()

    _install_route_hooks(app, SessionLocal)

    @router.get("/api/kummerkasten/module-toggle.js")
    def api_kk_module_toggle_js():
        return HTMLResponse(
            content=MODULE_TOGGLE_JS,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @router.post("/api/kummerkasten/{artist_id}/toggle")
    def api_kk_toggle(artist_id: int, enabled: str = Form("0"), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            ensure_kummerkasten_tables(db)
            _ensure_default_topic(db, artist_id)
            want = enabled.strip().lower() in ("1", "true", "yes", "on")
            db.execute(
                text("""
                    INSERT INTO agency_kummerkasten_settings (artist_id, enabled, updated_at)
                    VALUES (:aid, :en, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()
                """),
                {"aid": artist_id, "en": want},
            )
            db.commit()
            return JSONResponse({"ok": True, "enabled": want})
        finally:
            db.close()

    # --- AJAX-Themen-Endpunkte ---
    @router.get("/api/kummerkasten/{artist_id}/topics")
    def api_list_topics(artist_id: int, request: Request):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            return JSONResponse({"ok": True, "topics": _get_topics(db, artist_id)}, headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/api/kummerkasten/{artist_id}/topics")
    def api_add_topic(artist_id: int, name: str = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            clean = name.strip()[:100]
            if not clean:
                raise HTTPException(400, "Bitte einen Themennamen eingeben.")
            _ensure_default_topic(db, artist_id)
            db.execute(
                text(
                    "INSERT INTO agency_kummerkasten_topics (artist_id, name, is_default) "
                    "VALUES (:aid, :name, FALSE) ON CONFLICT (artist_id, name) DO NOTHING"
                ),
                {"aid": artist_id, "name": clean},
            )
            db.commit()
            return JSONResponse({"ok": True, "topics": _get_topics(db, artist_id)})
        finally:
            db.close()

    @router.post("/api/kummerkasten/{artist_id}/topics/delete")
    def api_delete_topic(artist_id: int, topic_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            def_id = _ensure_default_topic(db, artist_id)
            if int(topic_id) == def_id:
                raise HTTPException(400, "Das Standard-Thema 'Sonstiges' kann nicht gelöscht werden.")
            db.execute(
                text("UPDATE agency_kummerkasten_entries SET topic_id = :def_id, topic_name = 'Sonstiges' WHERE artist_id = :aid AND topic_id = :tid"),
                {"def_id": def_id, "aid": artist_id, "tid": int(topic_id)},
            )
            db.execute(
                text("DELETE FROM agency_kummerkasten_topics WHERE id = :tid AND artist_id = :aid AND is_default = FALSE"),
                {"tid": int(topic_id), "aid": artist_id},
            )
            db.commit()
            return JSONResponse({"ok": True, "topics": _get_topics(db, artist_id)})
        finally:
            db.close()

    # --- Backpanel in der Künstler-Website-Verwaltung ---
    @router.get("/agency/artists/{artist_id}/website/kummerkasten", response_class=HTMLResponse)
    def artist_kummerkasten_page(artist_id: int, request: Request, msg: str = ""):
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
            content = _render_artist_kummerkasten_backpanel(artist, db, msg=msg)
            import main as app_main
            return HTMLResponse(app_main.render_layout(user, db, "artists", content), headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/agency/artists/{artist_id}/website/kummerkasten/settings")
    def artist_kk_save_settings(artist_id: int, enabled: str = Form(""), intro_text: str = Form(""), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            ensure_kummerkasten_tables(db)
            _ensure_default_topic(db, artist_id)
            db.execute(
                text("""
                    INSERT INTO agency_kummerkasten_settings (artist_id, enabled, intro_text, updated_at)
                    VALUES (:aid, :en, :intro, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, intro_text = EXCLUDED.intro_text, updated_at = NOW()
                """),
                {"aid": artist_id, "en": bool(enabled), "intro": intro_text.strip()[:500]},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/kummerkasten?msg=Einstellungen+gespeichert", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/kummerkasten/create-self")
    def artist_kk_create_self(
        artist_id: int,
        sender_name: str = Form(...),
        topic_id: int = Form(0),
        question: str = Form(...),
        answer: str = Form(""),
        is_published: str = Form(""),
        request: Request = None,
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            def_id = _ensure_default_topic(db, artist_id)
            tid = int(topic_id) if topic_id else def_id
            trow = db.execute(
                text("SELECT id, name FROM agency_kummerkasten_topics WHERE id = :tid AND artist_id = :aid"),
                {"tid": tid, "aid": artist_id},
            ).fetchone()
            t_id, t_name = (int(trow[0]), str(trow[1])) if trow else (def_id, "Sonstiges")
            ans = answer.strip()[:4000]
            db.execute(
                text("""
                    INSERT INTO agency_kummerkasten_entries
                    (artist_id, topic_id, topic_name, sender_name, question, answer, is_published, is_self_created, answered_at)
                    VALUES (:aid, :tid, :tname, :sname, :q, :a, :pub, TRUE, CASE WHEN :a != '' THEN NOW() ELSE NULL END)
                """),
                {
                    "aid": artist_id,
                    "tid": t_id,
                    "tname": t_name,
                    "sname": sender_name.strip()[:100],
                    "q": question.strip()[:4000],
                    "a": ans,
                    "pub": bool(is_published),
                },
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/kummerkasten?msg=Eigene+Anfrage+erstellt", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/kummerkasten/answer")
    def artist_kk_answer(
        artist_id: int,
        entry_id: int = Form(...),
        topic_id: int = Form(0),
        answer: str = Form(""),
        is_published: str = Form(""),
        request: Request = None,
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            def_id = _ensure_default_topic(db, artist_id)
            tid = int(topic_id) if topic_id else def_id
            trow = db.execute(
                text("SELECT id, name FROM agency_kummerkasten_topics WHERE id = :tid AND artist_id = :aid"),
                {"tid": tid, "aid": artist_id},
            ).fetchone()
            t_id, t_name = (int(trow[0]), str(trow[1])) if trow else (def_id, "Sonstiges")
            ans = answer.strip()[:4000]
            db.execute(
                text("""
                    UPDATE agency_kummerkasten_entries
                    SET topic_id = :tid, topic_name = :tname, answer = :a, is_published = :pub,
                        answered_at = CASE WHEN :a != '' THEN NOW() ELSE answered_at END
                    WHERE id = :eid AND artist_id = :aid
                """),
                {"tid": t_id, "tname": t_name, "a": ans, "pub": bool(is_published), "eid": int(entry_id), "aid": artist_id},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/kummerkasten?msg=Antwort+gespeichert", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/kummerkasten/delete")
    def artist_kk_delete(artist_id: int, entry_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            db.execute(
                text("DELETE FROM agency_kummerkasten_entries WHERE id = :eid AND artist_id = :aid"),
                {"eid": int(entry_id), "aid": artist_id},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/kummerkasten?msg=Anfrage+geloescht", status_code=303)

    # --- Öffentliche Kummerkasten-Seite direkt auf der Künstler-Website (/@{slug}/kummerkasten & Custom-Domain /kummerkasten) ---
    public_router = APIRouter()

    @public_router.get("/@{slug}/kummerkasten", response_class=HTMLResponse)
    def public_artist_kummerkasten(slug: str, request: Request, topic: str = "", sent: int = 0):
        from types import SimpleNamespace
        from modules import agency_artist_website as aw

        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_artist_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            topics = _get_topics(db, art["id"])
            if topic.strip():
                rows = db.execute(
                    text(
                        "SELECT sender_name, topic_name, question, answer, created_at "
                        "FROM agency_kummerkasten_entries "
                        "WHERE artist_id = :aid AND is_published = TRUE AND lower(topic_name) = lower(:t) "
                        "ORDER BY id DESC LIMIT 100"
                    ),
                    {"aid": art["id"], "t": topic.strip()},
                ).fetchall()
            else:
                rows = db.execute(
                    text(
                        "SELECT sender_name, topic_name, question, answer, created_at "
                        "FROM agency_kummerkasten_entries "
                        "WHERE artist_id = :aid AND is_published = TRUE "
                        "ORDER BY id DESC LIMIT 100"
                    ),
                    {"aid": art["id"]},
                ).fetchall()
        finally:
            db.close()

        root = _public_root(request, art["slug"])
        base_kk = f"{root}/kummerkasten"
        aname = art["name"]
        topic_opts = "".join(
            f'<option value="{t["id"]}" {"selected" if t["is_default"] else ""}>{html.escape(t["name"])}</option>'
            for t in topics
        )
        filter_chips = f'<a class="kk-chip{" is-active" if not topic else ""}" href="{base_kk}">Alle Themen</a>' + "".join(
            f'<a class="kk-chip{" is-active" if topic.lower() == t["name"].lower() else ""}" href="{base_kk}?topic={urllib.parse.quote(t["name"])}">{html.escape(t["name"])}</a>'
            for t in topics
        )
        cards = "".join(
            f"""<article class="kk-card">
                <div class="kk-card-head"><strong>{html.escape(str(r[0]))}</strong><span class="kk-tag">{html.escape(str(r[1]))}</span></div>
                <div class="kk-q">{html.escape(str(r[2]))}</div>
                {f'<div class="kk-a"><strong>Antwort von {html.escape(aname)}:</strong><br>{html.escape(str(r[3]))}</div>' if (r[3] or '').strip() else ''}
            </article>"""
            for r in rows
        ) or '<p style="opacity:.75;text-align:center;margin:20px 0;">Noch keine veröffentlichten Beiträge in diesem Thema.</p>'

        sent_box = (
            '<div class="kk-ok">✅ Deine Frage wurde erfolgreich in den Kummerkasten gelegt. Vielen Dank für dein Vertrauen!</div>'
            if sent else ""
        )

        extra_style = """
        .kk-section{max-width:820px;margin:0 auto;padding:12px 0 36px}
        .kk-box{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:22px;margin-bottom:22px}
        .kk-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
        @media(max-width:640px){.kk-grid{grid-template-columns:1fr}}
        .kk-box label{display:flex;flex-direction:column;gap:5px;font-size:13px;font-weight:700}
        .kk-box input,.kk-box select,.kk-box textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.18);background:rgba(15,23,42,0.65);color:inherit;font:inherit}
        .kk-chips{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
        .kk-chip{padding:6px 13px;border-radius:999px;border:1px solid rgba(255,255,255,0.18);text-decoration:none;color:inherit;font-size:12.5px;font-weight:700}
        .kk-chip.is-active{background:var(--accent,#f6b488);color:#111;border-color:transparent}
        .kk-card{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:16px 18px;margin-bottom:12px}
        .kk-card-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px}
        .kk-tag{padding:3px 10px;border-radius:999px;font-size:11.5px;font-weight:700;background:rgba(246,180,136,0.18);color:var(--accent,#f6b488)}
        .kk-q{white-space:pre-wrap;line-height:1.55;font-size:14.5px}
        .kk-a{margin-top:12px;padding:12px 14px;border-radius:10px;background:rgba(34,197,94,0.12);border-left:3px solid #22c55e;white-space:pre-wrap;line-height:1.55;font-size:14px}
        .kk-ok{padding:12px 15px;border-radius:12px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.45);margin-bottom:16px;font-weight:700}
        """

        content = f"""
        <style>{extra_style}</style>
        <section class="kk-section">
            {sent_box}
            <div class="kk-box">
                <h1 style="margin:0 0 8px">💌 Kummerkasten</h1>
                <p style="margin:0 0 18px;opacity:.85;line-height:1.55">{html.escape(settings['intro_text'])}</p>
                <form method="post" action="{base_kk}" style="display:grid;gap:12px">
                    <div class="kk-grid">
                        <label>Dein Name (oder Spitzname) *
                            <input name="sender_name" required maxlength="100" placeholder="z. B. Alex">
                        </label>
                        <label>Thema
                            <select name="topic_id">{topic_opts}</select>
                        </label>
                    </div>
                    <label>Deine Frage / dein Anliegen *
                        <textarea name="question" rows="4" required maxlength="4000" placeholder="Schreib dir von der Seele, was dich beschäftigt …"></textarea>
                    </label>
                    <div><button type="submit" class="button">💌 Frage absenden</button></div>
                </form>
            </div>
            <div class="kk-chips">{filter_chips}</div>
            {cards}
        </section>
        """

        logo_url = f"{root}/bild"
        resp = aw.public_page(
            SimpleNamespace(name=aname),
            root,
            content,
            page="kontakt",
            title=f"Kummerkasten · {aname}",
            description=settings["intro_text"][:160],
            logo=logo_url,
            extra_style=extra_style,
        )
        # Aktiven Menüpunkt von "Kontakt" auf "Kummerkasten" umstellen
        patched_html = resp.body.decode("utf-8").replace(' aria-current="page">Kontakt</a>', '>Kontakt</a>', 1)
        patched_html = _patch_public_nav(patched_html, root, active=True)
        clean_headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
        return HTMLResponse(content=patched_html, status_code=200, headers=clean_headers)

    @public_router.post("/@{slug}/kummerkasten")
    def public_artist_kummerkasten_submit(
        slug: str,
        request: Request,
        sender_name: str = Form(...),
        topic_id: int = Form(0),
        question: str = Form(...),
    ):
        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_artist_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            def_id = _ensure_default_topic(db, art["id"])
            tid = int(topic_id) if topic_id else def_id
            trow = db.execute(
                text("SELECT id, name FROM agency_kummerkasten_topics WHERE id = :tid AND artist_id = :aid"),
                {"tid": tid, "aid": art["id"]},
            ).fetchone()
            t_id, t_name = (int(trow[0]), str(trow[1])) if trow else (def_id, "Sonstiges")
            db.execute(
                text("""
                    INSERT INTO agency_kummerkasten_entries
                    (artist_id, topic_id, topic_name, sender_name, question, answer, is_published, is_self_created)
                    VALUES (:aid, :tid, :tname, :sname, :q, '', FALSE, FALSE)
                """),
                {
                    "aid": art["id"],
                    "tid": t_id,
                    "tname": t_name,
                    "sname": sender_name.strip()[:100],
                    "q": question.strip()[:4000],
                },
            )
            db.commit()
            root = _public_root(request, art["slug"])
        finally:
            db.close()
        return RedirectResponse(f"{root}/kummerkasten?sent=1", status_code=303)

    app.include_router(router)
    # Öffentliche Kummerkasten-Routen VOR /@{slug}/{page} einfügen, damit FastAPI sie zuerst matcht!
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
