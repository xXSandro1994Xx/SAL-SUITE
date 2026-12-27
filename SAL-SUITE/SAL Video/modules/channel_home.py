"""Konfigurierbare Startseiten-Abschnitte für Kanäle in SAL Videos (Playlists, verlinkte Kanäle, Musik-Veröffentlichungen)."""
import re
from html import escape
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

SECTION_KINDS = {
    "playlist": "Playlist",
    "channels": "Verlinkte Kanäle",
    "music_releases": "Musik-Veröffentlichungen",
}


def ensure_channel_home_tables(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_home_sections (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('playlist', 'channels', 'music_releases')),
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            playlist_id INTEGER,
            position INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_home_section_channels (
            section_id INTEGER NOT NULL,
            target_channel_id INTEGER NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (section_id, target_channel_id)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_channel_home_sections_channel "
        "ON channel_home_sections(channel_id, position, id)"
    )


def render_channel_home_sections(
    db,
    entry,
    playlists,
    playlist_items: Dict[int, list],
    video_card: Callable,
    share_button: Callable,
    linked_music_html: str,
    label_releases_html: str,
    prefix: str,
    is_owner: bool,
    has_trailer: bool,
) -> str:
    """Rendert ausschließlich konfigurierte Abschnitte (Playlists, verlinkte Kanäle, Musik-Veröffentlichungen) – keine allgemeine Videoliste."""
    ensure_channel_home_tables(db)
    sections = db.execute(
        "SELECT * FROM channel_home_sections WHERE channel_id=? ORDER BY position, id",
        (entry["id"],),
    ).fetchall()

    playlists_by_id = {int(p["id"]): p for p in playlists}
    used_playlist_ids = set()
    blocks: List[str] = []

    def _render_playlist_block(playlist, custom_title: str = "", custom_desc: str = "") -> str:
        raw_videos = playlist_items.get(playlist["id"], [])
        if not raw_videos:
            return ""
        pid = int(playlist["id"])
        from modules.playlists import get_playlist_public_code
        pl_code = get_playlist_public_code(db, pid)
        items = []
        for idx, v in enumerate(raw_videos):
            card_html = video_card(v)
            # Watch-Links innerhalb einer Playlist-Sektion direkt unter dem kurzen Playlist-Code öffnen (/playlist/{code})
            watch_path = f'{prefix}/watch/{v["id"]}'
            target_url = f'{prefix}/playlist/{pl_code}' if idx == 0 else f'{prefix}/playlist/{pl_code}?v={v["id"]}'
            card_html = card_html.replace(f'href="{watch_path}"', f'href="{target_url}"')
            items.append(card_html)
        title = (custom_title or "").strip() or playlist["title"]
        desc = (custom_desc or "").strip() if custom_desc is not None and custom_desc.strip() else (playlist["description"] or "")
        playlist_url = f'{prefix}/playlists/public/{pid}'
        play_all_url = f'{prefix}/playlist/{pl_code}'
        desc_html = f"<p>{escape(desc)}</p>" if desc else ""
        return (
            f'<section class="channel-playlist">'
            f'<div class="channel-section-head"><div><h2><a href="{playlist_url}">{escape(title)}</a></h2>{desc_html}</div>'
            f'<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
            f'<a class="button" href="{play_all_url}">▶ Alle abspielen</a>'
            f'{share_button(playlist_url, title)}</div></div>'
            f'<div class="channel-shelf">{"".join(items)}</div></section>'
        )

    for sec in sections:
        kind = sec["kind"]
        if kind == "playlist":
            pid = sec["playlist_id"]
            if pid and int(pid) in playlists_by_id:
                used_playlist_ids.add(int(pid))
                rendered = _render_playlist_block(playlists_by_id[int(pid)], sec["title"], sec["description"])
                if rendered:
                    blocks.append(rendered)
        elif kind == "channels":
            targets = db.execute(
                """
                SELECT c.id, c.name, c.title, c.avatar, c.subscriber_boost,
                       (SELECT count(*) FROM channel_subscriptions s WHERE s.channel_id=c.id) +
                       (SELECT count(*) FROM channel_profile_subscriptions s WHERE s.channel_id=c.id) AS sub_count
                FROM channel_home_section_channels sc
                JOIN channels c ON c.id = sc.target_channel_id
                WHERE sc.section_id = ?
                ORDER BY sc.position, c.title COLLATE NOCASE
                """,
                (sec["id"],),
            ).fetchall()
            if targets:
                cards = []
                for ch in targets:
                    subs = int(ch["sub_count"] or 0) + int(ch["subscriber_boost"] or 0)
                    av = (
                        f'<img class="linked-channel-avatar" src="{prefix}/channels/{ch["id"]}/avatar" alt="">'
                        if ch["avatar"]
                        else f'<span class="linked-channel-avatar linked-channel-placeholder">{escape((ch["title"] or "?")[:1].upper())}</span>'
                    )
                    cards.append(
                        f'<a class="linked-channel-card" href="{prefix}/@{quote(ch["name"], safe="")}">'
                        f'{av}<strong>{escape(ch["title"])}</strong>'
                        f'<small>@{escape(ch["name"])}</small>'
                        f'<small>{subs} Abos</small></a>'
                    )
                title = (sec["title"] or "").strip() or "Verlinkte Kanäle"
                desc_html = f'<p>{escape(sec["description"])}</p>' if (sec["description"] or "").strip() else ""
                blocks.append(
                    f'<section class="channel-playlist channel-linked-section">'
                    f'<h2>{escape(title)}</h2>{desc_html}'
                    f'<div class="linked-channels-grid">{"".join(cards)}</div></section>'
                )
        elif kind == "music_releases":
            music_body = linked_music_html or label_releases_html
            if music_body:
                title = (sec["title"] or "").strip() or "Musik-Veröffentlichungen"
                desc_html = f'<p class="channel-section-desc">{escape(sec["description"])}</p>' if (sec["description"] or "").strip() else ""
                if re.search(r'<section class="music-release-section"[^>]*><h2>[^<]*</h2>', music_body):
                    rendered_music = re.sub(
                        r'(<section class="music-release-section"[^>]*>)<h2>[^<]*</h2>',
                        lambda m: f'{m.group(1)}<h2>{escape(title)}</h2>{desc_html}',
                        music_body,
                        count=1,
                    )
                    blocks.append(f'<div class="channel-music-home-section">{rendered_music}</div>')
                else:
                    blocks.append(
                        f'<section class="channel-playlist channel-music-home-section">'
                        f'<h2>{escape(title)}</h2>{desc_html}{music_body}</section>'
                    )

    # Bestehende Playlists mit show_on_home=1, die noch nicht explizit in channel_home_sections stehen, weiter anzeigen
    for playlist in playlists:
        if not playlist["show_on_home"] or int(playlist["id"]) in used_playlist_ids:
            continue
        rendered = _render_playlist_block(playlist)
        if rendered:
            blocks.append(rendered)

    styles = """<style>
    .channel-section-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
    .linked-channels-grid{display:flex;gap:16px;overflow-x:auto;padding:12px 0 18px}
    .linked-channel-card{flex:0 0 165px;display:flex;flex-direction:column;align-items:center;text-align:center;gap:6px;padding:14px 12px;border:1px solid #e5e7eb;border-radius:14px;background:#f8fafc;color:inherit;transition:transform .15s,border-color .15s}
    .linked-channel-card:hover{transform:translateY(-2px);border-color:#94a3b8}
    .linked-channel-avatar{width:76px;height:76px;border-radius:50%;object-fit:cover;display:grid;place-items:center}
    .linked-channel-placeholder{background:#6850a6;color:#fff;font-size:28px;font-weight:700}
    .linked-channel-card strong{font-size:14px;line-height:1.25;overflow-wrap:anywhere}
    .linked-channel-card small{color:#64748b;font-size:12px}
    .channel-home-empty{margin:22px 0;padding:22px;border:1px dashed #cbd5e1;border-radius:14px;color:#475569;text-align:center}
    </style>"""

    if not blocks and not has_trailer:
        if is_owner:
            empty = (
                f'<div class="channel-home-empty">'
                f'<p>Auf deiner Startseite sind noch keine Abschnitte eingerichtet. '
                f'Füge Playlists, verlinkte Kanäle oder Musik-Veröffentlichungen hinzu.</p>'
                f'<p><a class="button" href="{prefix}/studio/home">Startseiten-Abschnitte verwalten</a></p></div>'
            )
        else:
            empty = (
                f'<div class="channel-home-empty">'
                f'<p>Dieser Kanal hat auf der Startseite noch keine Abschnitte eingerichtet. '
                f'<a href="{prefix}/@{quote(entry["name"], safe="")}?view=videos">Alle Videos ansehen →</a></p></div>'
            )
        return styles + empty

    return styles + "".join(blocks)


def install_channel_home_routes(
    app,
    database,
    current,
    active_channel,
    require_channel_role,
    studio_tabs,
    page,
    prefix: str,
):
    def _require_owner_channel(request: Request):
        user = current(request)
        if not user:
            return None, None
        selected = active_channel(request, user)
        if not selected:
            return user, None
        require_channel_role(selected, {"owner", "admin", "manager"})
        return user, selected

    @app.get("/studio/home")
    def studio_home_manage(request: Request):
        user, selected = _require_owner_channel(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        if not selected:
            return RedirectResponse(prefix + "/channels", status_code=303)

        with database() as db:
            ensure_channel_home_tables(db)
            sections = db.execute(
                "SELECT * FROM channel_home_sections WHERE channel_id=? ORDER BY position, id",
                (selected["id"],),
            ).fetchall()
            playlists = db.execute(
                "SELECT id, title FROM playlists WHERE channel_id=? ORDER BY position, id",
                (selected["id"],),
            ).fetchall()
            all_channels = db.execute(
                "SELECT id, name, title FROM channels WHERE id <> ? ORDER BY title COLLATE NOCASE, id",
                (selected["id"],),
            ).fetchall()
            linked_map: Dict[int, set] = {}
            for row in db.execute(
                "SELECT section_id, target_channel_id FROM channel_home_section_channels"
            ).fetchall():
                linked_map.setdefault(int(row["section_id"]), set()).add(int(row["target_channel_id"]))

        pl_options_empty = "".join(
            f'<option value="{p["id"]}">{escape(p["title"])}</option>' for p in playlists
        )
        ch_checks_new = "".join(
            f'<label style="display:inline-flex;align-items:center;gap:6px;margin:4px 8px 4px 0;padding:5px 9px;border:1px solid #cbd5e1;border-radius:8px">'
            f'<input type="checkbox" name="channel_ids" value="{c["id"]}" style="width:auto;margin:0"> '
            f'{escape(c["title"])} <small>(@{escape(c["name"])})</small></label>'
            for c in all_channels
        )

        rows_html = ""
        for sec in sections:
            sid = sec["id"]
            kind = sec["kind"]
            fid = f"home-sec-{sid}"
            extra_editor = ""
            if kind == "playlist":
                opts = "".join(
                    f'<option value="{p["id"]}" {"selected" if sec["playlist_id"] == p["id"] else ""}>{escape(p["title"])}</option>'
                    for p in playlists
                )
                extra_editor = f'<label>Playlist<select form="{fid}" name="playlist_id">{opts or "<option value=0>Keine Playlist vorhanden</option>"}</select></label>'
            elif kind == "channels":
                chosen = linked_map.get(sid, set())
                checks = "".join(
                    f'<label style="display:inline-flex;align-items:center;gap:5px;margin:3px 6px 3px 0;font-size:13px">'
                    f'<input form="{fid}" type="checkbox" name="channel_ids" value="{c["id"]}" {"checked" if c["id"] in chosen else ""} style="width:auto;margin:0"> '
                    f'{escape(c["title"])} (@{escape(c["name"])})</label>'
                    for c in all_channels
                )
                extra_editor = (
                    f'<details><summary>Verlinkte Kanäle ({len(chosen)} ausgewählt)</summary>'
                    f'<div style="padding:8px 0">{checks or "<small>Keine weiteren Kanäle vorhanden.</small>"}</div></details>'
                )
            else:
                extra_editor = "<small>Zeigt verknüpfte SAL-Music-Veröffentlichungen des Künstlers/Labels.</small>"

            rows_html += (
                f'<tr draggable="true" data-id="{sid}">'
                f'<td><div class="studio-row-actions"><span aria-hidden="true">☰</span>'
                f'<button type="button" data-move="up" aria-label="Nach oben">↑</button>'
                f'<button type="button" data-move="down" aria-label="Nach unten">↓</button></div></td>'
                f'<td><strong>{escape(SECTION_KINDS.get(kind, kind))}</strong></td>'
                f'<td><form id="{fid}" method="post" action="{prefix}/studio/home/sections/{sid}"></form>'
                f'<input form="{fid}" name="title" maxlength="100" value="{escape(sec["title"], quote=True)}" placeholder="Abschnittstitel">'
                f'<input form="{fid}" name="description" maxlength="300" value="{escape(sec["description"], quote=True)}" placeholder="Optionale Kurzbeschreibung" style="margin-top:6px"></td>'
                f'<td>{extra_editor}</td>'
                f'<td><div class="studio-row-actions">'
                f'<button form="{fid}" type="submit">Speichern</button>'
                f'<form method="post" action="{prefix}/studio/home/sections/{sid}/delete" onsubmit="return confirm(\'Abschnitt wirklich entfernen?\')">'
                f'<button type="submit" style="background:#b91c1c;color:#fff">Löschen</button></form></div></td></tr>'
            )

        body = f"""
        <section class="card">
            <h2>Startseiten-Abschnitte</h2>
            <p>Auf der Startseite deines Kanals werden keine allgemeinen Videolisten mehr angezeigt, sondern nur dein Trailer sowie die hier eingerichteten Abschnitte (Playlists, verlinkte Kanäle und Musik-Veröffentlichungen).</p>
            <p><a class="button" href="{prefix}/@{quote(selected['name'], safe='')}">↗ Kanal-Startseite ansehen</a></p>

            <details open style="margin:16px 0;padding:16px;border:1px solid #cbd5e1;border-radius:12px">
                <summary style="cursor:pointer;font-weight:700">＋ Neuen Abschnitt zur Startseite hinzufügen</summary>
                <form method="post" action="{prefix}/studio/home/sections" style="margin-top:12px">
                    <label>Abschnittstyp
                        <select name="kind" id="home-sec-kind">
                            <option value="playlist">Playlist</option>
                            <option value="channels">Verlinkte Kanäle</option>
                            <option value="music_releases">Musik-Veröffentlichungen</option>
                        </select>
                    </label>
                    <label>Überschrift (optional bei Playlist)<input name="title" maxlength="100" placeholder="z. B. Empfohlene Kanäle oder Musik-Veröffentlichungen"></label>
                    <label>Kurzbeschreibung (optional)<input name="description" maxlength="300" placeholder="Kurzer Hinweistext"></label>
                    <div id="home-field-playlist">
                        <label>Playlist auswählen
                            <select name="playlist_id">{pl_options_empty or '<option value="0">Noch keine Playlist angelegt</option>'}</select>
                        </label>
                    </div>
                    <div id="home-field-channels" hidden>
                        <p style="margin:10px 0 4px;font-weight:600">Kanäle zum Verlinken auswählen:</p>
                        <div>{ch_checks_new or '<small>Keine weiteren Kanäle vorhanden.</small>'}</div>
                    </div>
                    <button type="submit" style="margin-top:12px">Abschnitt hinzufügen</button>
                </form>
            </details>

            <h3>Aktive Abschnitte ({len(sections)})</h3>
            <div class="studio-table-wrap">
                <table class="studio-table">
                    <thead><tr><th>Reihenfolge</th><th>Typ</th><th>Titel &amp; Beschreibung</th><th>Inhalt</th><th>Aktionen</th></tr></thead>
                    <tbody id="home-section-order">{rows_html}</tbody>
                </table>
            </div>
            {'' if sections else '<p>Noch keine eigenen Abschnitte angelegt. Bestehende Playlists mit Startseiten-Häkchen erscheinen weiterhin automatisch.</p>'}
            <div class="studio-row-actions" style="margin-top:12px">
                <button type="button" id="save-home-order">Reihenfolge speichern</button>
                <span id="home-order-status" role="status"></span>
            </div>
        </section>
        <script>
        (() => {{
            const kind = document.getElementById('home-sec-kind');
            const fPl = document.getElementById('home-field-playlist');
            const fCh = document.getElementById('home-field-channels');
            const syncFields = () => {{
                fPl.hidden = kind.value !== 'playlist';
                fCh.hidden = kind.value !== 'channels';
            }};
            kind.addEventListener('change', syncFields);
            syncFields();

            const list = document.getElementById('home-section-order');
            let dragged;
            list.addEventListener('dragstart', e => {{ dragged = e.target.closest('tr'); }});
            list.addEventListener('dragover', e => {{
                e.preventDefault();
                const target = e.target.closest('tr');
                if (target && dragged && target !== dragged) list.insertBefore(dragged, target);
            }});
            list.addEventListener('click', e => {{
                const btn = e.target.closest('[data-move]');
                if (!btn) return;
                const row = btn.closest('tr');
                if (btn.dataset.move === 'up' && row.previousElementSibling) list.insertBefore(row, row.previousElementSibling);
                if (btn.dataset.move === 'down' && row.nextElementSibling) list.insertBefore(row.nextElementSibling, row);
            }});
            document.getElementById('save-home-order').onclick = async () => {{
                const fd = new FormData();
                fd.set('order', [...list.children].map(x => x.dataset.id).join(','));
                const r = await fetch('{prefix}/studio/home/reorder', {{ method: 'POST', body: fd }});
                document.getElementById('home-order-status').textContent = r.ok ? 'Reihenfolge gespeichert.' : 'Speichern fehlgeschlagen.';
            }};
        }})();
        </script>
        """
        return page("Startseite verwalten", studio_tabs("home") + body, user["username"])

    @app.post("/studio/home/sections")
    def create_home_section(
        request: Request,
        kind: str = Form(...),
        title: str = Form(""),
        description: str = Form(""),
        playlist_id: int = Form(0),
        channel_ids: List[int] = Form(default=[]),
    ):
        user, selected = _require_owner_channel(request)
        if not user:
            raise HTTPException(401)
        if not selected:
            raise HTTPException(403)
        if kind not in SECTION_KINDS:
            raise HTTPException(422, "Ungültiger Abschnittstyp.")
        clean_title = title.strip()[:100]
        clean_desc = description.strip()[:300]

        with database() as db:
            ensure_channel_home_tables(db)
            pl_ref = None
            if kind == "playlist":
                pl = db.execute(
                    "SELECT id, title FROM playlists WHERE id=? AND channel_id=?",
                    (playlist_id, selected["id"]),
                ).fetchone()
                if not pl:
                    raise HTTPException(422, "Bitte eine gültige Playlist auswählen.")
                pl_ref = int(pl["id"])
                if not clean_title:
                    clean_title = pl["title"]
            elif kind == "channels":
                if not clean_title:
                    clean_title = "Verlinkte Kanäle"
            elif kind == "music_releases":
                if not clean_title:
                    clean_title = "Musik-Veröffentlichungen"

            pos = db.execute(
                "SELECT COALESCE(MAX(position), 0) + 1 FROM channel_home_sections WHERE channel_id=?",
                (selected["id"],),
            ).fetchone()[0]
            sid = db.execute(
                "INSERT INTO channel_home_sections (channel_id, kind, title, description, playlist_id, position) VALUES (?,?,?,?,?,?)",
                (selected["id"], kind, clean_title, clean_desc, pl_ref, pos),
            ).lastrowid

            if kind == "channels" and channel_ids:
                valid = {
                    int(r["id"])
                    for r in db.execute("SELECT id FROM channels WHERE id <> ?", (selected["id"],)).fetchall()
                }
                clean_ids = [int(cid) for cid in dict.fromkeys(channel_ids) if int(cid) in valid]
                db.executemany(
                    "INSERT OR IGNORE INTO channel_home_section_channels (section_id, target_channel_id, position) VALUES (?,?,?)",
                    [(sid, cid, idx) for idx, cid in enumerate(clean_ids)],
                )
        return RedirectResponse(prefix + "/studio/home", status_code=303)

    @app.post("/studio/home/sections/{section_id}")
    def update_home_section(
        section_id: int,
        request: Request,
        title: str = Form(""),
        description: str = Form(""),
        playlist_id: int = Form(0),
        channel_ids: List[int] = Form(default=[]),
    ):
        user, selected = _require_owner_channel(request)
        if not user:
            raise HTTPException(401)
        if not selected:
            raise HTTPException(403)
        with database() as db:
            ensure_channel_home_tables(db)
            sec = db.execute(
                "SELECT * FROM channel_home_sections WHERE id=? AND channel_id=?",
                (section_id, selected["id"]),
            ).fetchone()
            if not sec:
                raise HTTPException(404)
            clean_title = title.strip()[:100]
            clean_desc = description.strip()[:300]
            pl_ref = sec["playlist_id"]
            if sec["kind"] == "playlist":
                pl = db.execute(
                    "SELECT id, title FROM playlists WHERE id=? AND channel_id=?",
                    (playlist_id, selected["id"]),
                ).fetchone()
                if not pl:
                    raise HTTPException(422, "Ungültige Playlist.")
                pl_ref = int(pl["id"])
                if not clean_title:
                    clean_title = pl["title"]
            db.execute(
                "UPDATE channel_home_sections SET title=?, description=?, playlist_id=? WHERE id=? AND channel_id=?",
                (clean_title, clean_desc, pl_ref, section_id, selected["id"]),
            )
            if sec["kind"] == "channels":
                db.execute("DELETE FROM channel_home_section_channels WHERE section_id=?", (section_id,))
                valid = {
                    int(r["id"])
                    for r in db.execute("SELECT id FROM channels WHERE id <> ?", (selected["id"],)).fetchall()
                }
                clean_ids = [int(cid) for cid in dict.fromkeys(channel_ids) if int(cid) in valid]
                db.executemany(
                    "INSERT OR IGNORE INTO channel_home_section_channels (section_id, target_channel_id, position) VALUES (?,?,?)",
                    [(section_id, cid, idx) for idx, cid in enumerate(clean_ids)],
                )
        return RedirectResponse(prefix + "/studio/home", status_code=303)

    @app.post("/studio/home/sections/{section_id}/delete")
    def delete_home_section(section_id: int, request: Request):
        user, selected = _require_owner_channel(request)
        if not user:
            raise HTTPException(401)
        if not selected:
            raise HTTPException(403)
        with database() as db:
            ensure_channel_home_tables(db)
            cur = db.execute(
                "DELETE FROM channel_home_sections WHERE id=? AND channel_id=?",
                (section_id, selected["id"]),
            )
            if cur.rowcount:
                db.execute("DELETE FROM channel_home_section_channels WHERE section_id=?", (section_id,))
        return RedirectResponse(prefix + "/studio/home", status_code=303)

    @app.post("/studio/home/reorder")
    def reorder_home_sections(request: Request, order: str = Form("")):
        user, selected = _require_owner_channel(request)
        if not user:
            raise HTTPException(401)
        if not selected:
            raise HTTPException(403)
        if len(order) > 10000 or (order and not re.fullmatch(r"\d+(,\d+)*", order)):
            raise HTTPException(422)
        ids = [int(x) for x in order.split(",")] if order else []
        with database() as db:
            ensure_channel_home_tables(db)
            existing = {
                int(r["id"])
                for r in db.execute("SELECT id FROM channel_home_sections WHERE channel_id=?", (selected["id"],))
            }
            if len(ids) != len(set(ids)) or set(ids) != existing:
                raise HTTPException(409)
            for pos, sid in enumerate(ids):
                db.execute(
                    "UPDATE channel_home_sections SET position=? WHERE id=? AND channel_id=?",
                    (pos, sid, selected["id"]),
                )
        return JSONResponse({"ok": True})
