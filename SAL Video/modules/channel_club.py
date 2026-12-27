"""Private channel membership area. All access is scoped to the owning channel."""
import re
import secrets
import time
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from modules.channel_visibility import require_channel_visibility

PERMISSIONS = {
    "area": "Mitgliederbereich", "chat": "Mitglieder-Nachrichten", "notes": "Projektideen & Notizen",
    "video": "Exklusive Videos & Video-Vorpremieren", "song": "Exklusive Songs & Song-Vorpremieren",
    "live": "Exklusive Livestreams",
}
AUDIO_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
               ".wav": "audio/wav", ".flac": "audio/flac"}
BERLIN = ZoneInfo("Europe/Berlin")


def ensure_club_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS channel_club_rights (
        tier_id INTEGER PRIMARY KEY REFERENCES channel_membership_tiers(id) ON DELETE CASCADE,
        permissions TEXT NOT NULL DEFAULT ''
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS channel_club_live (
        channel_id INTEGER PRIMARY KEY REFERENCES channels(id) ON DELETE CASCADE
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS channel_club_media (
        id TEXT PRIMARY KEY, channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, title TEXT NOT NULL, video_id TEXT UNIQUE REFERENCES videos(id) ON DELETE CASCADE,
        extension TEXT NOT NULL DEFAULT '', public_at BIGINT NOT NULL DEFAULT 0
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_channel_club_media_channel ON channel_club_media(channel_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS channel_club_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_channel_club_posts ON channel_club_posts(channel_id, kind, id)")


def club_rights(db, channel_id, user_id):
    if not user_id:
        return set()
    rows = db.execute("""SELECT r.permissions FROM channel_memberships m
                         JOIN channel_membership_tiers t ON t.id=m.tier_id AND t.channel_id=m.channel_id
                         JOIN channel_club_rights r ON r.tier_id=t.id
                         JOIN users u ON u.id=m.user_id AND u.status='active'
                         WHERE m.channel_id=? AND m.user_id=? AND m.status='active'""",
                      (channel_id, user_id)).fetchall()
    return {right for row in rows for right in row["permissions"].split(",") if right in PERMISSIONS}


def club_live_private(db, channel_id):
    return bool(db.execute("SELECT 1 FROM channel_club_live WHERE channel_id=?", (channel_id,)).fetchone())


def tier_permissions(db, tier_id):
    row = db.execute("SELECT permissions FROM channel_club_rights WHERE tier_id=?", (tier_id,)).fetchone()
    return set(row["permissions"].split(",")) if row else set()


def club_video_access(db, channel_id, video_id, user_id):
    item = db.execute("SELECT public_at FROM channel_club_media WHERE channel_id=? AND video_id=?",
                      (channel_id, video_id)).fetchone()
    return bool(item and (is_released(item) or "video" in club_rights(db, channel_id, user_id)))


def check_publication(db, video_ids, visibility):
    if visibility != "public" or not video_ids:
        return
    placeholders = ",".join("?" for _ in video_ids)
    if db.execute(f"""SELECT 1 FROM channel_club_media WHERE video_id IN ({placeholders})
                       AND (public_at=0 OR public_at>?) LIMIT 1""", (*video_ids, int(time.time()))).fetchone():
        raise HTTPException(409, "Dieses Video ist exklusiv oder hat eine Vorabveröffentlichung. Ändere zuerst die Freigabe im Mitgliederbereich.")


def is_released(row):
    return 0 < int(row["public_at"]) <= time.time()


def publication_timestamp(raw):
    if not raw:
        return 0
    try:
        dt = datetime.strptime(raw, "%Y-%m-%dT%H:%M")
        local = dt.replace(tzinfo=BERLIN, fold=0)
        if local.utcoffset() != dt.replace(tzinfo=BERLIN, fold=1).utcoffset():
            raise ValueError()
        return int(local.timestamp())
    except (ValueError, OverflowError) as error:
        raise HTTPException(422, "Bitte eine eindeutige Berliner Veröffentlichungszeit eingeben.") from error


def club_posts(db, channel_id, kind):
    return db.execute("""SELECT p.body,p.created_at,u.username FROM channel_club_posts p
        JOIN users u ON u.id=p.user_id WHERE p.channel_id=? AND p.kind=? ORDER BY p.id DESC LIMIT 100""",
        (channel_id, kind)).fetchall()


def channel_club_settings(db, channel_id, tiers, prefix):
    controls = []
    for tier in tiers:
        selected = tier_permissions(db, tier["id"])
        boxes = "".join(f'<label><input type="checkbox" name="permissions" value="{key}"'
                        f'{" checked" if key in selected else ""}> {label}</label>' for key, label in PERMISSIONS.items())
        controls.append(f'<form method="post" action="{prefix}/studio/memberships/club/tiers/{tier["id"]}">'
                        f'<fieldset><legend>{escape(tier["title"])}</legend>{boxes}<button>Rechte speichern</button></fieldset></form>')
    videos = db.execute("""SELECT id,title FROM videos WHERE channel_id=? AND visibility='private'
                         AND is_short=0 AND COALESCE(is_movie,0)=0 ORDER BY created_at DESC""", (channel_id,)).fetchall()
    options = "".join(f'<option value="{escape(row["id"], quote=True)}">{escape(row["title"])}</option>' for row in videos)
    items = db.execute("SELECT * FROM channel_club_media WHERE channel_id=? ORDER BY title,id", (channel_id,)).fetchall()
    root = f"{prefix}/studio/memberships/club"
    edits = []
    for item in items:
        stamp = datetime.fromtimestamp(item["public_at"], BERLIN).strftime("%Y-%m-%dT%H:%M") if item["public_at"] else ""
        edits.append(f'<form method="post" action="{root}/media/{item["id"]}"><label>Titel'
                     f'<input name="title" value="{escape(item["title"], quote=True)}" required maxlength="160"></label>'
                     f'<label>Öffentlich ab<input type="datetime-local" name="public_at" value="{stamp}"></label>'
                     f'<button>Speichern</button> <button formaction="{root}/media/{item["id"]}/remove">Aus Bereich entfernen</button></form>')
    return f"""
    <section class="card">
        <h2>Exklusiver Kanalbereich</h2>
        <p><a class="button" href="{prefix}/channels/{channel_id}/club">Mitgliederbereich öffnen</a></p>
        <p>Wähle die erlaubten Funktionen pro Stufe. Ein öffentliches Datum macht den Beitrag ab diesem Zeitpunkt im Kanalbereich für alle sichtbar.</p>
        {''.join(controls) or '<p>Lege zuerst eine Mitgliedschaftsstufe an.</p>'}
        <form method="post" action="{root}/live">
            <label><input type="checkbox" name="exclusive" value="true"{' checked' if club_live_private(db, channel_id) else ''}>
                Livestream nur für berechtigte Mitglieder</label>
            <p>Vor dem Start einstellen. Der Stream muss im Live-Studio für Zuschauer freigegeben werden.</p>
            <button>Live-Zugriff speichern</button>
        </form>
        <h3>Video oder Song veröffentlichen</h3>
        <form method="post" action="{root}/media" enctype="multipart/form-data">
            <label>Titel<input name="title" required maxlength="160"></label>
            <label>Privates Video auswählen<select name="video_id"><option value="">Stattdessen Song hochladen</option>{options}</select></label>
            <label>Oder Song-Datei (bis 128 MB)<input type="file" name="audio" accept=".mp3,.m4a,.ogg,.wav,.flac"></label>
            <label>Öffentlich ab (optional, Berliner Zeit)<input name="public_at" type="datetime-local"></label>
            <button>Zum Mitgliederbereich hinzufügen</button>
        </form>
        {''.join(edits)}
    </section>"""


def install_channel_club(app, database, current, active_channel, channel_role, page, prefix, data_dir, live_ready_paths):
    studio = prefix + "/studio/memberships"

    def manager(request):
        user = current(request)
        selected = active_channel(request, user) if user else None
        if not selected or selected["access_role"] not in {"owner", "admin"}:
            raise HTTPException(403)
        from modules.packages import channel_has_memberships_privilege

        with database() as db:
            channel = db.execute("SELECT * FROM channels WHERE id=?", (selected["id"],)).fetchone()
            if not channel or not channel_has_memberships_privilege(db, channel):
                raise HTTPException(403)
        return int(selected["id"])

    def viewer_rights(db, channel_id, user):
        require_channel_visibility(db, channel_id, user)
        uid = int(user["id"]) if user else None
        if uid and channel_role(db, channel_id, uid) in {"owner", "admin"}:
            return set(PERMISSIONS)
        return club_rights(db, channel_id, uid)

    @app.post("/studio/memberships/club/tiers/{tier_id}")
    def save_rights(tier_id: int, request: Request, permissions: list[str] = Form([])):
        cid = manager(request)
        if set(permissions) - PERMISSIONS.keys():
            raise HTTPException(422)
        with database() as db:
            if not db.execute("SELECT 1 FROM channel_membership_tiers WHERE id=? AND channel_id=?", (tier_id, cid)).fetchone():
                raise HTTPException(404)
            db.execute("""INSERT INTO channel_club_rights(tier_id,permissions) VALUES (?,?)
                          ON CONFLICT(tier_id) DO UPDATE SET permissions=excluded.permissions""",
                       (tier_id, ",".join(sorted(set(permissions)))))
        return RedirectResponse(studio, status_code=303)

    @app.post("/studio/memberships/club/live")
    def save_live(request: Request, exclusive: bool = Form(False)):
        cid = manager(request)
        if f"video-{cid}" in live_ready_paths():
            raise HTTPException(409, "Beende den laufenden Stream, bevor du den Zuschauerzugriff änderst.")
        with database() as db:
            if exclusive:
                db.execute("INSERT INTO channel_club_live(channel_id) VALUES (?) ON CONFLICT(channel_id) DO NOTHING", (cid,))
            else:
                db.execute("DELETE FROM channel_club_live WHERE channel_id=?", (cid,))
        return RedirectResponse(studio, status_code=303)

    @app.post("/studio/memberships/club/media")
    def add_media(request: Request, title: str = Form(..., max_length=160), video_id: str = Form(""),
                  public_at: str = Form(""), audio: UploadFile | None = File(None)):
        cid = manager(request)
        title = title.strip()
        has_audio = bool(audio and audio.filename)
        if not title or bool(video_id) == has_audio:
            raise HTTPException(422, "Bitte genau ein privates Video oder eine Song-Datei angeben.")
        release = publication_timestamp(public_at)
        item_id = secrets.token_hex(16)
        extension = Path(audio.filename).suffix.lower() if has_audio else ""
        file_path = None
        if has_audio and extension not in AUDIO_TYPES:
            raise HTTPException(422, "Dieses Audioformat wird nicht unterstützt.")
        try:
            if has_audio:
                folder = data_dir() / "member-audio"
                folder.mkdir(parents=True, exist_ok=True)
                file_path = folder / item_id
                size = 0
                with file_path.open("xb") as target:
                    while chunk := audio.file.read(1024 * 1024):
                        size += len(chunk)
                        if size > 128 * 1024 * 1024:
                            raise HTTPException(413)
                        target.write(chunk)
                if not size:
                    raise HTTPException(422, "Die Datei ist leer.")
            with database() as db:
                if video_id and not db.execute("""SELECT 1 FROM videos WHERE id=? AND channel_id=? AND visibility='private'
                                                   AND is_short=0 AND COALESCE(is_movie,0)=0""", (video_id, cid)).fetchone():
                    raise HTTPException(404)
                cursor = db.execute("""INSERT INTO channel_club_media(id,channel_id,kind,title,video_id,extension,public_at)
                                       VALUES (?,?,?,?,?,?,?) ON CONFLICT(video_id) DO NOTHING""",
                                    (item_id, cid, "song" if has_audio else "video", title, video_id or None, extension, release))
                if not cursor.rowcount:
                    raise HTTPException(409, "Das Video ist bereits im Mitgliederbereich.")
        except Exception:
            if file_path:
                file_path.unlink(missing_ok=True)
            raise
        return RedirectResponse(studio, status_code=303)

    @app.post("/studio/memberships/club/media/{item_id}")
    def edit_media(item_id: str, request: Request, title: str = Form(..., max_length=160), public_at: str = Form("")):
        cid = manager(request)
        if not title.strip():
            raise HTTPException(422)
        release = publication_timestamp(public_at)
        with database() as db:
            visible = db.execute("""SELECT 1 FROM channel_club_media m JOIN videos v ON v.id=m.video_id
                                    WHERE m.id=? AND m.channel_id=? AND v.visibility='public'""",
                                 (item_id, cid)).fetchone()
            if visible and not (0 < release <= time.time()):
                raise HTTPException(409, "Stelle das Video zuerst im Studio auf privat.")
            cursor = db.execute("UPDATE channel_club_media SET title=?, public_at=? WHERE id=? AND channel_id=?",
                                (title.strip(), release, item_id, cid))
            if not cursor.rowcount:
                raise HTTPException(404)
        return RedirectResponse(studio, status_code=303)

    @app.post("/studio/memberships/club/media/{item_id}/remove")
    def remove_media(item_id: str, request: Request):
        cid = manager(request)
        with database() as db:
            row = db.execute("SELECT kind FROM channel_club_media WHERE id=? AND channel_id=?", (item_id, cid)).fetchone()
            if not row:
                raise HTTPException(404)
            db.execute("DELETE FROM channel_club_media WHERE id=? AND channel_id=?", (item_id, cid))
        if row["kind"] == "song" and re.fullmatch(r"[a-f0-9]{32}", item_id):
            (data_dir() / "member-audio" / item_id).unlink(missing_ok=True)
        return RedirectResponse(studio, status_code=303)

    @app.get("/channels/{channel_id}/club")
    def club_page(channel_id: int, request: Request):
        user = current(request)
        root = f"{prefix}/channels/{channel_id}/club"
        with database() as db:
            channel = db.execute("SELECT id,name,title FROM channels WHERE id=?", (channel_id,)).fetchone()
            if not channel:
                raise HTTPException(404)
            rights = viewer_rights(db, channel_id, user)
            media = db.execute("SELECT * FROM channel_club_media WHERE channel_id=? ORDER BY id DESC", (channel_id,)).fetchall()
            live = club_live_private(db, channel_id) and "live" in rights
            posts = {}
            for kind in ("chat", "notes"):
                if kind in rights:
                    posts[kind] = club_posts(db, channel_id, kind)
        contents = []
        for item in media:
            if item["kind"] not in rights and not is_released(item):
                continue
            title = escape(item["title"])
            release_label = ""
            if item["public_at"] and not is_released(item):
                local = datetime.fromtimestamp(item["public_at"], BERLIN).strftime("%d.%m.%Y um %H:%M")
                release_label = f"<p>Vorab für Mitglieder · öffentlich ab {local} Uhr</p>"
            elif not item["public_at"]:
                release_label = "<p>Exklusiv für Mitglieder</p>"
            player = (f'<p><a href="{prefix}/watch/{escape(item["video_id"], quote=True)}">Video ansehen</a></p>'
                      if item["kind"] == "video" else
                      f'<audio controls preload="none" src="{root}/audio/{item["id"]}"></audio>')
            contents.append(f'<article class="card"><h3>{title}</h3>{release_label}{player}</article>')
        channel_link = f'{prefix}/@{escape(channel["name"], quote=True)}'
        body = (f'<section class="card"><h2>{escape(channel["title"])}</h2><p>'
                f'<a href="{channel_link}">Zum Kanal</a> · <a href="{channel_link}/membership">Mitgliedschaft ansehen</a></p></section>')
        if rights:
            body += '<p>Du bist im exklusiven Mitgliederbereich. Angezeigt werden die Funktionen deiner Stufe.</p>'
        if live:
            body += f'<p><a class="button" href="{prefix}/live/{channel_id}">Exklusiven Livestream öffnen</a></p>'
        body += "".join(contents) or '<p>Derzeit keine Inhalte für deinen Zugang.</p>'
        for kind, entries in posts.items():
            label = "Mitglieder-Nachrichten" if kind == "chat" else "Projektideen & Notizen"
            rows = "".join(f'<li><strong>{escape(row["username"])}</strong> · {escape(str(row["created_at"]))}'
                           f'<p style="white-space:pre-wrap;overflow-wrap:anywhere">{escape(row["body"])}</p></li>' for row in entries)
            live_list = ' id="club-chat-messages"' if kind == "chat" else ""
            body += (f'<section class="card"><h2>{label}</h2><form method="post" action="{root}/{kind}">'
                     f'<label>Beitrag<textarea name="body" maxlength="4000" required></textarea></label>'
                     f'<button>Hinzufügen</button></form><ul{live_list}>{rows}</ul></section>')
        if "chat" in rights:
            body += f"""<script>
            (() => {{
                const list = document.getElementById('club-chat-messages');
                let signature = '';
                async function refresh() {{
                    try {{
                        if (document.hidden) return;
                        const response = await fetch('{root}/chat/messages', {{cache:'no-store'}});
                        if (response.status === 403 || response.status === 401) {{
                            list.replaceChildren();
                            list.closest('section').querySelector('form').hidden = true;
                            clearInterval(timer);
                            return;
                        }}
                        if (!response.ok) return;
                        const messages = await response.json();
                        const next = JSON.stringify(messages);
                        if (signature === next) return;
                        signature = next;
                        list.replaceChildren(...messages.map(message => {{
                            const row = document.createElement('li');
                            const author = document.createElement('strong');
                            author.textContent = message.username;
                            const body = document.createElement('p');
                            body.style.whiteSpace = 'pre-wrap';
                            body.style.overflowWrap = 'anywhere';
                            body.textContent = message.body;
                            row.append(author, ' · ' + message.created_at, body);
                            return row;
                        }}));
                    }} catch (_) {{ /* Retry during the next refresh. */ }}
                }}
                const timer = setInterval(refresh, 8000);
            }})();
            </script>"""
        response = page("Kanal-Mitgliederbereich", body, user["username"] if user else None)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.get("/channels/{channel_id}/club/chat/messages")
    def club_chat_messages(channel_id: int, request: Request):
        user = current(request)
        with database() as db:
            if not user or "chat" not in viewer_rights(db, channel_id, user):
                raise HTTPException(403)
            messages = [{"username": row["username"], "body": row["body"], "created_at": str(row["created_at"])}
                        for row in club_posts(db, channel_id, "chat")]
        return JSONResponse(messages, headers={"Cache-Control": "private, no-store"})

    @app.post("/channels/{channel_id}/club/{kind}")
    def post_club(channel_id: int, kind: str, request: Request, body: str = Form(..., max_length=4000)):
        user = current(request)
        if kind not in {"chat", "notes"}:
            raise HTTPException(404)
        with database() as db:
            if not user or kind not in viewer_rights(db, channel_id, user):
                raise HTTPException(403)
            if not body.strip():
                raise HTTPException(422)
            db.execute("INSERT INTO channel_club_posts(channel_id,user_id,kind,body) VALUES (?,?,?,?)",
                       (channel_id, user["id"], kind, body.strip()))
        return RedirectResponse(f"{prefix}/channels/{channel_id}/club", status_code=303)

    @app.get("/channels/{channel_id}/club/audio/{item_id}")
    def club_audio(channel_id: int, item_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", item_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            require_channel_visibility(db, channel_id, user)
            item = db.execute("SELECT * FROM channel_club_media WHERE id=? AND channel_id=? AND kind='song'",
                              (item_id, channel_id)).fetchone()
            if not item or (not is_released(item) and "song" not in viewer_rights(db, channel_id, user)):
                raise HTTPException(404)
        path = data_dir() / "member-audio" / item_id
        if not path.is_file() or item["extension"] not in AUDIO_TYPES:
            raise HTTPException(404)
        return FileResponse(path, media_type=AUDIO_TYPES[item["extension"]],
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
