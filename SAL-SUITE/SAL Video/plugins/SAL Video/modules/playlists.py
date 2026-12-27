"""Playlisten- und Freigabe-Modul für SAL Videos."""
import re
import secrets
from html import escape
from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from urllib.parse import quote, urlencode


def _new_playlist_code(db) -> str:
    for _ in range(20):
        code = secrets.token_hex(6)
        if not db.execute('SELECT 1 FROM playlists WHERE public_code=?', (code,)).fetchone():
            return code
    return secrets.token_hex(8)


def ensure_playlist_public_codes(db) -> None:
    cols = {row['name'] for row in db.execute('PRAGMA table_info(playlists)')}
    if 'public_code' not in cols:
        db.execute("ALTER TABLE playlists ADD COLUMN public_code TEXT NOT NULL DEFAULT ''")
    missing = db.execute("SELECT id FROM playlists WHERE public_code IS NULL OR public_code=''").fetchall()
    for row in missing:
        db.execute('UPDATE playlists SET public_code=? WHERE id=?', (_new_playlist_code(db), row['id']))
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS playlist_public_code_idx ON playlists(public_code) WHERE public_code <> ''")


def get_playlist_public_code(db, playlist_id: int) -> str:
    ensure_playlist_public_codes(db)
    row = db.execute('SELECT public_code FROM playlists WHERE id=?', (playlist_id,)).fetchone()
    if not row:
        return str(playlist_id)
    code = (row['public_code'] or '').strip()
    if not code:
        code = _new_playlist_code(db)
        db.execute('UPDATE playlists SET public_code=? WHERE id=?', (code, playlist_id))
    return code


