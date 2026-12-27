"""Delegated controls for the browser studio and its private telephone desk."""
import re
import time
from html import escape
from threading import Lock

from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field


def ensure_live_control_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS channel_live_control (
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('director','phone')),
        PRIMARY KEY (channel_id,user_id,role))""")


class StudioState(BaseModel):
    guests: dict[str, str] = Field(default_factory=dict, max_length=20)
    invite: str = Field(default='', max_length=300)


def install_live_control(app, database, current, require_live_channel, channel_role, page, prefix):
    studios = {}
    lock = Lock()

    def authorize(request, channel_id, role):
        user = current(request)
        if not user:
            raise HTTPException(403)
        with database() as db:
            channel = db.execute('SELECT title FROM channels WHERE id=?', (channel_id,)).fetchone()
            channel_access = {'owner', 'admin', 'moderator'} if role == 'phone' else {'owner', 'admin'}
            platform_admin = bool(user['is_admin'] or request.session.get('admin_until',0)>time.time())
            if role == 'moderation':
                channel_access = {'owner','admin','moderator'}
            granted = channel and ((role == 'moderation' and platform_admin) or channel_role(db, channel_id, user['id']) in channel_access or
                db.execute('SELECT 1 FROM channel_live_control WHERE channel_id=? AND user_id=? AND role=?',
                           (channel_id, user['id'], role)).fetchone())
        if not granted:
            raise HTTPException(403, 'Dieser Arbeitsplatz wurde dir nicht freigegeben.')
        return user, channel['title']

    def authorize_cohost(request, channel_id):
        user = current(request)
        if not user:
            raise HTTPException(403)
        with database() as db:
            row = db.execute("SELECT id,cohost_id FROM channel_co_streams WHERE host_id=? AND accepted_by=? AND expires>?",
                             (channel_id, user["id"], int(time.time()))).fetchone()
            if not row or channel_role(db, row["cohost_id"], user["id"]) not in {"owner", "admin"}:
                raise HTTPException(403)
            from modules.co_stream import require_co_stream_participant
            require_co_stream_participant(db, channel_id, "guest-co-" + row["id"], user)
        return user

    def render(title, content, user):
        response = page(title, f'<section class="card">{content}</section>', user['username'])
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.get('/studio/live/crew')
    def crew(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(403)
        with database() as db:
            rows = db.execute("""SELECT c.id,c.title,g.role FROM channel_live_control g
                JOIN channels c ON c.id=g.channel_id WHERE g.user_id=? ORDER BY c.title,g.role""", (user['id'],)).fetchall()
        links = ''.join(f'<li><a href="{prefix}/studio/live/crew/{row["id"]}/{row["role"]}">'
                        f'{escape(row["title"])} · {"Regie" if row["role"] == "director" else "Telefonzentrale"}</a></li>'
                        for row in rows)
        return render('Live-Team', '<ul>' + (links or '<li>Keine freigegebenen Arbeitsplätze.</li>') + '</ul>', user)

    @app.get('/studio/live/crew/{channel_id}')
    def manage(channel_id: int, request: Request):
        user, channel = require_live_channel(request, channel_id)
        authorize(request, channel_id, 'director')
        base = f'{prefix}/studio/live/crew/{channel_id}'
        with database() as db:
            grants = db.execute("""SELECT g.user_id,g.role,u.username FROM channel_live_control g
                                   JOIN users u ON u.id=g.user_id WHERE g.channel_id=? ORDER BY u.username,g.role""",
                                (channel_id,)).fetchall()
        entries = ''.join(f'<li><form method="post" action="{base}/revoke">'
                          f'{escape(row["username"])} · {"Regie" if row["role"] == "director" else "Telefonzentrale"} '
                          f'<input type="hidden" name="user_id" value="{row["user_id"]}">'
                          f'<input type="hidden" name="role" value="{row["role"]}"><button>Entziehen</button></form></li>'
                          for row in grants)
        return render('Live-Team · ' + channel['title'], f'''
          <p><a class="button" href="{base}/director">Regie öffnen</a>
          <a class="button" href="{base}/phone">Telefonzentrale öffnen</a></p>
          <form method="post" action="{base}/grant">
            <label>SAL-Videos-Benutzername<input name="username" required maxlength="80"></label>
            <label>Arbeitsplatz<select name="role"><option value="director">Regie</option>
              <option value="phone">Telefonzentrale</option></select></label>
            <button>Freigeben</button>
          </form><ul>{entries}</ul>''', user)

    @app.post('/studio/live/crew/{channel_id}/grant')
    def grant(channel_id: int, request: Request, username: str = Form(...), role: str = Form(...)):
        require_live_channel(request, channel_id)
        authorize(request, channel_id, 'director')
        if role not in {'director', 'phone'}:
            raise HTTPException(422)
        with database() as db:
            target = db.execute("SELECT id FROM users WHERE LOWER(username)=LOWER(?) AND status='active'",
                                (username.strip(),)).fetchone()
            if not target:
                raise HTTPException(404, 'Benutzer nicht gefunden.')
            db.execute('INSERT INTO channel_live_control VALUES (?,?,?) ON CONFLICT DO NOTHING',
                       (channel_id, target['id'], role))
            label = 'Regie' if role == 'director' else 'Telefonzentrale'
            db.execute('INSERT INTO notifications(user_id,message,target_url) VALUES (?,?,?)',
                       (target['id'], f'Du hast Zugriff auf die Live-{label}.', f'{prefix}/studio/live/crew/{channel_id}/{role}'))
        return RedirectResponse(f'{prefix}/studio/live/crew/{channel_id}', status_code=303)

    @app.post('/studio/live/crew/{channel_id}/revoke')
    def revoke(channel_id: int, request: Request, user_id: int = Form(...), role: str = Form(...)):
        require_live_channel(request, channel_id)
        authorize(request, channel_id, 'director')
        with database() as db:
            db.execute('DELETE FROM channel_live_control WHERE channel_id=? AND user_id=? AND role=?',
                       (channel_id, user_id, role))
        with lock:
            studio = studios.get(channel_id)
            if studio:
                studio['commands'] = [item for item in studio['commands'] if item['user_id'] != user_id]
        return RedirectResponse(f'{prefix}/studio/live/crew/{channel_id}', status_code=303)

    @app.get('/studio/live/crew/{channel_id}/{role}')
    def desk(channel_id: int, role: str, request: Request, fragment: bool = False, host: bool = False):
        if role not in {'director', 'phone', 'moderation'}:
            raise HTTPException(404)
        user, title = authorize(request, channel_id, role)
        if host:
            require_live_channel(request, channel_id)
        limit = 16 if role == 'phone' else 0
        supervisor = bool(user['is_admin'] or request.session.get('admin_until',0)>time.time())
        markup = f'<div data-live-crew="{role}" data-supervisor="{int(supervisor)}" data-channel-id="{channel_id}" data-line-limit="{limit}" data-phone-host="{int(host)}"></div>'
        if fragment:
            return HTMLResponse(markup, headers={'Cache-Control': 'private, no-store'})
        return render(('Regie' if role == 'director' else 'Telefonzentrale') + ' · ' + title, f'''
            {markup}
            <script src="{prefix}/live-crew.js" defer></script>''', user)

    @app.post('/api/live/crew/{channel_id}/phone-lines')
    def save_phone_lines(channel_id: int, request: Request, lines: int = Form(..., ge=1, le=16)):
        require_live_channel(request, channel_id)
        authorize(request, channel_id, 'phone')
        with database() as db:
            db.execute('''INSERT INTO channel_phone_limits(channel_id,line_limit) VALUES (?,?)
                ON CONFLICT(channel_id) DO UPDATE SET line_limit=excluded.line_limit''', (channel_id, lines))
        return {'lines': lines}

    @app.get('/api/live/crew/{channel_id}/status')
    def status(channel_id: int, request: Request, cohost: bool = False, moderation: bool = False):
        if cohost:
            authorize_cohost(request, channel_id)
        else:
            authorize(request, channel_id, "moderation" if moderation else "director")
        with lock:
            studio = studios.get(channel_id)
            online = bool(studio and studio['expires'] > time.monotonic())
            guests = studio['guests'] if online else {}
            invite = studio['invite'] if online and not cohost else ''
        return JSONResponse({'online': online, 'guests': guests, 'invite': invite}, headers={'Cache-Control': 'no-store'})

    @app.post('/api/live/crew/{channel_id}/command')
    def command(channel_id: int, request: Request, action: str = Form(...), value: str = Form(''), cohost: bool = False, moderation: bool = False):
        guest_controls = {'mute', 'unmute', 'hide_video', 'show_video'}
        layouts = {'grid', 'host_focus', 'duo_bottom', 'duo_right', 'focus'}
        if cohost:
            user = authorize_cohost(request, channel_id)
            if action not in layouts | guest_controls:
                raise HTTPException(403)
        else:
            user, _ = authorize(request, channel_id, 'moderation' if moderation else 'director')
        moderation_actions = {'program_mute','program_sound','blackout','restore_picture','warning','image_overlay','release_host'}
        if action in moderation_actions:
            if not moderation or cohost:
                raise HTTPException(403)
            if action=='release_host' and not (user['is_admin'] or request.session.get('admin_until',0)>time.time()):
                raise HTTPException(403)
            if action=='image_overlay' and value and not re.fullmatch(r'https://[^\s]{1,1000}',value):
                raise HTTPException(422)
            if action=='warning' and len(value)>180:
                raise HTTPException(422)
        guest_actions = guest_controls | {'focus', 'kick', 'guest_on', 'guest_off'}
        allowed = layouts | guest_actions | {'grid', 'host_focus', 'camera', 'overlay_on', 'overlay_off',
                                   'contact_on', 'contact_off', 'invite'}
        if action not in allowed | moderation_actions or (action in guest_actions and not re.fullmatch(r'[A-Za-z0-9_-]{4,64}', value)):
            raise HTTPException(422)
        with lock:
            studio = studios.get(channel_id)
            if not studio or studio['expires'] <= time.monotonic():
                raise HTTPException(409, 'Das Browser-Studio ist nicht bereit.')
            if action in guest_actions and value not in studio['guests']:
                raise HTTPException(404, 'Der Gast ist nicht mehr auf der Bühne.')
            if len(studio['commands']) >= 12:
                raise HTTPException(429)
            studio['commands'].append({'action': action, 'value': value[:1024], 'user_id': user['id']})
        return {'queued': True}

    @app.post('/api/live/crew/{channel_id}/takeover')
    def takeover(channel_id: int, request: Request):
        user,_ = authorize(request,channel_id,'moderation')
        if not (user['is_admin'] or request.session.get('admin_until',0)>time.time()):
            raise HTTPException(403)
        with lock:
            studio=studios.get(channel_id)
            if studio and studio['expires']>time.monotonic():
                studio['commands']=[{'action':'release_host','value':'','user_id':user['id']}]
        request.session['live_takeover']={'channel':channel_id,'expires':int(time.time())+7200}
        return {'studio':prefix+'/studio/live'}

    @app.post('/studio/live/leave-takeover')
    def leave_takeover(request: Request):
        request.session.pop('live_takeover',None)
        return RedirectResponse(prefix+'/studio',status_code=303)

    @app.post('/api/live/crew/{channel_id}/exchange')
    def exchange(channel_id: int, request: Request, state: StudioState):
        require_live_channel(request, channel_id)
        if request.session.get('impersonator_id'):
            raise HTTPException(403)
        now = time.monotonic()
        with lock:
            expired = [key for key, entry in studios.items() if entry['expires'] <= now]
            for key in expired:
                del studios[key]
            previous = studios.get(channel_id)
            commands = previous['commands'] if previous else []
            invite = state.invite if re.fullmatch(r'/(?:SALVideos/)?live/guest/\d+/[A-Za-z0-9_-]+', state.invite) else ''
            studios[channel_id] = {'expires': now + 8, 'guests': {k[:64]: v[:80] for k, v in state.guests.items()}, 'invite': invite,
                                   'commands': []}
        return JSONResponse({'commands': commands}, headers={'Cache-Control': 'no-store'})

    return authorize
