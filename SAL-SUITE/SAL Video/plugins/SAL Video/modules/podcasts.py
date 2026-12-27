"""Podcasts- und Episoden-Modul für SAL Videos."""
import re
import secrets
from html import escape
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


    @app.get('/podcasts/{podcast_id}')
    def public_podcast(podcast_id: int, request: Request):
        from modules.channel_visibility import require_channel_visibility
        user = current(request)
        with database() as db:
            podcast = db.execute("SELECT * FROM podcasts WHERE id=? AND visibility='public'", (podcast_id,)).fetchone()
            if not podcast:
                raise HTTPException(404)
            require_channel_visibility(db, podcast['channel_id'], user)
            episodes = db.execute("SELECT v.id,v.title FROM podcast_episodes e JOIN videos v ON v.id=e.video_id WHERE e.podcast_id=? AND v.visibility='public' ORDER BY e.position,e.video_id", (podcast_id,)).fetchall()
        rows = ''.join(f'<li><a href="{PREFIX}/watch/{v["id"]}">{escape(v["title"])}</a></li>' for v in episodes)
        image = f'<img src="{PREFIX}/podcasts/{podcast_id}/cover" alt="" style="width:min(240px,100%);border-radius:12px">' if podcast['cover'] else ''
        return page(podcast['title'], f'<section class="card">{image}<p style="white-space:pre-wrap">{escape(podcast["description"])}</p><h2>Folgen</h2><ol>{rows or "<li>Keine &ouml;ffentlichen Folgen vorhanden.</li>"}</ol></section>', user['username'] if user else None)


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