def install_playlists(
    app,
    database,
    current,
    active_channel,
    require_channel_role,
    owned_playlist,
    studio_tabs,
    page,
    PREFIX,
):
    @app.get('/playlists/manage')
    def playlists_manage(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse(PREFIX + '/login', status_code=303)
        selected = active_channel(request, user)
        if not selected:
            return RedirectResponse(PREFIX + '/channels', status_code=303)
        require_channel_role(selected, {'owner', 'admin', 'manager'})
        with database() as db:
            rows = db.execute('''SELECT playlists.*, (SELECT count(*) FROM playlist_videos WHERE playlist_id=playlists.id) AS video_count
                                 FROM playlists WHERE channel_id=? ORDER BY position,id''', (selected['id'],)).fetchall()
        items = ''.join(f'<tr draggable="true" data-id="{p["id"]}"><td><div class="studio-row-actions"><span aria-hidden="true">☰</span><button type="button" data-move="up" aria-label="{escape(p["title"], quote=True)} nach oben">↑</button><button type="button" data-move="down" aria-label="{escape(p["title"], quote=True)} nach unten">↓</button></div></td><td><strong>{escape(p["title"])}</strong><p>{escape(p["description"][:150])}</p></td><td>{p["video_count"]}</td><td><input style="width:auto" form="playlist-home" type="checkbox" name="playlist_ids" value="{p["id"]}" {"checked" if p["show_on_home"] else ""} aria-label="{escape(p["title"], quote=True)} auf der Startseite anzeigen"></td><td><a class="button" href="{PREFIX}/playlists/{p["id"]}/edit">Bearbeiten</a></td></tr>' for p in rows)
        body = f'''<section class="card"><h2>Playlists</h2><form method="post" action="{PREFIX}/playlists"><label>Titel<input name="title" maxlength="100" required></label><button>Playlist erstellen</button></form><p>Reihenfolge mit den Pfeilen oder durch Ziehen ändern und speichern. Nur ausgewählte Playlists mit öffentlichen Videos erscheinen auf der Kanal-Startseite.</p><div class="studio-table-wrap"><table class="studio-table"><thead><tr><th>Reihenfolge</th><th>Playlist</th><th>Videos</th><th>Startseite</th><th>Aktionen</th></tr></thead><tbody id="playlist-order">{items}</tbody></table></div>{'' if rows else '<p>Noch keine Playlists vorhanden.</p>'}<div class="studio-row-actions"><button type="button" id="save-order">Reihenfolge speichern</button><form id="playlist-home" method="post" action="{PREFIX}/playlists/home"><button>Startseiten-Auswahl speichern</button></form></div><p id="order-status" role="status"></p></section><script>const list=document.querySelector('#playlist-order');let dragged;list.addEventListener('dragstart',e=>{{dragged=e.target.closest('tr')}});list.addEventListener('dragover',e=>{{e.preventDefault();const target=e.target.closest('tr');if(target&&dragged&&target!==dragged)list.insertBefore(dragged,target)}});list.addEventListener('click',e=>{{const button=e.target.closest('[data-move]');if(!button)return;const row=button.closest('tr');if(button.dataset.move==='up'&&row.previousElementSibling)list.insertBefore(row,row.previousElementSibling);if(button.dataset.move==='down'&&row.nextElementSibling)list.insertBefore(row.nextElementSibling,row);button.focus()}});document.querySelector('#save-order').onclick=async()=>{{const f=new FormData();f.set('order',[...list.children].map(x=>x.dataset.id).join(','));try{{const r=await fetch('{PREFIX}/playlists/reorder',{{method:'POST',body:f}});document.querySelector('#order-status').textContent=r.ok?'Gespeichert.':'Speichern fehlgeschlagen (HTTP '+r.status+').'}}catch(error){{console.error(error);document.querySelector('#order-status').textContent='Verbindung unterbrochen.'}}}};</script>'''
        return page('Kanalverwaltung', studio_tabs('playlists') + body, user['username'])

    @app.post('/playlists')
    def create_playlist(request: Request, title: str = Form(...)):
        user = current(request)
        if not user:
            raise HTTPException(401)
        if not 1 <= len(title.strip()) <= 100:
            raise HTTPException(422)
        channel = active_channel(request, user)
        with database() as db:
            ensure_playlist_public_codes(db)
            pos = db.execute('SELECT COALESCE(MAX(position),0)+1 FROM playlists WHERE channel_id=?', (channel['id'],)).fetchone()[0]
            code = _new_playlist_code(db)
            playlist_id = db.execute(
                'INSERT INTO playlists(channel_id,title,position,public_code) VALUES (?,?,?,?)',
                (channel['id'], title.strip(), pos, code),
            ).lastrowid
        return RedirectResponse(f'{PREFIX}/playlists/{playlist_id}/edit', status_code=303)

    @app.post('/playlists/reorder')
    def reorder_playlists(request: Request, order: str = Form('')):
        user = current(request)
        if not user:
            raise HTTPException(401)
        channel = active_channel(request, user)
        if len(order) > 10000 or (order and not re.fullmatch(r'\d+(,\d+)*', order)):
            raise HTTPException(422)
        ids = [int(x) for x in order.split(',')] if order else []
        with database() as db:
            existing = {r['id'] for r in db.execute('SELECT id FROM playlists WHERE channel_id=?', (channel['id'],))}
            if len(ids) != len(set(ids)) or set(ids) != existing:
                raise HTTPException(409)
            for pos, pid in enumerate(ids):
                db.execute('UPDATE playlists SET position=? WHERE id=? AND channel_id=?', (pos, pid, channel['id']))
        return JSONResponse({'ok': True})

    @app.post('/playlists/home')
    def set_home_playlists(request: Request, playlist_ids: list[int] = Form([])):
        user = current(request)
        if not user:
            raise HTTPException(401)
        channel = active_channel(request, user)
        if not channel:
            raise HTTPException(403, 'Bitte zuerst einen Kanal auswählen.')
        if len(playlist_ids) > 10000 or len(playlist_ids) != len(set(playlist_ids)):
            raise HTTPException(422, 'Ungültige Playlist-Auswahl.')
        with database() as db:
            existing = {row['id'] for row in db.execute('SELECT id FROM playlists WHERE channel_id=?', (channel['id'],))}
            if not set(playlist_ids) <= existing:
                raise HTTPException(403, 'Die Playlist gehört nicht zum ausgewählten Kanal.')
            db.execute('UPDATE playlists SET show_on_home=0 WHERE channel_id=?', (channel['id'],))
            db.executemany('UPDATE playlists SET show_on_home=1 WHERE id=? AND channel_id=?',
                           [(playlist_id, channel['id']) for playlist_id in playlist_ids])
        return RedirectResponse(PREFIX + '/playlists/manage', status_code=303)

    @app.get('/playlists/{playlist_id}/edit')
    def edit_playlist(playlist_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        with database() as db:
            playlist = owned_playlist(db, playlist_id, user)
            videos = db.execute('SELECT v.*,p.position FROM videos v LEFT JOIN playlist_videos p ON p.video_id=v.id AND p.playlist_id=? WHERE v.channel_id=? ORDER BY p.position IS NULL,p.position,v.created_at DESC', (playlist_id,playlist['channel_id'])).fetchall()
            included = {r['video_id'] for r in db.execute('SELECT video_id FROM playlist_videos WHERE playlist_id=?', (playlist_id,))}
        def playlist_choice(v):
            return f'<label draggable="true" data-order-item data-title="{escape(v["title"], quote=True)}" data-date="{escape(v["created_at"], quote=True)}"><input style="width:auto;display:inline" type="checkbox" name="videos" value="{v["id"]}" {"checked" if v["id"] in included else ""}> {escape(v["title"])}</label>'
        choices = ''.join(playlist_choice(v) for v in videos if v['id'] in included)
        available = ''.join(playlist_choice(v) for v in videos if v['id'] not in included)
        from interactions import share_button
        share = share_button(f'{PREFIX}/shared-playlists/{playlist["share_token"]}', playlist['title']) if playlist['share_token'] else ''
        action = 'disable' if playlist['share_token'] else 'enable'
        label = 'Freigabe beenden' if playlist['share_token'] else 'Freigabelink erstellen'
        body = f'''<div class="card"><a href="{PREFIX}/playlists/manage">← Playlists</a><form method="post" action="{PREFIX}/playlists/{playlist_id}/edit"><label>Titel<input name="title" maxlength="100" value="{escape(playlist["title"], quote=True)}" required></label><label>Beschreibung<textarea name="description" maxlength="4000">{escape(playlist["description"])}</textarea></label><label>Neue Videos einf&#252;gen<select name="add_position"><option value="bottom">Unten</option><option value="top" {"selected" if playlist["add_position"] == "top" else ""}>Oben</option></select></label><h2>Videos in dieser Playlist</h2><p>Videos lassen sich durch Ziehen verschieben oder durch Entfernen des H&#228;kchens entfernen.</p><label>Sortieren<select data-order-sort><option value="manual">Manuell</option><option value="date">Upload-Datum</option><option value="az">Titel A-Z</option><option value="za">Titel Z-A</option></select></label><div data-order-list data-playlist-selected>{choices}</div><details data-playlist-add><summary>Videos hinzuf&#252;gen</summary><p>W&#228;hle weitere Videos aus deinem Kanal:</p><div data-playlist-available>{available or "<p>Keine weiteren Videos verf&#252;gbar.</p>"}</div></details><button>Speichern</button></form><hr><p>Jeder mit dem Freigabelink kann die Playlist und ihre öffentlichen Videos ansehen. Ist die Playlist auf der Kanal-Startseite sichtbar, bleibt sie dort auch nach dem Beenden dieses Freigabelinks öffentlich.</p>{share}<form method="post" action="{PREFIX}/playlists/{playlist_id}/sharing"><button name="action" value="{action}">{label}</button></form></div><script src="{PREFIX}/watch.js" defer></script>'''
        return page('Playlist bearbeiten', body, user['username'])

    @app.post('/playlists/{playlist_id}/sharing')
    def playlist_sharing(playlist_id: int, request: Request, action: str = Form(...)):
        user = current(request)
        if not user:
            raise HTTPException(401)
        if action not in {'enable', 'disable'}:
            raise HTTPException(422, 'Ungültige Aktion.')
        with database() as db:
            owned_playlist(db, playlist_id, user)
            if action == 'enable':
                db.execute('UPDATE playlists SET share_token=COALESCE(share_token,?) WHERE id=?',
                           (secrets.token_urlsafe(32), playlist_id))
            else:
                db.execute('UPDATE playlists SET share_token=NULL WHERE id=?', (playlist_id,))
        return RedirectResponse(f'{PREFIX}/playlists/{playlist_id}/edit', status_code=303)

    def render_shared_playlist(request, playlist, share_url, share_token: str = ''):
        from modules.channel_visibility import require_channel_visibility
        user = current(request)
        with database() as db:
            require_channel_visibility(db, playlist['channel_id'], user)
            pl_code = get_playlist_public_code(db, playlist['id'])
            videos = db.execute('''SELECT v.id,v.title,v.thumbnail,v.created_at,v.is_short,
                                          c.title AS channel_title,c.name AS channel_name,
                                          (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + COALESCE(v.view_boost,0) AS view_count
                                   FROM playlist_videos pv
                                   JOIN videos v ON v.id=pv.video_id
                                   JOIN channels c ON c.id=v.channel_id
                                   WHERE pv.playlist_id=? AND v.visibility='public'
                                     AND (c.channel_visibility<>'private' OR c.user_id=?) ORDER BY pv.position''',
                                (playlist['id'], user['id'] if user else 0)).fetchall()
            owner_channel = db.execute('SELECT id,name,title,avatar FROM channels WHERE id=?', (playlist['channel_id'],)).fetchone()
        from interactions import share_button

        def watch_playlist_url(video_id: str = '', extra: dict | None = None) -> str:
            params = {}
            if video_id and videos and video_id != videos[0]['id']:
                params['v'] = video_id
            if share_token:
                params['token'] = share_token
            if extra:
                params.update(extra)
            qs = ('?' + urlencode(params)) if params else ''
            return f'{PREFIX}/playlist/{quote(pl_code)}{qs}'

        total_views = sum(int(v['view_count'] or 0) for v in videos)
        first_thumb = next((v['id'] for v in videos if v['thumbnail']), None)
        hero_cover = (
            f'<img class="pl-hero-cover" src="{PREFIX}/api/videos/{quote(first_thumb)}/thumbnail" alt="">'
            if first_thumb
            else '<div class="pl-hero-cover pl-hero-placeholder">▶</div>'
        )
        ch_name = owner_channel['title'] if owner_channel else 'Kanal'
        ch_handle = owner_channel['name'] if owner_channel else ''
        ch_avatar = (
            f'<img class="pl-hero-avatar" src="{PREFIX}/channels/{owner_channel["id"]}/avatar" alt="">'
            if owner_channel and owner_channel['avatar']
            else f'<span class="pl-hero-avatar pl-hero-avatar-ph">{escape(ch_name[:1].upper())}</span>'
        )
        ch_link = (
            f'<a class="pl-hero-channel" href="{PREFIX}/@{quote(ch_handle)}">{ch_avatar}<span>{escape(ch_name)}</span></a>'
            if ch_handle else ''
        )
        play_all_btn = (
            f'<a class="pl-play-all" href="{watch_playlist_url()}">▶ Alle abspielen</a>'
            f'<a class="pl-shuffle-btn" href="{watch_playlist_url("", {"shuffle": "1"})}" title="Zufallswiedergabe">🔀 Zufällig</a>'
            if videos else ''
        )

        item_cards = []
        for idx, v in enumerate(videos, 1):
            thumb = (
                f'<img src="{PREFIX}/api/videos/{quote(v["id"])}/thumbnail" alt="" loading="lazy">'
                if v['thumbnail']
                else '<div class="pl-item-ph">▶</div>'
            )
            url = watch_playlist_url(v['id'])
            item_cards.append(
                f'<a class="pl-video-row" href="{url}">'
                f'<span class="pl-row-num">{idx}</span>'
                f'<div class="pl-row-thumb">{thumb}</div>'
                f'<div class="pl-row-meta">'
                f'<strong>{escape(v["title"])}</strong>'
                f'<div class="pl-row-sub"><span class="pl-row-channel">{escape(v["channel_title"])}</span> · {int(v["view_count"] or 0)} Aufrufe · {escape(v["created_at"][:10])}</div>'
                f'</div></a>'
            )

        desc_html = f'<p class="pl-hero-desc">{escape(playlist["description"])}</p>' if (playlist['description'] or '').strip() else ''
        video_count_label = '1 Video' if len(videos) == 1 else f'{len(videos)} Videos'
        body = f'''<link rel="stylesheet" href="{PREFIX}/watch.css?v=20261208">
        <div class="pl-page-layout">
            <div class="pl-hero-card">
                <a class="pl-hero-cover-link" href="{watch_playlist_url() if videos else "#"}">{hero_cover}</a>
                <h2>{escape(playlist["title"])}</h2>
                {ch_link}
                <div class="pl-hero-stats">Playlist · {video_count_label} · {total_views} Aufrufe</div>
                {desc_html}
                <div class="pl-hero-actions">{play_all_btn}</div>
                <div class="pl-hero-share">{share_button(share_url, playlist["title"])}</div>
            </div>
            <section class="pl-list-column" aria-label="Playlist-Videos">
                {"".join(item_cards) or '<div class="card"><p>Keine öffentlichen Videos in dieser Playlist.</p></div>'}
            </section>
        </div>
        <script src="{PREFIX}/watch.js" defer></script>'''
        user = current(request)
        response = page(playlist['title'], body, user['username'] if user else None)
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def _resolve_accessible_playlist(db, playlist_ref: str, user, token: str):
        from modules.channel_home import ensure_channel_home_tables
        ensure_channel_home_tables(db)
        ensure_playlist_public_codes(db)
        ref = str(playlist_ref or '').strip()
        if re.fullmatch(r'[a-f0-9]{12,16}', ref):
            playlist = db.execute(
                'SELECT p.*, c.title AS channel_title, c.name AS channel_name, c.user_id AS owner_user_id '
                'FROM playlists p JOIN channels c ON c.id=p.channel_id WHERE p.public_code=?',
                (ref,),
            ).fetchone()
        elif re.fullmatch(r'[0-9]{1,10}', ref):
            playlist = db.execute(
                'SELECT p.*, c.title AS channel_title, c.name AS channel_name, c.user_id AS owner_user_id '
                'FROM playlists p JOIN channels c ON c.id=p.channel_id WHERE p.id=?',
                (int(ref),),
            ).fetchone()
        else:
            playlist = None
        if not playlist:
            raise HTTPException(404, 'Playlist nicht gefunden.')
        playlist_id = int(playlist['id'])
        from modules.channel_visibility import require_channel_visibility
        require_channel_visibility(db, playlist['channel_id'], user)
        is_owner_or_admin = bool(
            user and (
                user['is_admin']
                or user['id'] == playlist['owner_user_id']
                or db.execute(
                    'SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',
                    (playlist['channel_id'], user['id']),
                ).fetchone()
            )
        )
        has_home_section = bool(
            db.execute(
                "SELECT 1 FROM channel_home_sections WHERE kind='playlist' AND playlist_id=?",
                (playlist_id,),
            ).fetchone()
        )
        valid_token = bool(token and playlist['share_token'] and secrets.compare_digest(token, playlist['share_token']))
        if not (playlist['show_on_home'] or has_home_section or valid_token or is_owner_or_admin):
            raise HTTPException(404, 'Playlist nicht gefunden.')
        visibility_clause = "" if is_owner_or_admin else "AND v.visibility='public'"
        items = db.execute(
            f'''SELECT v.*, c.user_id, c.name AS channel_name, c.title AS channel_title
                FROM playlist_videos pv
                JOIN videos v ON v.id=pv.video_id
                JOIN channels c ON c.id=v.channel_id
                WHERE pv.playlist_id=? AND (c.channel_visibility<>'private' OR c.user_id=?) {visibility_clause}
                ORDER BY pv.position''',
            (playlist_id, user['id'] if user else 0),
        ).fetchall()
        if not items:
            raise HTTPException(404, 'Keine Videos in dieser Playlist.')
        return playlist, items, is_owner_or_admin, valid_token

    @app.get('/playlist/{playlist_ref}')
    def play_playlist(playlist_ref: str, request: Request, v: str = '', token: str = ''):
        user = current(request)
        with database() as db:
            playlist, items, is_owner_or_admin, _ = _resolve_accessible_playlist(db, playlist_ref, user, token.strip())
            pl_code = get_playlist_public_code(db, int(playlist['id']))
            if playlist_ref != pl_code:
                qs = str(request.url.query)
                return RedirectResponse(f'{PREFIX}/playlist/{quote(pl_code)}' + (f'?{qs}' if qs else ''), status_code=302)
            selected_video = next((it for it in items if it['id'] == v), items[0])
            role = None
            if user:
                if user['id'] == selected_video['user_id']:
                    role = 'owner'
                else:
                    row = db.execute('SELECT role FROM channel_members WHERE channel_id=? AND user_id=?', (selected_video['channel_id'], user['id'])).fetchone()
                    role = row['role'] if row else None
        privileged = bool(user and not request.session.get('impersonator_id') and user['is_admin'])
        can_edit = privileged or role in {'owner', 'admin', 'uploader'}
        from interactions import render_watch
        body = render_watch(selected_video, user, request, can_edit, forced_playlist_id=int(playlist['id']))
        return page(f"{playlist['title']} · {selected_video['title']}", body, user['username'] if user else None)

    @app.get('/api/playlists/{playlist_ref}/video/{video_id}')
    def playlist_video_json(playlist_ref: str, video_id: str, request: Request, token: str = ''):
        if not re.fullmatch(r'[a-f0-9]{32}', video_id):
            raise HTTPException(404)
        user = current(request)
        viewer = request.session.setdefault('view_token', secrets.token_hex(16))
        with database() as db:
            playlist, items, is_owner_or_admin, _ = _resolve_accessible_playlist(db, playlist_ref, user, token.strip())
            pl_code = get_playlist_public_code(db, int(playlist['id']))
            video = next((it for it in items if it['id'] == video_id), None)
            if not video:
                raise HTTPException(404, 'Video ist nicht Teil dieser Playlist.')
            db.execute("INSERT OR IGNORE INTO video_views(video_id,viewer,day) VALUES (?,?,date('now'))", (video_id, viewer))
            views = db.execute(
                'SELECT (SELECT count(*) FROM video_views WHERE video_id=videos.id) + COALESCE(view_boost,0) FROM videos WHERE id=?',
                (video_id,),
            ).fetchone()[0]
            reactions = dict(db.execute('SELECT value,count(*) FROM video_reactions WHERE video_id=? GROUP BY value', (video_id,)).fetchall())
            my_vote_row = db.execute('SELECT value FROM video_reactions WHERE video_id=? AND user_id=?', (video_id, user['id'])).fetchone() if user else None
            comments = db.execute(
                '''SELECT c.*,u.username,ch.name AS channel_name,ch.title AS channel_title,ch.avatar AS channel_avatar,
                   (SELECT count(*) FROM comment_reactions r WHERE r.comment_id=c.id AND r.value=1) AS likes,
                   (SELECT count(*) FROM comment_reactions r WHERE r.comment_id=c.id AND r.value=-1) AS dislikes,
                   COALESCE((SELECT value FROM comment_reactions r WHERE r.comment_id=c.id AND r.user_id=?),0) AS my_vote
                   FROM video_comments c JOIN users u ON u.id=c.user_id LEFT JOIN channels ch ON ch.id=c.channel_id
                   WHERE c.video_id=? ORDER BY c.id''',
                (user['id'] if user else None, video_id),
            ).fetchall()
            ch = db.execute('SELECT id, name, title, avatar FROM channels WHERE id=?', (video['channel_id'],)).fetchone()
        from interactions import render_comment
        children = {}
        for c in comments:
            children.setdefault(c['parent_id'], []).append(c)
        comments_html = ''.join(render_comment(c, user, children, video_channel_id=video['channel_id'], request=request) for c in reversed(children.get(None, [])))
        idx = next((i for i, it in enumerate(items) if it['id'] == video_id), 0)
        return JSONResponse({
            'ok': True,
            'id': video_id,
            'playlist_code': pl_code,
            'index': idx + 1,
            'total': len(items),
            'playlist_title': playlist['title'],
            'title': video['title'],
            'description': video['description'] or '',
            'created_at': str(video['created_at'])[:10],
            'views': int(views or 0),
            'likes': int(reactions.get(1, 0) + int(video['like_boost'] or 0)),
            'dislikes': int(reactions.get(-1, 0)),
            'my_vote': int(my_vote_row['value']) if my_vote_row else 0,
            'media_url': f'{PREFIX}/media/{video_id}',
            'poster_url': f'{PREFIX}/api/videos/{video_id}/thumbnail' if video['thumbnail'] else '',
            'channel_id': int(ch['id']) if ch else int(video['channel_id']),
            'channel_title': ch['title'] if ch else video['channel_title'],
            'channel_name': ch['name'] if ch else video['channel_name'],
            'channel_avatar': f'{PREFIX}/channels/{ch["id"]}/avatar' if ch and ch['avatar'] else '',
            'comment_count': len(comments),
            'comments_html': comments_html,
            'comment_action': f'{PREFIX}/watch/{video_id}/comments',
            'vote_action': f'{PREFIX}/interactions/video/{video_id}/vote',
            'share_url': f'{PREFIX}/playlist/{pl_code}',
        })

    @app.get('/shared-playlists/{token}')
    def shared_playlist(token: str, request: Request):
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            raise HTTPException(404, 'Playlist nicht gefunden.')
        with database() as db:
            playlist = db.execute('SELECT * FROM playlists WHERE share_token=?', (token,)).fetchone()
        if not playlist:
            raise HTTPException(404, 'Playlist nicht gefunden.')
        return render_shared_playlist(request, playlist, PREFIX + '/shared-playlists/' + token, share_token=token)

    @app.get('/playlists/public/{playlist_id}')
    def public_channel_playlist(playlist_id: int, request: Request):
        with database() as db:
            from modules.channel_home import ensure_channel_home_tables
            ensure_channel_home_tables(db)
            playlist = db.execute('''SELECT * FROM playlists p WHERE p.id=?
                                     AND (p.show_on_home=1 OR EXISTS (SELECT 1 FROM channel_home_sections s WHERE s.kind='playlist' AND s.playlist_id=p.id))
                                     AND EXISTS (SELECT 1 FROM playlist_videos pv JOIN videos v ON v.id=pv.video_id
                                                 WHERE pv.playlist_id=p.id AND v.visibility='public')''', (playlist_id,)).fetchone()
        if not playlist:
            raise HTTPException(404, 'Playlist nicht gefunden.')
        return render_shared_playlist(request, playlist, f'{PREFIX}/playlists/public/{playlist_id}')

    @app.post('/playlists/{playlist_id}/edit')
    def save_playlist(playlist_id: int, request: Request, title: str = Form(...), description: str = Form(''), videos: list[str] = Form([]), add_position: str = Form('bottom')):
        user = current(request)
        if not user:
            raise HTTPException(401)
        if not 1 <= len(title.strip()) <= 100 or len(description) > 4000 or len(videos) != len(set(videos)) or add_position not in {'top','bottom'}:
            raise HTTPException(422)
        with database() as db:
            playlist = owned_playlist(db, playlist_id, user)
            available = {r['id'] for r in db.execute('SELECT id FROM videos WHERE channel_id=?', (playlist['channel_id'],))}
            if not set(videos) <= available:
                raise HTTPException(422)
            prior = {r['video_id'] for r in db.execute('SELECT video_id FROM playlist_videos WHERE playlist_id=?', (playlist_id,))}
            old = [v for v in videos if v in prior]; new = [v for v in videos if v not in prior]
            videos = new + old if add_position == 'top' else old + new
            db.execute('UPDATE playlists SET title=?,description=?,add_position=? WHERE id=?', (title.strip(), description.strip(), add_position, playlist_id))
            db.execute('DELETE FROM playlist_videos WHERE playlist_id=?', (playlist_id,))
            db.executemany('INSERT INTO playlist_videos(playlist_id,video_id,position) VALUES (?,?,?)', [(playlist_id, v, i) for i, v in enumerate(videos)])
        return RedirectResponse(PREFIX + '/playlists/manage', status_code=303)

