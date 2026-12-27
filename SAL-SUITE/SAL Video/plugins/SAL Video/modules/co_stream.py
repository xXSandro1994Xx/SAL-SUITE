"""Co-host invitations and discovery for one shared SAL Videos broadcast."""

import re
import secrets
import time
from html import escape
from urllib.parse import quote

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse


def ensure_co_stream_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS channel_co_streams (
        id TEXT PRIMARY KEY, host_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        cohost_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        accepted_by INTEGER, expires INTEGER NOT NULL, CHECK (host_id <> cohost_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS channel_co_stream_host ON channel_co_streams(host_id)")
    db.execute("CREATE INDEX IF NOT EXISTS channel_co_stream_cohost ON channel_co_streams(cohost_id)")


def public_co_stream(db, channel_id):
    return db.execute("""SELECT x.*, h.name AS host_name, h.title AS host_title,
                                c.name AS cohost_name, c.title AS cohost_title,
                                s.title AS stream_title, s.description
        FROM channel_co_streams x
        JOIN channels h ON h.id=x.host_id AND h.channel_visibility='public'
        JOIN channels c ON c.id=x.cohost_id AND c.channel_visibility='public'
        JOIN channel_live_settings s ON s.channel_id=h.id AND s.enabled=1 AND s.live_public=1
        WHERE (x.host_id=? OR x.cohost_id=?) AND x.accepted_by IS NOT NULL AND x.expires>?
          AND NOT EXISTS (SELECT 1 FROM channel_club_live p WHERE p.channel_id=h.id)
        """, (channel_id, channel_id, int(time.time()))).fetchone()


def require_co_stream_participant(db, channel_id, participant_id, user):
    if not participant_id.startswith('guest-co-'):
        return
    invitation_id = participant_id.removeprefix('guest-co-')
    if not user or not db.execute("""SELECT 1 FROM channel_co_streams x
            JOIN channels h ON h.id=x.host_id AND h.channel_visibility='public'
            JOIN channels c ON c.id=x.cohost_id AND c.channel_visibility='public'
            WHERE x.id=? AND x.host_id=? AND x.accepted_by=? AND x.expires>?
              AND NOT EXISTS (SELECT 1 FROM channel_club_live p WHERE p.channel_id=x.host_id)""",
            (invitation_id, channel_id, user['id'], int(time.time()))).fetchone():
        raise HTTPException(403, 'Diese Co-Streaming-Teilnahme ist nicht mehr verfügbar.')


def install_co_stream(app, database, current, require_live_channel, channel_role, page, prefix, live_ready_paths):
    def authorize(request, db, channel_id):
        user = current(request)
        if (not user or request.session.get('impersonator_id')
                or channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}):
            raise HTTPException(404, 'Einladung nicht verfügbar.')
        return user

    def invitation(db, invitation_id):
        row = db.execute("""SELECT x.*, h.title AS host_title, c.title AS cohost_title
            FROM channel_co_streams x JOIN channels h ON h.id=x.host_id JOIN channels c ON c.id=x.cohost_id
            WHERE x.id=? AND x.expires>?""", (invitation_id, int(time.time()))).fetchone()
        if not row:
            raise HTTPException(404, 'Einladung nicht verfügbar.')
        return row

    def render_page(request, user, channel, body):
        if request.headers.get("X-SAL-CoHost") == "panel":
            return JSONResponse({"html": f"<section><h3>{escape(channel)}</h3>{body}</section>"},
                                headers={"Cache-Control": "private, no-store", "Vary": "X-SAL-CoHost"})
        response = page('Co-Streaming', f'<section class="card"><h2>{escape(channel)}</h2>{body}'
                        f'<p><a href="{prefix}/studio/live">Zum Live-Studio</a></p></section>', user['username'])
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.get('/studio/live/co-stream')
    def manage_co_stream(request: Request):
        user, channel = require_live_channel(request)
        with database() as db:
            authorize(request, db, channel['id'])
            row = db.execute('SELECT id FROM channel_co_streams WHERE (host_id=? OR cohost_id=?) AND expires>?',
                             (channel['id'], channel['id'], int(time.time()))).fetchone()
        if row:
            return RedirectResponse(f'{prefix}/studio/live/co-stream/{row["id"]}', status_code=303)
        body = f'''<p>Lade einen zweiten öffentlichen Kanal ein. Beide Kanalprofile zeigen dieselbe Sendung
        mit gemeinsamem Chat. Die Übertragung startest und steuerst du im Browser-Live-Studio.</p>
        <form method="post" action="{prefix}/studio/live/co-stream">
          <label>Kanalname (@Handle)<input name="handle" maxlength="80" required></label>
          <label>Gültigkeit ab Einladung<select name="hours"><option value="1">1 Stunde</option><option value="4">4 Stunden</option><option value="12">12 Stunden</option><option value="24" selected>24 Stunden</option></select></label>
          <button>Co-Host einladen</button>
        </form>'''
        return render_page(request, user, channel['title'], body)

    @app.post('/studio/live/co-stream')
    def create_co_stream(request: Request, handle: str = Form(..., max_length=80), hours: int = Form(24, ge=1, le=24)):
        user, channel = require_live_channel(request)
        host_id = channel['id']
        now = int(time.time())
        with database() as db:
            authorize(request, db, host_id)
            other = db.execute(
                'SELECT id,user_id,title FROM channels WHERE LOWER(name)=LOWER(?) AND channel_visibility=?',
                (handle.strip().removeprefix('@'), 'public')).fetchone()
            if not other or other['id'] == host_id or channel['channel_visibility'] != 'public':
                raise HTTPException(422, 'Wähle einen anderen öffentlichen Kanal. Dein Kanal muss ebenfalls öffentlich sein.')
            # Lock both channel rows in the same order, including for overlapping pairs.
            ids = sorted((host_id, other['id']))
            for channel_id in ids:
                db.execute('UPDATE channels SET title=title WHERE id=?', (channel_id,))
            if db.execute("""SELECT 1 FROM channel_co_streams WHERE expires>?
                AND (host_id IN (?,?) OR cohost_id IN (?,?))""", (now, *ids, *ids)).fetchone():
                raise HTTPException(409, 'Einer der Kanäle hat bereits ein laufendes Co-Streaming oder eine offene Einladung.')
            invitation_id = secrets.token_hex(16)
            path = f'{prefix}/studio/live/co-stream/{invitation_id}'
            db.execute('DELETE FROM channel_co_streams WHERE expires<=?', (now,))
            db.execute('INSERT INTO channel_co_streams(id,host_id,cohost_id,expires) VALUES (?,?,?,?)',
                       (invitation_id, host_id, other['id'], now + hours * 3600))
            db.execute('INSERT INTO notifications(user_id,message,target_url) VALUES (?,?,?)',
                       (other['user_id'], f'{channel["title"]} lädt {other["title"]} zum Co-Streaming ein.', path))
        return RedirectResponse(path, status_code=303)

    @app.get('/studio/live/co-stream/{invitation_id}')
    def view_co_stream(invitation_id: str, request: Request):
        with database() as db:
            row = invitation(db, invitation_id)
            user = current(request)
            if not user:
                return RedirectResponse(prefix + '/login', status_code=303)
            is_target = channel_role(db, row['cohost_id'], user['id']) in {'owner', 'admin'}
            authorize(request, db, row['cohost_id'] if is_target else row['host_id'])
            stage_online = False
            if row["accepted_by"] is not None:
                from modules.live_stage import ensure_live_stage_tables
                ensure_live_stage_tables(db)
                stage_online = bool(db.execute("""SELECT 1 FROM live_stage_participants WHERE channel_id=?
                    AND id=? AND active=1 AND last_seen>=?""", (row["host_id"], "guest-co-" + invitation_id,
                    int(time.time()) - 90)).fetchone())
        path = f'{prefix}/studio/live/co-stream/{quote(invitation_id)}' 
        actions = ''
        if row['accepted_by'] is None:
            status = 'Einladung offen.'
            if is_target:
                actions = f'<button name="action" value="accept">Annehmen</button>'
        else:
            status = 'Co-Streaming bestätigt. Sobald der Host live ist, ist die Sendung auf beiden Kanalprofilen sichtbar.'
            if row['accepted_by'] == user['id']:
                actions = f'<a class="button" target="_blank" rel="noopener" href="{path}/stage">Kamera und Mikro verbinden</a>'
        from datetime import datetime, timezone
        expires = datetime.fromtimestamp(row['expires'], timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
        body = f'''<p>{status}</p><dl>
          <dt>Host</dt><dd>{escape(row['host_title'])}</dd>
          <dt>Co-Host</dt><dd>{escape(row['cohost_title'])}</dd>
          <dt>Gültig bis</dt><dd>{expires}</dd>
          <dt>Bühnenverbindung des Co-Hosts</dt><dd>{'Verbunden' if stage_online else 'Noch nicht verbunden'}</dd>
          </dl><label>Einladungslink<input readonly data-co-link value="{escape(path, quote=True)}"></label>
          <form method="post" action="{path}">{actions}
            <button name="action" value="end">{'Beenden' if row['accepted_by'] else 'Einladung zurückziehen / ablehnen'}</button>
          </form>'''
        return render_page(request, user, f'{row["host_title"]} × {row["cohost_title"]}', body)

    @app.post('/studio/live/co-stream/{invitation_id}')
    def change_co_stream(invitation_id: str, request: Request, action: str = Form(...)):
        if action not in {'accept', 'end'}:
            raise HTTPException(422)
        with database() as db:
            row = invitation(db, invitation_id)
            if action == 'accept':
                user = authorize(request, db, row['cohost_id'])
                require_live_channel(request, row['cohost_id'])
                if f'video-{row["cohost_id"]}' in live_ready_paths():
                    raise HTTPException(409, 'Beende zuerst deine eigene Übertragung.')
                updated = db.execute('UPDATE channel_co_streams SET accepted_by=? WHERE id=? AND accepted_by IS NULL AND expires>?',
                                     (user['id'], invitation_id, int(time.time())))
                if not updated.rowcount:
                    raise HTTPException(409, 'Diese Einladung wurde bereits bearbeitet.')
            else:
                user = current(request)
                is_target = user and channel_role(db, row['cohost_id'], user['id']) in {'owner', 'admin'}
                authorize(request, db, row['cohost_id'] if is_target else row['host_id'])
                db.execute('DELETE FROM channel_co_streams WHERE id=?', (invitation_id,))
                from modules.live_stage import ensure_live_stage_tables
                ensure_live_stage_tables(db)
                db.execute('UPDATE live_stage_participants SET active=0 WHERE channel_id=? AND id=?',
                           (row['host_id'], 'guest-co-' + invitation_id))
        path = f'{prefix}/studio/live/co-stream/{invitation_id}' if action == 'accept' else f'{prefix}/studio/live'
        if action == 'end' and request.headers.get('X-SAL-CoHost') == 'panel':
            path = prefix + '/studio/live/co-stream'
        return RedirectResponse(path, status_code=303)

    @app.get('/studio/live/co-stream/{invitation_id}/stage')
    def join_co_stream_stage(invitation_id: str, request: Request):
        with database() as db:
            row = invitation(db, invitation_id)
            user = authorize(request, db, row['cohost_id'])
            participant_id = 'guest-co-' + invitation_id
            require_co_stream_participant(db, row['host_id'], participant_id, user)
        from modules.live_stage import make_stage_token, render_native_guest_page
        token = make_stage_token(row['host_id'], participant_id, row['expires'])
        response = render_native_guest_page(row['host_id'], row['host_title'], row['cohost_title'], participant_id, token, prefix)
        response.headers['Cache-Control'] = 'private, no-store'
        return response
