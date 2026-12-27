"""Private, account-to-account conversations on SAL Videos."""
from html import escape
from datetime import datetime, timedelta, timezone

from fastapi import Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse


def ensure_direct_messages(db):
    db.execute("""CREATE TABLE IF NOT EXISTS direct_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        is_read INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute('CREATE INDEX IF NOT EXISTS direct_messages_inbox ON direct_messages(recipient_id,is_read,id)')
    db.execute('CREATE INDEX IF NOT EXISTS direct_messages_pair ON direct_messages(sender_id,recipient_id,id)')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(direct_messages)').fetchall()}
    if 'recipient_channel_id' not in columns:
        db.execute('ALTER TABLE direct_messages ADD COLUMN recipient_channel_id INTEGER')
    if 'sender_channel_id' not in columns:
        db.execute('ALTER TABLE direct_messages ADD COLUMN sender_channel_id INTEGER')
    db.execute('CREATE INDEX IF NOT EXISTS direct_messages_channel_inbox ON direct_messages(recipient_channel_id,recipient_id,is_read,id)')
    # Older deployments used a self-message CHECK.  Channel owners may now
    # also address their own channel, so migrate that legacy SQLite table.
    # The compatibility wrapper exposes the native PostgreSQL connection as
    # ``_conn``. Never query SQLite system tables on that backend: PostgreSQL
    # marks the whole transaction failed after an unknown-table error.
    if hasattr(db, '_conn'):
        legacy = None
    else:
        legacy = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='direct_messages'").fetchone()
    schema_sql = str(legacy['sql'] or '') if legacy else ''
    if 'sender_id<>recipient_id' in schema_sql.replace(' ', ''):
        db.execute('DROP INDEX IF EXISTS direct_messages_inbox')
        db.execute('DROP INDEX IF EXISTS direct_messages_pair')
        db.execute('ALTER TABLE direct_messages RENAME TO direct_messages_legacy')
        db.execute("""CREATE TABLE direct_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            is_read INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute('INSERT INTO direct_messages(id,sender_id,recipient_id,body,created_at,is_read) SELECT id,sender_id,recipient_id,body,created_at,is_read FROM direct_messages_legacy')
        db.execute('DROP TABLE direct_messages_legacy')
        db.execute('CREATE INDEX IF NOT EXISTS direct_messages_inbox ON direct_messages(recipient_id,is_read,id)')
        db.execute('CREATE INDEX IF NOT EXISTS direct_messages_pair ON direct_messages(sender_id,recipient_id,id)')
    # PostgreSQL keeps the legacy CHECK as a named table constraint.  Use
    # harmless IF EXISTS statements instead of querying system catalogs: the
    # compatibility layer translates normal SQL safely and no failed query can
    # poison the startup transaction.
    if hasattr(db, '_conn'):
        db.execute('ALTER TABLE direct_messages DROP CONSTRAINT IF EXISTS direct_messages_check')
        db.execute('ALTER TABLE direct_messages DROP CONSTRAINT IF EXISTS direct_messages_sender_id_recipient_id_check')
    db.execute("""CREATE TABLE IF NOT EXISTS direct_message_blocks (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        blocked_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        PRIMARY KEY(user_id,blocked_user_id)
    )""")


def unread_messages(db, user_id):
    return db.execute('SELECT COUNT(*) FROM direct_messages WHERE recipient_id=? AND is_read=0', (user_id,)).fetchone()[0]


def lock_message_accounts(db, first, second):
    for user_id in sorted((first, second)):
        db.execute('UPDATE users SET status=status WHERE id=?', (user_id,))


def install_direct_messages(app, database, current, page, prefix):
    def account(request):
        user = current(request)
        if not user:
            raise HTTPException(401, 'Bitte zuerst anmelden.')
        if request.session.get('impersonator_id') or user['status'] != 'active':
            raise HTTPException(403)
        return user

    def render(title, content, user):
        response = page(title, f'<section class="card dm-box">{content}</section>', user['username'])
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    def message_editor(fields, button):
        return f'''<form method="post" action="{prefix}/messages/send" data-dm-send>{fields}
          <label>Nachricht<textarea name="body" rows="4" maxlength="4000" required></textarea></label>
          <button>{button}</button></form>'''

    @app.get('/messages')
    def inbox(request: Request, before: int = Query(0, ge=0), to: str = Query('', max_length=120)):
        user = account(request)
        uid = user['id']
        with database() as db:
            rows = db.execute("""WITH peers AS (
                SELECT recipient_id AS peer_id,id,0 AS unread FROM direct_messages WHERE sender_id=? AND recipient_channel_id IS NULL
                UNION ALL
                SELECT sender_id,id,CASE WHEN is_read=0 THEN 1 ELSE 0 END FROM direct_messages WHERE recipient_id=? AND recipient_channel_id IS NULL
            ), latest AS (
                SELECT peer_id,MAX(id) AS latest_id,SUM(unread) AS unread FROM peers GROUP BY peer_id
            )
            SELECT l.*,u.username,m.body,m.sender_id FROM latest l JOIN direct_messages m ON m.id=l.latest_id
            JOIN users u ON u.id=l.peer_id WHERE (?=0 OR l.latest_id<?)
            ORDER BY l.latest_id DESC LIMIT 26""", (uid, uid, before, before)).fetchall()
            count = unread_messages(db, uid)
        conversation_list = ''.join(
            f'<li><a href="{prefix}/messages/{row["peer_id"]}" data-dm-thread><strong>{escape(row["username"])}</strong>'
            f'{(" · " + str(row["unread"]) + " neu") if row["unread"] else ""}</a>'
            f'<p>{("Du: " if row["sender_id"] == uid else "") + escape(row["body"][:140])}</p></li>'
            for row in rows[:25]
        )
        with database() as db:
            channel_rows = db.execute('''SELECT d.recipient_channel_id AS channel_id, c.name AS channel_name,
                c.title AS channel_title, MAX(d.id) AS latest_id,
                SUM(CASE WHEN d.recipient_id=? AND d.is_read=0 THEN 1 ELSE 0 END) AS unread
                FROM direct_messages d JOIN channels c ON c.id=d.recipient_channel_id
                WHERE (d.sender_id=? OR d.recipient_id=?)
                GROUP BY d.recipient_channel_id,c.name,c.title ORDER BY latest_id DESC LIMIT 50''',
                (uid, uid, uid)).fetchall()
            enriched = []
            for row in channel_rows:
                latest = db.execute('SELECT body,sender_id FROM direct_messages WHERE id=?', (row['latest_id'],)).fetchone()
                item = {key: row[key] for key in row.keys()}
                item['body'] = latest['body'] if latest else ''
                item['sender_id'] = latest['sender_id'] if latest else 0
                enriched.append(item)
            channel_rows = enriched
        channel_list = ''.join(
            f'<li><a href="{prefix}/messages/channel/{row["channel_id"]}" data-dm-thread><strong>📺 {escape(row["channel_title"])}</strong>'
            f'{(" · " + str(row["unread"]) + " neu") if row["unread"] else ""}</a><p>{("Du: " if row["sender_id"] == uid else "") + escape((row["body"] or "")[:140])}</p></li>'
            for row in channel_rows
        )
        older = f'<a href="?before={rows[24]["latest_id"]}">Ältere Unterhaltungen</a>' if len(rows) > 25 else ''
        compose_open = ' open' if to.strip() else ''
        compose = message_editor(
            f'<label>Empfänger-Kanal<input name="channel_name" data-dm-channel-search list="dm-channel-results" maxlength="120" value="{escape(to.strip().lstrip("@"), quote=True)}" placeholder="Kanalname eingeben" required></label><datalist id="dm-channel-results"></datalist>',
            'Senden'
        ) if to.strip() else message_editor('<label>Empfänger-Kanal<input name="channel_name" data-dm-channel-search list="dm-channel-results" maxlength="120" placeholder="Kanalname eingeben" required></label><datalist id="dm-channel-results"></datalist>', 'Senden')
        mark = (f'<form method="post" action="{prefix}/messages/read-all"><button>Alle als gelesen markieren</button></form>'
                if count else '')
        return render('Nachrichten', f'''<details class="dm-compose"{compose_open}><summary><span class="dm-compose-icon">＋</span><span><strong>Neue Nachricht</strong><small>Direkt und privat schreiben</small></span></summary>{compose}</details>
          <div class="dm-section-heading"><div><span class="dm-eyebrow">POSTFACH</span><h2>Unterhaltungen</h2></div>{mark}</div><ul class="dm-conversations">{channel_list + conversation_list or "<li class=\"dm-empty\"><span>✉</span><strong>Noch keine Nachrichten</strong><small>Starte eine neue Unterhaltung mit einem Kanal oder Benutzer.</small></li>"}</ul>{older}
          <style>
            .dm-box{{max-width:980px!important;margin:28px auto!important;padding:clamp(18px,4vw,36px)!important;background:linear-gradient(145deg,#fff 0%,#fff7fa 100%)!important;border:1px solid #f1d8e1!important;box-shadow:0 18px 55px rgba(190,18,60,.09)!important}}
            .dm-compose{{border:1px solid #f2cbd8;border-radius:18px;background:#fff;overflow:hidden;box-shadow:0 8px 26px rgba(190,18,60,.08);margin-bottom:30px}}.dm-compose summary{{display:flex;align-items:center;gap:12px;padding:17px 20px;cursor:pointer;list-style:none;color:#9f1239}}.dm-compose summary::-webkit-details-marker{{display:none}}.dm-compose-icon{{display:grid;place-items:center;width:34px;height:34px;border-radius:11px;background:#ffe4ec;font-size:23px;font-weight:700}}.dm-compose summary small{{display:block;color:#64748b;font-size:12px;margin-top:2px}}.dm-compose form{{padding:0 20px 20px;display:grid;gap:12px}}.dm-compose form label{{display:grid;gap:6px;color:#334155;font-weight:650}}.dm-compose form input,.dm-compose form textarea{{width:100%;box-sizing:border-box;border:1px solid #dbe3eb;border-radius:11px;padding:10px 12px;font:inherit;background:#fbfdff}}.dm-compose form button{{justify-self:start;background:#be123c!important;color:#fff!important;border:0;border-radius:11px;padding:10px 17px;font-weight:750}}
            .dm-section-heading{{display:flex;align-items:end;justify-content:space-between;gap:16px;margin-bottom:12px}}.dm-section-heading h2{{margin:2px 0 0;font-size:24px}}.dm-eyebrow{{font-size:11px;font-weight:800;letter-spacing:.13em;color:#be123c}}.dm-section-heading form{{margin:0}}.dm-section-heading form button{{border:1px solid #e4c5d0;background:#fff;color:#9f1239;border-radius:9px;padding:8px 11px;font-size:12px}}.dm-conversations{{list-style:none;padding:0;margin:0;display:grid;gap:9px}}.dm-conversations li{{margin:0}}.dm-conversations li a{{display:grid;grid-template-columns:1fr auto;gap:4px 12px;padding:15px 17px;border:1px solid #edf0f4;border-radius:14px;background:#fff;color:#172033;transition:transform .15s,box-shadow .15s,border-color .15s}}.dm-conversations li a:hover{{transform:translateY(-1px);border-color:#f0b6c8;box-shadow:0 7px 20px rgba(15,23,42,.07)}}.dm-conversations li a strong{{color:#9f1239}}.dm-conversations li a p{{grid-column:1/-1;margin:0;color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.dm-empty{{display:grid;justify-items:center;gap:5px;padding:42px 18px;border:1px dashed #e6bdcc;border-radius:16px;color:#475569;text-align:center}}.dm-empty span{{font-size:30px;color:#be123c}}.dm-empty small{{color:#94a3b8}}
            @media(max-width:600px){{.dm-box{{margin:12px 0!important;border-radius:16px}}.dm-section-heading{{align-items:start;flex-direction:column}}.dm-section-heading form{{align-self:stretch}}.dm-section-heading form button{{width:100%}}}}
          </style>''', user)

    @app.get('/api/messages/channels/search')
    def search_message_channels(request: Request, q: str = Query('', max_length=120)):
        user = account(request)
        needle = q.strip().lstrip('@').lower()
        if len(needle) < 1:
            return JSONResponse({'channels': []}, headers={'Cache-Control': 'private, no-store'})
        with database() as db:
            rows = db.execute('''SELECT id,name,title FROM channels
                WHERE LOWER(name) LIKE ? OR LOWER(title) LIKE ?
                ORDER BY CASE WHEN LOWER(name)=? THEN 0 ELSE 1 END,title COLLATE NOCASE LIMIT 8''',
                (f'%{needle}%', f'%{needle}%', needle)).fetchall()
        return JSONResponse({'channels': [{'id': row['id'], 'name': row['name'], 'title': row['title']} for row in rows]}, headers={'Cache-Control': 'private, no-store'})

    @app.get('/messages/channel/{channel_id}')
    def channel_conversation(channel_id: int, request: Request):
        user = account(request)
        uid = user['id']
        with database() as db:
            channel = db.execute('SELECT id,name,title,user_id FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not channel:
                raise HTTPException(404, 'Kanal nicht gefunden.')
            access = int(channel['user_id']) == int(uid) or bool(db.execute(
                "SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=? AND role IN ('admin','manager')",
                (channel_id, uid)).fetchone())
            rows = db.execute('''SELECT d.id,d.sender_id,d.body,d.created_at,sc.name AS sender_channel_name
                FROM direct_messages d LEFT JOIN channels sc ON sc.id=d.sender_channel_id
                WHERE d.recipient_channel_id=? ORDER BY d.id DESC LIMIT 80''', (channel_id,)).fetchall()
            if access:
                db.execute('UPDATE direct_messages SET is_read=1 WHERE recipient_channel_id=? AND recipient_id=? AND is_read=0', (channel_id, uid))
        history = ''.join(
            f'<li class="dm-bubble{" dm-sent" if row["sender_id"] == uid else ""}"><small>{"Du" if row["sender_id"] == uid else ("@" + escape(row["sender_channel_name"]) if row["sender_channel_name"] else "Nachricht")} · {escape(str(row["created_at"]))}</small><p>{escape(row["body"])}</p></li>'
            for row in reversed(rows)
        )
        editor = message_editor(f'<input type="hidden" name="channel_id" value="{channel_id}">', 'An Kanal senden')
        return render('Kanalpostfach · ' + channel['title'], f'''<div class="dm-thread-head"><a href="{prefix}/messages" class="dm-back">← Postfach</a><div><span class="dm-eyebrow">KANAL-POSTFACH</span><h2>📺 {escape(channel['title'])}</h2><small>@{escape(channel['name'])}</small></div></div>
          <ol class="dm-history">{history or '<li class="dm-empty"><span>✉</span><strong>Noch keine Kanalnachrichten</strong><small>Schreibe den Kanal direkt an.</small></li>'}</ol>{editor}''', user)

    @app.get('/messages/{peer_id}')
    def conversation(peer_id: int, request: Request, before: int = Query(0, ge=0)):
        user = account(request)
        uid = user['id']
        with database() as db:
            peer = db.execute('SELECT username,status FROM users WHERE id=?', (peer_id,)).fetchone()
            if not peer:
                raise HTTPException(404)
            rows = db.execute("""SELECT d.id,d.sender_id,d.body,d.created_at,sc.name AS sender_channel_name FROM direct_messages d
                LEFT JOIN channels sc ON sc.id=d.sender_channel_id
                WHERE ((d.sender_id=? AND d.recipient_id=?) OR (d.sender_id=? AND d.recipient_id=?))
                  AND d.recipient_channel_id IS NULL
                  AND (?=0 OR d.id<?) ORDER BY d.id DESC LIMIT 41""",
                (uid, peer_id, peer_id, uid, before, before)).fetchall()
            blocked = db.execute('SELECT 1 FROM direct_message_blocks WHERE user_id=? AND blocked_user_id=?',
                                 (uid, peer_id)).fetchone()
            latest_inbound = db.execute('SELECT MAX(id) FROM direct_messages WHERE sender_id=? AND recipient_id=? AND is_read=0',
                                        (peer_id, uid)).fetchone()[0] or 0
        username = escape(peer['username'])
        path = f'{prefix}/messages/{peer_id}'
        older = f'<a href="{path}?before={rows[39]["id"]}">Ältere Nachrichten</a>' if len(rows) > 40 else ''
        read_form = (f'<form method="post" action="{path}/read" data-dm-read>'
                     f'<input type="hidden" name="through" value="{latest_inbound}">'
                     '<button>Als gelesen markieren</button></form>') if latest_inbound and not before else ''
        history = ''.join(
            f'<li class="dm-bubble{" dm-sent" if row["sender_id"] == uid else ""}">'
            f'<small>{"Du" if row["sender_id"] == uid else ("@" + escape(row["sender_channel_name"]) if row["sender_channel_name"] else username)} · {escape(str(row["created_at"]))}</small>'
            f'<p>{escape(row["body"])}</p></li>' for row in reversed(rows[:40])
        )
        editor = (message_editor(f'<input type="hidden" name="recipient_id" value="{peer_id}">', 'Antwort senden')
                  if not blocked and peer['status'] == 'active' else '')
        label = 'Blockierung aufheben' if blocked else 'Benutzer blockieren'
        return render('Nachrichten · ' + peer['username'], f'''
          <a href="{prefix}/messages">← Zum Postfach</a>
          <h2>{username}</h2>{read_form}{older}
          <ol class="dm-history">{history or "<li>Noch keine Nachrichten.</li>"}</ol>{editor}
          <form method="post" action="{path}/block"><button name="action" value="{'unblock' if blocked else 'block'}">{label}</button></form>
          <style>.dm-history{{list-style:none;padding:0;display:grid;gap:12px}}.dm-bubble{{max-width:min(82%,720px);padding:10px 14px;border:1px solid #cbd5e1;border-radius:12px;justify-self:start}}
          .dm-bubble.dm-sent{{justify-self:end;background:#e8f4fa;color:#172734}}.dm-bubble p{{margin:6px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}}</style>''', user)

    @app.post('/messages/send')
    def send(request: Request, body: str = Form(..., max_length=4000),
             username: str = Form('', max_length=120), channel_name: str = Form('', max_length=120), recipient_id: int = Form(0), channel_id: int = Form(0)):
        user = account(request)
        uid = user['id']
        body = body.strip()
        if not body:
            raise HTTPException(422, 'Die Nachricht darf nicht leer sein.')
        sender_channel_id = 0
        with database() as db:
            if channel_name.strip() and not channel_id:
                target_channel = db.execute('SELECT id FROM channels WHERE LOWER(name)=LOWER(?)', (channel_name.strip().lstrip('@'),)).fetchone()
                if target_channel:
                    channel_id = int(target_channel['id'])
            selected_channel = db.execute('''SELECT c.id FROM channels c
                LEFT JOIN channel_members cm ON cm.channel_id=c.id AND cm.user_id=?
                WHERE c.id=? AND (c.user_id=? OR cm.user_id=?)''',
                (uid, request.session.get('channel_id'), uid, uid)).fetchone()
            if not selected_channel or not selected_channel['id']:
                selected_channel = db.execute('SELECT profile_channel_id AS id FROM users WHERE id=?', (uid,)).fetchone()
            if not selected_channel or not selected_channel['id']:
                raise HTTPException(409, 'Bitte zuerst einen eigenen aktiven Kanal auswählen.')
            sender_channel_id = int(selected_channel['id'])
            if channel_id:
                recipient = db.execute('SELECT user_id AS id FROM channels WHERE id=?', (channel_id,)).fetchone()
                if not recipient:
                    raise HTTPException(404, 'Kanal nicht gefunden.')
                other = recipient['id']
            elif recipient_id:
                recipient = db.execute("SELECT id FROM users WHERE id=? AND status='active'", (recipient_id,)).fetchone()
            else:
                recipient = db.execute("SELECT id FROM users WHERE LOWER(username)=LOWER(?) AND status='active'",
                                       (username.strip().removeprefix('@'),)).fetchone()
            if not recipient:
                raise HTTPException(404, 'Empfänger nicht gefunden.')
            other = recipient['id']
            lock_message_accounts(db, uid, other)
            if other != uid and db.execute("""SELECT 1 FROM direct_message_blocks
                WHERE (user_id=? AND blocked_user_id=?) OR (user_id=? AND blocked_user_id=?)""",
                (uid, other, other, uid)).fetchone():
                raise HTTPException(403, 'An dieses Konto kann keine Nachricht gesendet werden.')
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S')
            sent_recently = db.execute('SELECT COUNT(*) FROM direct_messages WHERE sender_id=? AND created_at>=?',
                                       (uid, cutoff)).fetchone()[0]
            if sent_recently >= 30:
                raise HTTPException(429, 'Zu viele Nachrichten in kurzer Zeit. Bitte warte kurz.')
            db.execute('INSERT INTO direct_messages(sender_id,recipient_id,body,recipient_channel_id,sender_channel_id) VALUES (?,?,?,?,?)',
                       (uid, other, body, channel_id or None, sender_channel_id or None))
        if 'application/json' in (request.headers.get('accept') or '').lower():
            return JSONResponse({'ok': True, 'peer_id': other, 'channel_id': channel_id, 'message': 'Nachricht gesendet.'}, headers={'Cache-Control': 'private, no-store'})
        return RedirectResponse(f'{prefix}/messages/{other}', status_code=303)

    @app.post('/messages/read-all')
    def read_all(request: Request):
        user = account(request)
        with database() as db:
            db.execute('UPDATE direct_messages SET is_read=1 WHERE recipient_id=? AND is_read=0', (user['id'],))
        return RedirectResponse(f'{prefix}/messages', status_code=303)

    @app.post('/messages/{peer_id}/read')
    def read(peer_id: int, request: Request, through: int = Form(..., gt=0), ajax: bool = Form(False)):
        user = account(request)
        with database() as db:
            db.execute('UPDATE direct_messages SET is_read=1 WHERE recipient_id=? AND sender_id=? AND id<=? AND is_read=0',
                       (user['id'], peer_id, through))
            count = unread_messages(db, user['id'])
        if ajax:
            return JSONResponse({'count': count}, headers={'Cache-Control': 'private, no-store'})
        return RedirectResponse(f'{prefix}/messages/{peer_id}', status_code=303)

    @app.post('/messages/{peer_id}/block')
    def block(peer_id: int, request: Request, action: str = Form(...)):
        user = account(request)
        if action not in {'block', 'unblock'} or peer_id == user['id']:
            raise HTTPException(422)
        with database() as db:
            if not db.execute('SELECT 1 FROM users WHERE id=?', (peer_id,)).fetchone():
                raise HTTPException(404)
            lock_message_accounts(db, user['id'], peer_id)
            if action == 'block':
                db.execute('INSERT INTO direct_message_blocks VALUES (?,?) ON CONFLICT DO NOTHING', (user['id'], peer_id))
            else:
                db.execute('DELETE FROM direct_message_blocks WHERE user_id=? AND blocked_user_id=?', (user['id'], peer_id))
        return RedirectResponse(f'{prefix}/messages/{peer_id}', status_code=303)

    @app.get('/api/messages/unread')
    def unread(request: Request, before: int = Query(0, ge=0), count_only: bool = False):
        user = account(request)
        with database() as db:
            count = unread_messages(db, user['id'])
            rows = [] if count_only else db.execute("""SELECT m.id,m.sender_id,u.username,m.body,m.created_at
                FROM direct_messages m JOIN users u ON u.id=m.sender_id
                WHERE m.recipient_id=? AND m.is_read=0 AND (?=0 OR m.id<?)
                ORDER BY m.id DESC LIMIT 21""", (user['id'], before, before)).fetchall()
        return JSONResponse({'count': count, 'messages': [
            {'sender': row['username'], 'preview': row['body'][:170], 'date': str(row['created_at']),
             'url': f'{prefix}/messages/{row["sender_id"]}'} for row in rows[:20]
        ], 'next': rows[19]['id'] if len(rows) > 20 else None}, headers={'Cache-Control': 'private, no-store'})
