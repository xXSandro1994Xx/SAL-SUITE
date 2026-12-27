"""Podcasts- und Episoden-Modul für SAL Videos."""
import re
import secrets
from html import escape
from urllib.parse import quote, urlencode
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from PIL import Image


def install_podcasts(app, database, current, content_channel, channel_role, page, DATA, PREFIX):
    @app.post('/studio/podcasts')
    @app.post('/studio/podcasts/{podcast_id}')
    def save_podcast(request: Request, podcast_id: int = 0, title: str = Form(...), description: str = Form(''), visibility: str = Form('private'), videos: list[str] = Form([]), add_position: str = Form('bottom')):
        user, channel = content_channel(request)
        if not 1 <= len(title.strip()) <= 100 or len(description) > 5000 or visibility not in {'public','private'} or add_position not in {'top','bottom'} or len(videos) != len(set(videos)):
            raise HTTPException(422, 'Ungültige Podcast-Daten.')
        with database() as db:
            db.execute('BEGIN IMMEDIATE')
            available = {r['id'] for r in db.execute('SELECT id FROM videos WHERE channel_id=? AND is_short=0', (channel['id'],))}
            if not set(videos) <= available:
                raise HTTPException(422, 'Bitte nur Videos dieses Kanals auswählen.')
            if podcast_id:
                prior = {r['video_id'] for r in db.execute('SELECT video_id FROM podcast_episodes WHERE podcast_id=?', (podcast_id,))}
                old = [v for v in videos if v in prior]; new = [v for v in videos if v not in prior]
                videos = new + old if add_position == 'top' else old + new
                result = db.execute('UPDATE podcasts SET title=?,description=?,visibility=?,add_position=? WHERE id=? AND channel_id=?', (title.strip(), description, visibility, add_position, podcast_id, channel['id']))
                if not result.rowcount:
                    raise HTTPException(404)
                db.execute('DELETE FROM podcast_episodes WHERE podcast_id=?', (podcast_id,))
            else:
                podcast_id = db.execute('INSERT INTO podcasts(channel_id,title,description,visibility,add_position) VALUES (?,?,?,?,?)', (channel['id'], title.strip(), description, visibility, add_position)).lastrowid
            db.executemany('INSERT INTO podcast_episodes(podcast_id,video_id,position) VALUES (?,?,?)', [(podcast_id, item, pos) for pos, item in enumerate(videos)])
        return RedirectResponse(PREFIX + '/studio/podcasts/' + str(podcast_id), status_code=303)


    @app.post('/api/podcasts/{podcast_id}/cover')
    def upload_podcast_cover(podcast_id: int, request: Request, image: UploadFile = File(...)):
        user, channel = content_channel(request)
        with database() as db:
            podcast = db.execute('SELECT cover FROM podcasts WHERE id=? AND channel_id=?', (podcast_id, channel['id'])).fetchone()
        if not podcast:
            raise HTTPException(404)
        raw = image.file.read(8 * 1024**2 + 1)
        if len(raw) > 8 * 1024**2:
            raise HTTPException(413, 'Das Bild darf h\u00f6chstens 8 MiB gro\u00df sein.')
        from io import BytesIO
        try:
            with Image.open(BytesIO(raw)) as source:
                if source.format not in {'JPEG', 'PNG', 'WEBP'} or source.width * source.height > 40000000:
                    raise ValueError()
                source.thumbnail((1600, 1600))
                encoded = source.convert('RGB')
                folder = DATA / 'images'
                folder.mkdir(exist_ok=True)
                filename = 'podcast-' + secrets.token_hex(16) + '.jpg'
                encoded.save(folder / filename, 'JPEG', quality=88)
        except (OSError, ValueError, Image.DecompressionBombError):
            raise HTTPException(422, 'Bitte ein g\u00fcltiges JPG-, PNG- oder WebP-Bild ausw\u00e4hlen.')
        try:
            with database() as db:
                result = db.execute('UPDATE podcasts SET cover=? WHERE id=? AND channel_id=?', (filename, podcast_id, channel['id']))
                if not result.rowcount:
                    raise HTTPException(404)
        except BaseException:
            (folder / filename).unlink(missing_ok=True)
            raise
        old = podcast['cover']
        if re.fullmatch(r'podcast-[a-f0-9]{32}\.jpg', old):
            (folder / old).unlink(missing_ok=True)
        return JSONResponse({'ok': True})


    def _resolve_accessible_podcast(db, podcast_id: int, user):
        from modules.channel_visibility import require_channel_visibility
        podcast = db.execute(
            'SELECT p.*, c.title AS channel_title, c.name AS channel_name, c.avatar AS channel_avatar, c.user_id AS owner_user_id '
            'FROM podcasts p JOIN channels c ON c.id=p.channel_id WHERE p.id=?',
            (podcast_id,),
        ).fetchone()
        if not podcast:
            raise HTTPException(404, 'Podcast nicht gefunden.')
        require_channel_visibility(db, podcast['channel_id'], user)
        is_owner_or_admin = bool(
            user and (
                user['is_admin']
                or user['id'] == podcast['owner_user_id']
                or channel_role(db, podcast['channel_id'], user['id']) in {'owner', 'admin', 'manager'}
            )
        )
        if podcast['visibility'] != 'public' and not is_owner_or_admin:
            raise HTTPException(404, 'Podcast nicht gefunden.')
        vis_clause = "" if is_owner_or_admin else "AND v.visibility='public'"
        episodes = db.execute(
            f'''SELECT v.*, c.user_id, c.name AS channel_name, c.title AS channel_title,
                       (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + COALESCE(v.view_boost,0) AS view_count
                FROM podcast_episodes e
                JOIN videos v ON v.id=e.video_id
                JOIN channels c ON c.id=v.channel_id
                WHERE e.podcast_id=? {vis_clause}
                ORDER BY e.position, e.video_id''',
            (podcast_id,),
        ).fetchall()
        return podcast, episodes, is_owner_or_admin


    @app.get('/podcasts/{podcast_id}')
    def public_podcast(podcast_id: int, request: Request):
        user = current(request)
        with database() as db:
            podcast, episodes, _ = _resolve_accessible_podcast(db, podcast_id, user)
        from interactions import share_button

        def play_podcast_url(video_id: str = '', extra: dict | None = None) -> str:
            params = {}
            if video_id and episodes and video_id != episodes[0]['id']:
                params['v'] = video_id
            if extra:
                params.update(extra)
            qs = ('?' + urlencode(params)) if params else ''
            return f'{PREFIX}/podcasts/{podcast_id}/play{qs}'

        total_views = sum(int(v['view_count'] or 0) for v in episodes)
        first_thumb = next((v['id'] for v in episodes if v['thumbnail']), None)
        if podcast['cover']:
            hero_cover = f'<img class="pl-hero-cover" src="{PREFIX}/podcasts/{podcast_id}/cover" alt="" style="aspect-ratio:1;object-fit:cover">'
        elif first_thumb:
            hero_cover = f'<img class="pl-hero-cover" src="{PREFIX}/api/videos/{quote(first_thumb)}/thumbnail" alt="">'
        else:
            hero_cover = '<div class="pl-hero-cover pl-hero-placeholder">🎙️</div>'

        ch_name = podcast['channel_title'] or 'Kanal'
        ch_handle = podcast['channel_name'] or ''
        ch_avatar = (
            f'<img class="pl-hero-avatar" src="{PREFIX}/channels/{podcast["channel_id"]}/avatar" alt="">'
            if podcast['channel_avatar']
            else f'<span class="pl-hero-avatar pl-hero-avatar-ph">{escape(ch_name[:1].upper())}</span>'
        )
        ch_link = (
            f'<a class="pl-hero-channel" href="{PREFIX}/@{quote(ch_handle)}">{ch_avatar}<span>{escape(ch_name)}</span></a>'
            if ch_handle else ''
        )
        play_all_btn = (
            f'<a class="pl-play-all" href="{play_podcast_url()}">▶ Alle abspielen</a>'
            f'<a class="pl-shuffle-btn" href="{play_podcast_url("", {"shuffle": "1"})}" title="Zufallswiedergabe">🔀 Zufällig</a>'
            if episodes else ''
        )

        item_cards = []
        for idx, v in enumerate(episodes, 1):
            if v['thumbnail']:
                thumb = f'<img src="{PREFIX}/api/videos/{quote(v["id"])}/thumbnail" alt="" loading="lazy">'
            elif podcast['cover']:
                thumb = f'<img src="{PREFIX}/podcasts/{podcast_id}/cover" alt="" loading="lazy">'
            else:
                thumb = '<div class="pl-item-ph">🎙️</div>'
            url = play_podcast_url(v['id'])
            item_cards.append(
                f'<a class="pl-video-row" href="{url}">'
                f'<span class="pl-row-num">{idx}</span>'
                f'<div class="pl-row-thumb">{thumb}</div>'
                f'<div class="pl-row-meta">'
                f'<strong>{escape(v["title"])}</strong>'
                f'<div class="pl-row-sub"><span class="pl-row-channel">{escape(v["channel_title"])}</span> · {int(v["view_count"] or 0)} Aufrufe · {escape(str(v["created_at"])[:10])}</div>'
                f'</div></a>'
            )

        desc_html = f'<p class="pl-hero-desc">{escape(podcast["description"])}</p>' if (podcast['description'] or '').strip() else ''
        ep_count_label = '1 Folge' if len(episodes) == 1 else f'{len(episodes)} Folgen'
        share_url = f'{PREFIX}/podcasts/{podcast_id}'
        body = f'''<link rel="stylesheet" href="{PREFIX}/watch.css?v=20261208">
        <div class="pl-page-layout">
            <div class="pl-hero-card">
                <a class="pl-hero-cover-link" href="{play_podcast_url() if episodes else "#"}">{hero_cover}</a>
                <h2>{escape(podcast["title"])}</h2>
                {ch_link}
                <div class="pl-hero-stats">🎙️ Podcast · {ep_count_label} · {total_views} Aufrufe</div>
                {desc_html}
                <div class="pl-hero-actions">{play_all_btn}</div>
                <div class="pl-hero-share">{share_button(share_url, podcast["title"])}</div>
            </div>
            <section class="pl-list-column" aria-label="Podcast-Folgen">
                {"".join(item_cards) or '<div class="card"><p>Keine öffentlichen Folgen vorhanden.</p></div>'}
            </section>
        </div>
        <script src="{PREFIX}/watch.js" defer></script>'''
        return page(podcast['title'], body, user['username'] if user else None)


    @app.get('/podcasts/{podcast_id}/play')
    def play_podcast(podcast_id: int, request: Request, v: str = ''):
        user = current(request)
        with database() as db:
            podcast, episodes, _ = _resolve_accessible_podcast(db, podcast_id, user)
            if not episodes:
                return RedirectResponse(f'{PREFIX}/podcasts/{podcast_id}', status_code=302)
            selected_video = next((ep for ep in episodes if ep['id'] == v), episodes[0])
            role = channel_role(db, selected_video['channel_id'], user['id']) if user else None
        privileged = bool(user and not request.session.get('impersonator_id') and user['is_admin'])
        can_edit = privileged or role in {'owner', 'admin', 'uploader'}
        from interactions import render_watch
        body = render_watch(selected_video, user, request, can_edit, forced_podcast_id=podcast_id)
        return page(f"{podcast['title']} · {selected_video['title']}", body, user['username'] if user else None)


    @app.get('/api/podcasts/{podcast_id}/video/{video_id}')
    def podcast_video_json(podcast_id: int, video_id: str, request: Request):
        if not re.fullmatch(r'[a-f0-9]{32}', video_id):
            raise HTTPException(404)
        user = current(request)
        viewer = request.session.setdefault('view_token', secrets.token_hex(16))
        with database() as db:
            podcast, episodes, _ = _resolve_accessible_podcast(db, podcast_id, user)
            video = next((ep for ep in episodes if ep['id'] == video_id), None)
            if not video:
                raise HTTPException(404, 'Folge ist nicht Teil dieses Podcasts.')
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
        idx = next((i for i, ep in enumerate(episodes) if ep['id'] == video_id), 0)
        return JSONResponse({
            'ok': True,
            'id': video_id,
            'playlist_code': str(podcast_id),
            'index': idx + 1,
            'total': len(episodes),
            'playlist_title': podcast['title'],
            'title': video['title'],
            'description': video['description'] or '',
            'created_at': str(video['created_at'])[:10],
            'views': int(views or 0),
            'likes': int(reactions.get(1, 0) + int(video['like_boost'] or 0)),
            'dislikes': int(reactions.get(-1, 0)),
            'my_vote': int(my_vote_row['value']) if my_vote_row else 0,
            'media_url': f'{PREFIX}/media/{video_id}',
            'poster_url': f'{PREFIX}/api/videos/{video_id}/thumbnail' if video['thumbnail'] else (f'{PREFIX}/podcasts/{podcast_id}/cover' if podcast['cover'] else ''),
            'channel_id': int(ch['id']) if ch else int(video['channel_id']),
            'channel_title': ch['title'] if ch else video['channel_title'],
            'channel_name': ch['name'] if ch else video['channel_name'],
            'channel_avatar': f'{PREFIX}/channels/{ch["id"]}/avatar' if ch and ch['avatar'] else '',
            'comment_count': len(comments),
            'comments_html': comments_html,
            'comment_action': f'{PREFIX}/watch/{video_id}/comments',
            'vote_action': f'{PREFIX}/interactions/video/{video_id}/vote',
            'share_url': f'{PREFIX}/podcasts/{podcast_id}/play?v={video_id}',
        })


    @app.get('/podcasts/{podcast_id}/cover')
    def podcast_cover(podcast_id: int, request: Request):
        from modules.channel_visibility import require_channel_visibility
        user = current(request)
        with database() as db:
            podcast = db.execute('SELECT * FROM podcasts WHERE id=?', (podcast_id,)).fetchone()
            if podcast:
                require_channel_visibility(db, podcast['channel_id'], user)
            allowed = podcast and (podcast['visibility'] == 'public' or (user and channel_role(db, podcast['channel_id'], user['id']) in {'owner','admin'}))
        if not allowed or not re.fullmatch(r'podcast-[a-f0-9]{32}\.jpg', podcast['cover']):
            raise HTTPException(404)
        path = DATA / 'images' / podcast['cover']
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type='image/jpeg', headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options':'nosniff'})


    @app.post('/api/podcasts/{podcast_id}/episodes')
    def add_podcast_episode(podcast_id: int, request: Request, video_id: str = Form(...)):
        user, channel = content_channel(request)
        with database() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM podcasts WHERE id=? AND channel_id=?', (podcast_id, channel['id'])).fetchone():
                raise HTTPException(404)
            if not db.execute('SELECT 1 FROM videos WHERE id=? AND channel_id=? AND is_short=0', (video_id, channel['id'])).fetchone():
                raise HTTPException(404)
            db.execute("INSERT OR IGNORE INTO podcast_episodes(podcast_id,video_id,position) SELECT ?,?,CASE WHEN (SELECT add_position FROM podcasts WHERE id=?)='top' THEN COALESCE(MIN(position),0)-1 ELSE COALESCE(MAX(position),-1)+1 END FROM podcast_episodes WHERE podcast_id=?", (podcast_id, video_id, podcast_id, podcast_id))
        return JSONResponse({'ok': True})

