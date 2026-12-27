import os
import hmac
import secrets
import uuid
from datetime import datetime
from urllib.parse import urlsplit
from flask import request, session, redirect, url_for, flash, render_template_string, jsonify
from sqlalchemy import inspect, text
from werkzeug.security import generate_password_hash

import app as core
from app import app, db, User, Post, Relation, Message, current_user, render_page, save_upload, clean_nickname, parse_list


# =========================================================
# 1. NEUE DATENBANK-MODELLE FÜR VERSION 5
# =========================================================
class ArtistTrack(db.Model):
    __tablename__ = "artist_tracks"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title = db.Column(db.String(150), nullable=False)
    audio_file = db.Column(db.String(255), default="")
    cover_file = db.Column(db.String(255), default="")
    embed_url = db.Column(db.String(500), default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))


class ForumTopic(db.Model):
    __tablename__ = "forum_topics"
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(80), nullable=False, default="Allgemein")
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    is_pinned = db.Column(db.Boolean, default=False)
    views = db.Column(db.Integer, default=0)
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    user = db.relationship("User")


class ForumReply(db.Model):
    __tablename__ = "forum_replies"
    id = db.Column(db.Integer, primary_key=True)
    topic_id = db.Column(db.Integer, db.ForeignKey("forum_topics.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    user = db.relationship("User")
    topic = db.relationship("ForumTopic", backref=db.backref("replies", lazy=True, cascade="all, delete-orphan"))


class CommunityGroup(db.Model):
    __tablename__ = "community_groups"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(140), nullable=False)
    slug = db.Column(db.String(140), unique=True, nullable=False)
    category = db.Column(db.String(80), default="Community")
    description = db.Column(db.Text, default="")
    cover = db.Column(db.String(255), default="")
    privacy = db.Column(db.String(20), default="public")  # public | private
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))
    owner = db.relationship("User")


class CommunityGroupMember(db.Model):
    __tablename__ = "community_group_members"
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("community_groups.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role = db.Column(db.String(20), default="member")  # admin | mod | member
    user = db.relationship("User")


class CommunityGroupPost(db.Model):
    __tablename__ = "community_group_posts"
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("community_groups.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    content = db.Column(db.Text, nullable=False)
    media_file = db.Column(db.String(255), default="")
    media_type = db.Column(db.String(20), default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    user = db.relationship("User")


class LiveStream(db.Model):
    __tablename__ = "live_streams"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default="")
    stream_url = db.Column(db.String(500), nullable=False)  # MediaMTX player URL oder externer Stream
    publish_key = db.Column(db.String(64), nullable=False, default="")
    stream_mode = db.Column(db.String(20), nullable=False, default="browser")
    is_live = db.Column(db.Boolean, default=True)
    started_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    user = db.relationship("User")


# Dynamische Spalten-Erweiterung auf User-Modell für Seiten & Artist-Links
if not hasattr(User, "is_page"):
    User.is_page = db.Column(db.Boolean, default=False)
    User.owner_id = db.Column(db.Integer, nullable=True)
    User.page_category = db.Column(db.String(100), default="")
    User.spotify_url = db.Column(db.String(300), default="")
    User.soundcloud_url = db.Column(db.String(300), default="")
    User.apple_music_url = db.Column(db.String(300), default="")
    User.youtube_url = db.Column(db.String(300), default="")
    User.bandcamp_url = db.Column(db.String(300), default="")
    User.featured_embed = db.Column(db.String(500), default="")

core.DEFAULT_SETTINGS.setdefault("live_permission", "admins")  # admins | artists | all
core.DEFAULT_SETTINGS.setdefault("media_server_url", "")

with app.app_context():
    try:
        core.create_database_tables()
        live_stream_columns = {column["name"] for column in inspect(db.engine).get_columns("live_streams")}
        if "publish_key" not in live_stream_columns:
            db.session.execute(text("ALTER TABLE live_streams ADD COLUMN publish_key VARCHAR(64) NOT NULL DEFAULT ''"))
            db.session.commit()
        if "stream_mode" not in live_stream_columns:
            db.session.execute(text("ALTER TABLE live_streams ADD COLUMN stream_mode VARCHAR(20) NOT NULL DEFAULT 'browser'"))
            db.session.commit()
        v5_alters = [
            "ALTER TABLE users ADD COLUMN is_page BOOLEAN DEFAULT FALSE",
            "ALTER TABLE users ADD COLUMN owner_id INTEGER",
            "ALTER TABLE users ADD COLUMN page_category VARCHAR(100) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN spotify_url VARCHAR(300) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN soundcloud_url VARCHAR(300) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN apple_music_url VARCHAR(300) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN youtube_url VARCHAR(300) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN bandcamp_url VARCHAR(300) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN featured_embed VARCHAR(500) DEFAULT ''"
        ]
        for st in v5_alters:
            try:
                db.session.execute(text(st))
                db.session.commit()
            except Exception:
                db.session.rollback()
    except Exception as e:
        db.session.rollback()
        print("V5 Schema Info:", e)


# =========================================================
# 2. GLOBALE KONTEXT-DATEN FÜR HEADER, SWITCHER & ARTIST-TAB
# =========================================================
def get_master_user():
    u = current_user()
    if not u:
        return None
    if getattr(u, "owner_id", None):
        return db.session.get(User, u.owner_id) or u
    return u


@app.context_processor
def inject_v5_globals():
    u = current_user()
    master = get_master_user()
    owned_pages = []
    if master:
        owned_pages = User.query.filter_by(owner_id=master.id, is_page=True).order_by(User.id.asc()).all()
    active_streams = LiveStream.query.filter_by(is_live=True).count()
    return dict(
        master_user=master,
        owned_pages=owned_pages,
        active_streams_count=active_streams,
        ArtistTrack=ArtistTrack,
        Relation=Relation
    )


# =========================================================
# 3. IDENTITÄTS-WECHSLER & SEITEN-PLUGIN (WIE FACEBOOK PAGES)
# =========================================================
@app.get('/api/profile/fanpage-choices')
def fanpage_choices():
    master = get_master_user()
    if not master:
        return jsonify(error='Bitte zusätzlich bei SAL Social anmelden.'), 401
    pages = User.query.filter_by(owner_id=master.id, is_page=True).order_by(User.id).all()
    page_ids = [page.id for page in pages]
    selections = {item.social_user_id: item for item in core.SuiteProfileSelection.query.filter(
        core.SuiteProfileSelection.social_user_id.in_(page_ids)).all()}
    links = {item.social_page_id: item for item in core.PageMusicLink.query.filter(
        core.PageMusicLink.social_page_id.in_(page_ids)).all()}
    label_links = {item.social_page_id: item for item in core.PageMusicLabelLink.query.filter(
        core.PageMusicLabelLink.social_page_id.in_(page_ids)).all()} if page_ids else {}
    artists, page_channels, warnings = {}, {}, []
    if links:
        try:
            artists = {artist['id']: artist for artist in core.music_artist_catalog()}
        except (core.requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('Fanpage-Verknüpfungen konnten nicht geprüft werden: %s', exc)
            warnings.append('SAL Music ist nicht erreichbar; Video-Kanalzuordnungen konnten nicht geprüft werden.')
        else:
            for page in pages:
                link = links.get(page.id)
                if not link:
                    continue
                artist = artists.get(link.music_artist_id)
                if artist is None:
                    warnings.append(f'Das SAL-Music-Profil der Fanpage „{page.display_name}“ wurde nicht gefunden.')
                elif ('video_channel_id' not in artist or
                      (artist['video_channel_id'] is not None and
                       (type(artist['video_channel_id']) is not int or artist['video_channel_id'] < 0))):
                    warnings.append(f'Die Video-Kanalzuordnung der Fanpage „{page.display_name}“ ist ungültig.')
                else:
                    page_channels[page.id] = artist['video_channel_id'] or None
    if label_links:
        try:
            labels = {label['id']: label for label in core.music_label_catalog()}
        except (core.requests.RequestException, ValueError, KeyError, TypeError):
            labels = {}
        for page in pages:
            llink = label_links.get(page.id)
            if llink and page.id not in page_channels:
                lbl = labels.get(llink.music_label_id)
                if lbl and isinstance(lbl.get('video_channel_id'), int) and lbl['video_channel_id'] > 0:
                    page_channels[page.id] = lbl['video_channel_id']
    for item in core.PageVideoLink.query.filter(core.PageVideoLink.social_page_id.in_(page_ids)).all():
        page_channels[item.social_page_id] = item.video_channel_id
    csrf = session.setdefault('fanpage_switch_csrf', secrets.token_urlsafe(32))
    response = jsonify(csrf_token=csrf, selected=current_user().id, master_id=master.id, warnings=warnings, pages=[
        {'id': page.id, 'name': page.display_name, 'nickname': page.nickname, 'avatar': page.avatar or '',
         'music_artist_id': links[page.id].music_artist_id if page.id in links else (
             selections[page.id].music_artist_id if page.id in selections else None),
         'music_label_id': label_links[page.id].music_label_id if page.id in label_links else None,
         'video_channel_id': page_channels.get(page.id)
             if page.id in page_channels or page.id in links or page.id in label_links else (selections[page.id].video_channel_id if page.id in selections else None)}
        for page in pages])
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/api/profile/fanpage-select')
def select_fanpage():
    master = get_master_user()
    if not master:
        return jsonify(error='Bitte zusätzlich bei SAL Social anmelden.'), 401
    csrf = session.get('fanpage_switch_csrf', '')
    if not csrf or not hmac.compare_digest(csrf, request.form.get('csrf_token', '')):
        return jsonify(error='Ungültige Anfrage.'), 403
    page_id = request.form.get('page_id', type=int)
    page = master if page_id == master.id else User.query.filter_by(id=page_id, owner_id=master.id, is_page=True).first()
    if not page:
        return jsonify(error='Diese Fanpage gehört nicht zu deinem Konto.'), 403
    session['user_id'] = page.id
    response = jsonify(ok=True, nickname=page.nickname)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route("/seiten", methods=["GET", "POST"])
def manage_pages():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    master = get_master_user()

    if request.method == "POST":
        nick = clean_nickname(request.form["nickname"].strip())
        dname = request.form["display_name"].strip()
        pcat = request.form.get("page_category", "Künstler / Band").strip()
        bio = request.form.get("bio", "").strip()
        is_artist = request.form.get("is_artist") == "1"

        if User.query.filter(db.func.lower(User.nickname) == nick.lower()).first():
            flash("Dieser @Seiten-Nickname ist bereits vergeben.")
            return redirect(url_for("manage_pages"))

        av_file, _ = save_upload(request.files.get("avatar"))
        cov_file, _ = save_upload(request.files.get("cover"))

        new_page = User(
            username=f"page_{uuid.uuid4().hex[:8]}",
            nickname=nick,
            password_hash=generate_password_hash(uuid.uuid4().hex),
            display_name=dname,
            age=master.age,
            city=request.form.get("city", master.city).strip(),
            plz_prefix=master.plz_prefix,
            looking_for=pcat,
            bio=bio or f"Offizielle Seite von {dname}",
            avatar=av_file,
            cover=cov_file,
            is_page=True,
            owner_id=master.id,
            page_category=pcat,
            profile_badges="ARTIST,Musiker" if is_artist else "VIP"
        )
        db.session.add(new_page)
        db.session.commit()
        session["user_id"] = new_page.id
        flash(f"Deine Seite '{dname}' (@{nick}) wurde erstellt! Du bist jetzt direkt als diese Seite eingeloggt.")
        return redirect(url_for("profile_by_nick", nickname=new_page.nickname))

    all_pages = User.query.filter_by(is_page=True).order_by(User.id.desc()).all()
    return render_page("""
    <div class="split-layout">
        <div class="card">
            <h3>➕ Neue Seite erstellen</h3>
            <p style="font-size:0.84rem; color:var(--muted); margin-bottom:1rem;">
                Erstelle eine offizielle Seite für dein Künstler-Projekt, deine Musik oder dein Unternehmen.
                Du kannst oben rechts im Menü jederzeit zwischen deinem Hauptprofil und deinen Seiten wechseln,
                Fans sammeln, aber auch wie ein echtes Profil Freunde haben und chatten!
            </p>
            <form method="post" enctype="multipart/form-data">
                <div class="form-group"><label>Seiten-Name (z.B. Mein Projekt Official) *</label><input name="display_name" required></div>
                <div class="form-group"><label>@Nickname für deine Profil-URL *</label><input name="nickname" placeholder="MeinProjekt" required></div>
                <div class="form-group">
                    <label>Kategorie *</label>
                    <select name="page_category">
                        <option value="Künstler / Musiker">🎵 Künstler / Musiker</option>
                        <option value="Band / Musikprojekt">🎸 Band / Musikprojekt</option>
                        <option value="Unternehmen / Marke">🏢 Unternehmen / Marke</option>
                        <option value="Community / Verein">🤝 Community / Verein</option>
                        <option value="Creator / Podcast">🎙️ Creator / Podcast</option>
                    </select>
                </div>
                <div class="form-group">
                    <label style="display:flex; gap:0.5rem; align-items:center; cursor:pointer;">
                        <input type="checkbox" name="is_artist" value="1" checked style="width:auto;">
                        <span>🎵 Artist- & Musik-Hub für diese Seite aktivieren</span>
                    </label>
                </div>
                <div class="form-group"><label>Ort / Sitz</label><input name="city" value="{{ user.city }}"></div>
                <div class="form-group"><label>Profilbild / Logo</label><input type="file" name="avatar" accept="image/*"></div>
                <div class="form-group"><label>Titelbild / Banner</label><input type="file" name="cover" accept="image/*"></div>
                <div class="form-group"><label>Kurzbeschreibung</label><textarea name="bio" rows="3"></textarea></div>
                <button type="submit" style="width:100%;">🚀 Seite jetzt anlegen</button>
            </form>
        </div>

        <div>
            <div class="card">
                <h3>🔄 Deine Seiten (Schnellwechsel)</h3>
                <div style="display:flex; gap:0.6rem; flex-wrap:wrap; margin-top:0.8rem;">
                    <a href="{{ url_for('switch_account', target_id=master_user.id) }}" class="btn {{ '' if user.id == master_user.id else 'btn-secondary' }}">
                        👤 Hauptprofil: {{ master_user.display_name }}
                    </a>
                    {% for pg in owned_pages %}
                        <a href="{{ url_for('switch_account', target_id=pg.id) }}" class="btn {{ '' if user.id == pg.id else 'btn-secondary' }}">
                            🚩 {{ pg.display_name }} (@{{ pg.nickname }})
                        </a>
                    {% endfor %}
                </div>
            </div>

            <h3 style="margin:1rem 0 0.8rem;">🌟 Entdecke offizielle Seiten & Künstler</h3>
            <div class="grid">
                {% for p in all_pages %}
                <div class="card" style="display:flex; flex-direction:column; justify-content:space-between;">
                    <div>
                        <div style="display:flex; gap:0.8rem; align-items:center;">
                            <img src="{{ '/static/uploads/' + p.avatar if p.avatar else 'https://ui-avatars.com/api/?background=8b5cf6&color=fff&name=' + p.display_name }}" class="avatar-sm">
                            <div>
                                <h4><a href="{{ url_for('profile_by_nick', nickname=p.nickname) }}" style="color:var(--text);">{{ p.display_name }}</a></h4>
                                <span style="font-size:0.78rem; color:var(--accent);">{{ p.page_category or 'Offizielle Seite' }}</span>
                            </div>
                        </div>
                        <p style="font-size:0.88rem; color:var(--text); margin:0.6rem 0;">{{ p.bio[:140] }}</p>
                    </div>
                    <div style="display:flex; gap:0.4rem; margin-top:0.8rem;">
                        <a href="{{ url_for('profile_by_nick', nickname=p.nickname) }}" class="btn btn-secondary btn-sm" style="flex:1;">Seite ansehen</a>
                        <form method="post" action="{{ url_for('toggle_fan', page_id=p.id) }}" style="flex:1;">
                            <button type="submit" class="btn btn-sm" style="width:100%;">⭐ Fan werden</button>
                        </form>
                    </div>
                </div>
                {% else %}
                <p style="color:var(--muted);">Noch keine Seiten erstellt.</p>
                {% endfor %}
            </div>
        </div>
    </div>
    """, all_pages=all_pages)


@app.route("/switch-identity/<int:target_id>")
def switch_account(target_id):
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    master = get_master_user()
    target = User.query.get_or_404(target_id)
    if target.id == master.id or target.owner_id == master.id or master.is_admin:
        session["user_id"] = target.id
        flash(f"🔄 Du bist jetzt unterwegs als: {target.display_name} (@{target.nickname})")
        return redirect(url_for("profile_by_nick", nickname=target.nickname))
    flash("Keine Berechtigung für diesen Account-Wechsel.")
    return redirect(url_for("discover"))


@app.route("/page/<int:page_id>/fan", methods=["POST"])
def toggle_fan(page_id):
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    page = User.query.get_or_404(page_id)
    existing = Relation.query.filter_by(from_user_id=u.id, to_user_id=page_id, rel_type="fan").first()
    if existing:
        db.session.delete(existing)
        flash(f"Du bist kein Fan von {page.display_name} mehr.")
    else:
        db.session.add(Relation(from_user_id=u.id, to_user_id=page_id, rel_type="fan", status="accepted"))
        flash(f"⭐ Du bist jetzt offizieller Fan von {page.display_name}!")
    db.session.commit()
    return redirect(request.referrer or url_for("profile_by_nick", nickname=page.nickname))


# =========================================================
# 4. ARTIST MUSIK-HUB (STREAMING-LINKS & EIGENE SONGS HOCHLADEN)
# =========================================================
@app.route("/artist/save-links", methods=["POST"])
def save_artist_links():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    u.spotify_url = request.form.get("spotify_url", "").strip()
    u.soundcloud_url = request.form.get("soundcloud_url", "").strip()
    u.apple_music_url = request.form.get("apple_music_url", "").strip()
    u.youtube_url = request.form.get("youtube_url", "").strip()
    u.bandcamp_url = request.form.get("bandcamp_url", "").strip()
    u.featured_embed = request.form.get("featured_embed", "").strip()
    db.session.commit()
    flash("🎵 Deine Künstler-Links & Player wurden gespeichert!")
    return redirect(url_for("profile_by_nick", nickname=u.nickname, tab="music"))


@app.route("/artist/upload-track", methods=["POST"])
def upload_artist_track():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    title = request.form.get("title", "").strip()
    embed_url = request.form.get("embed_url", "").strip()
    af, atype = save_upload(request.files.get("audio_file"))
    cf, ctype = save_upload(request.files.get("cover_file"))
    if title and (af or embed_url):
        db.session.add(ArtistTrack(
            user_id=u.id, title=title,
            audio_file=af if atype == "audio" else "",
            cover_file=cf if ctype == "image" else "",
            embed_url=embed_url
        ))
        db.session.commit()
        flash(f"🎶 Song '{title}' wurde zu deinem Musik-Profil hinzugefügt!")
    return redirect(url_for("profile_by_nick", nickname=u.nickname, tab="music"))


@app.route("/artist/delete-track/<int:track_id>", methods=["POST"])
def delete_artist_track(track_id):
    u = current_user()
    t = ArtistTrack.query.get_or_404(track_id)
    if u and (t.user_id == u.id or u.is_admin):
        db.session.delete(t)
        db.session.commit()
    return redirect(url_for("profile_by_nick", nickname=u.nickname, tab="music"))


# =========================================================
# 5. FORUM-MODUL (/forum)
# =========================================================
FORUM_CATEGORIES = [
    "💬 Allgemein & Austausch",
    "❤️ Kennenlernen & Beziehungen",
    "🎵 Musik, Kunst & Kreatives",
    "🧠 Mental Health, Skills & Selbsthilfe",
    "💻 IT, Technik & Open Source"
]


@app.route("/forum", methods=["GET", "POST"])
def forum_index():
    u = current_user()
    cat_filter = request.args.get("cat", "").strip()

    if request.method == "POST":
        if not u:
            return redirect(url_for("login"))
        title = request.form["title"].strip()
        category = request.form["category"].strip()
        content = request.form["content"].strip()
        if title and content:
            topic = ForumTopic(title=title, category=category, content=content, user_id=u.id)
            db.session.add(topic)
            db.session.commit()
            flash("Dein Foren-Thema wurde erstellt!")
            return redirect(url_for("forum_topic", topic_id=topic.id))

    q = ForumTopic.query
    if cat_filter:
        q = q.filter_by(category=cat_filter)
    topics = q.order_by(ForumTopic.is_pinned.desc(), ForumTopic.id.desc()).all()

    return render_page("""
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.8rem; margin-bottom:1rem;">
        <h2>🏛️ Community-Forum – Themen & Diskussionen</h2>
        {% if user %}
            <button type="button" class="btn" onclick="document.getElementById('newTopicBox').style.display='block'">➕ Neues Thema erstellen</button>
        {% endif %}
    </div>

    <div class="badge-row" style="margin-bottom:1.2rem;">
        <a href="{{ url_for('forum_index') }}" class="badge {{ 'match' if not cat_filter else '' }}">Alle Kategorien</a>
        {% for c in categories %}
            <a href="{{ url_for('forum_index', cat=c) }}" class="badge {{ 'match' if cat_filter == c else '' }}">{{ c }}</a>
        {% endfor %}
    </div>

    {% if user %}
    <div id="newTopicBox" class="card" style="display:none;">
        <h3>✍️ Neues Thema im Forum eröffnen</h3>
        <form method="post" style="margin-top:0.8rem;">
            <div class="grid">
                <div class="form-group"><label>Titel des Themas *</label><input name="title" required></div>
                <div class="form-group">
                    <label>Kategorie *</label>
                    <select name="category">
                        {% for c in categories %}<option value="{{ c }}">{{ c }}</option>{% endfor %}
                    </select>
                </div>
            </div>
            <div class="form-group"><label>Dein Beitrag *</label><textarea name="content" rows="5" required></textarea></div>
            <button type="submit">Thema veröffentlichen</button>
        </form>
    </div>
    {% endif %}

    {% for t in topics %}
    <div class="card" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:1rem; padding:1rem 1.25rem;">
        <div>
            <span class="badge">{{ t.category }}</span>
            {% if t.is_pinned %}<span class="badge match">📌 Angepinnt</span>{% endif %}
            <h3 style="margin-top:0.35rem;"><a href="{{ url_for('forum_topic', topic_id=t.id) }}" style="color:var(--text);">{{ t.title }}</a></h3>
            <div style="font-size:0.8rem; color:var(--muted);">
                Von <a href="{{ url_for('profile_by_nick', nickname=t.user.nickname) }}">{{ t.user.display_name }} (@{{ t.user.nickname }})</a> • {{ t.created_at }}
            </div>
        </div>
        <div style="text-align:right;">
            <div style="font-weight:700; color:var(--accent);">💬 {{ t.replies|length }} Antworten</div>
            <div style="font-size:0.78rem; color:var(--muted);">👁️ {{ t.views }} Aufrufe</div>
        </div>
    </div>
    {% else %}
    <div class="card"><p style="color:var(--muted);">Noch keine Themen in dieser Kategorie. Starte die erste Diskussion!</p></div>
    {% endfor %}
    """, topics=topics, categories=FORUM_CATEGORIES, cat_filter=cat_filter)


@app.route("/forum/<int:topic_id>", methods=["GET", "POST"])
def forum_topic(topic_id):
    t = ForumTopic.query.get_or_404(topic_id)
    u = current_user()
    if request.method == "POST" and u:
        txt = request.form.get("content", "").strip()
        if txt:
            db.session.add(ForumReply(topic_id=t.id, user_id=u.id, content=txt))
            db.session.commit()
            flash("Antwort gespeichert!")
        return redirect(url_for("forum_topic", topic_id=t.id))

    t.views = (t.views or 0) + 1
    db.session.commit()

    return render_page("""
    <div style="margin-bottom:1rem;"><a href="{{ url_for('forum_index') }}" class="btn btn-secondary btn-sm">← Zurück zum Forum</a></div>
    <div class="card">
        <span class="badge">{{ t.category }}</span>
        <h2 style="margin:0.4rem 0;">{{ t.title }}</h2>
        <div style="display:flex; gap:0.6rem; align-items:center; margin-bottom:1rem;">
            <img src="{{ '/static/uploads/' + t.user.avatar if t.user.avatar else 'https://ui-avatars.com/api/?background=ec4899&color=fff&name=' + t.user.display_name }}" class="avatar-sm" style="width:34px;height:34px;">
            <div style="font-size:0.82rem; color:var(--muted);">
                Erstellt von <a href="{{ url_for('profile_by_nick', nickname=t.user.nickname) }}"><strong>{{ t.user.display_name }}</strong></a> am {{ t.created_at }}
            </div>
        </div>
        <div style="white-space:pre-line; padding:1rem; background:var(--bg); border-radius:10px; border:1px solid var(--border);">{{ t.content }}</div>
    </div>

    <h3 style="margin:1.2rem 0 0.8rem;">💬 Antworten ({{ t.replies|length }})</h3>
    {% for r in t.replies %}
    <div class="card" style="padding:1rem;">
        <div style="display:flex; gap:0.6rem; align-items:center; margin-bottom:0.5rem;">
            <img src="{{ '/static/uploads/' + r.user.avatar if r.user.avatar else 'https://ui-avatars.com/api/?background=8b5cf6&color=fff&name=' + r.user.display_name }}" class="avatar-sm" style="width:32px;height:32px;">
            <div>
                <a href="{{ url_for('profile_by_nick', nickname=r.user.nickname) }}"><strong>{{ r.user.display_name }}</strong></a>
                <span style="font-size:0.75rem; color:var(--muted);">• {{ r.created_at }}</span>
            </div>
        </div>
        <div style="white-space:pre-line;">{{ r.content }}</div>
    </div>
    {% endfor %}

    {% if user %}
    <form method="post" class="card">
        <h4>✍️ Antwort schreiben</h4>
        <div class="form-group" style="margin-top:0.5rem;"><textarea name="content" rows="4" placeholder="Deine Antwort..." required></textarea></div>
        <button type="submit">Antwort absenden</button>
    </form>
    {% endif %}
    """, t=t)


# =========================================================
# 6. GRUPPEN ERSTELLEN & VERWALTEN (/gruppen)
# =========================================================
@app.route("/gruppen", methods=["GET", "POST"])
def groups_list():
    u = current_user()
    if request.method == "POST" and u:
        name = request.form["name"].strip()
        slug = clean_nickname(name.lower())
        desc = request.form.get("description", "").strip()
        priv = request.form.get("privacy", "public")
        cov, _ = save_upload(request.files.get("cover"))

        if CommunityGroup.query.filter_by(slug=slug).first():
            slug = f"{slug}_{uuid.uuid4().hex[:4]}"

        grp = CommunityGroup(name=name, slug=slug, description=desc, privacy=priv, cover=cov, owner_id=u.id)
        db.session.add(grp)
        db.session.commit()
        db.session.add(CommunityGroupMember(group_id=grp.id, user_id=u.id, role="admin"))
        db.session.commit()
        flash(f"Gruppe '{name}' wurde gegründet!")
        return redirect(url_for("group_detail", slug=grp.slug))

    groups = CommunityGroup.query.order_by(CommunityGroup.id.desc()).all()
    return render_page("""
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:1rem;">
        <h2>👥 Community-Gruppen entdecken & gründen</h2>
        {% if user %}
            <button type="button" class="btn" onclick="document.getElementById('newGroupCard').style.display='block'">➕ Neue Gruppe gründen</button>
        {% endif %}
    </div>

    {% if user %}
    <div id="newGroupCard" class="card" style="display:none;">
        <h3>➕ Eigene Gruppe erstellen</h3>
        <form method="post" enctype="multipart/form-data" style="margin-top:0.8rem;">
            <div class="grid">
                <div class="form-group"><label>Gruppen-Name *</label><input name="name" placeholder="z.B. Berliner Spaziergänge & Talk" required></div>
                <div class="form-group">
                    <label>Sichtbarkeit</label>
                    <select name="privacy">
                        <option value="public">🌍 Öffentlich (Jeder kann beitreten)</option>
                        <option value="private">🔒 Privat</option>
                    </select>
                </div>
            </div>
            <div class="form-group"><label>Gruppen-Titelbild (optional)</label><input type="file" name="cover" accept="image/*"></div>
            <div class="form-group"><label>Beschreibung</label><textarea name="description" rows="3"></textarea></div>
            <button type="submit">Gruppe gründen</button>
        </form>
    </div>
    {% endif %}

    <div class="grid">
        {% for g in groups %}
        <div class="card" style="padding:0; overflow:hidden; display:flex; flex-direction:column; justify-content:space-between;">
            <div>
                <div style="height:110px; background:linear-gradient(135deg, #ec4899, #8b5cf6);">
                    {% if g.cover %}<img src="/static/uploads/{{ g.cover }}" style="width:100%; height:110px; object-fit:cover;">{% endif %}
                </div>
                <div style="padding:1rem;">
                    <h4><a href="{{ url_for('group_detail', slug=g.slug) }}" style="color:var(--text);">{{ g.name }}</a></h4>
                    <p style="font-size:0.84rem; color:var(--muted); margin:0.4rem 0;">{{ g.description[:120] }}</p>
                </div>
            </div>
            <div style="padding:0 1rem 1rem;">
                <a href="{{ url_for('group_detail', slug=g.slug) }}" class="btn btn-secondary btn-sm" style="width:100%;">Gruppe öffnen</a>
            </div>
        </div>
        {% else %}
        <p style="color:var(--muted);">Noch keine Gruppen vorhanden.</p>
        {% endfor %}
    </div>
    """, groups=groups)


@app.route("/gruppe/<slug>", methods=["GET", "POST"])
def group_detail(slug):
    grp = CommunityGroup.query.filter_by(slug=slug).first_or_404()
    u = current_user()
    is_member = bool(u and CommunityGroupMember.query.filter_by(group_id=grp.id, user_id=u.id).first())
    is_owner = bool(u and (grp.owner_id == u.id or u.is_admin))

    if request.method == "POST" and u:
        action = request.form.get("action")
        if action == "toggle_join":
            m = CommunityGroupMember.query.filter_by(group_id=grp.id, user_id=u.id).first()
            if m and grp.owner_id != u.id:
                db.session.delete(m)
                flash("Du hast die Gruppe verlassen.")
            elif not m:
                db.session.add(CommunityGroupMember(group_id=grp.id, user_id=u.id))
                flash("🎉 Du bist der Gruppe beigetreten!")
            db.session.commit()
        elif action == "post" and is_member:
            txt = request.form.get("content", "").strip()
            fn, mt = save_upload(request.files.get("media"))
            if txt or fn:
                db.session.add(CommunityGroupPost(group_id=grp.id, user_id=u.id, content=txt, media_file=fn, media_type=mt))
                db.session.commit()
        elif action == "edit_group" and is_owner:
            grp.name = request.form["name"].strip()
            grp.description = request.form["description"].strip()
            cov, _ = save_upload(request.files.get("cover"))
            if cov:
                grp.cover = cov
            db.session.commit()
            flash("Gruppen-Einstellungen gespeichert!")
        return redirect(url_for("group_detail", slug=grp.slug))

    members = CommunityGroupMember.query.filter_by(group_id=grp.id).all()
    posts = CommunityGroupPost.query.filter_by(group_id=grp.id).order_by(CommunityGroupPost.id.desc()).all()

    return render_page("""
    <div class="card" style="padding:0; overflow:hidden;">
        <div class="cover-wrap" style="height:190px;">
            {% if grp.cover %}<img src="/static/uploads/{{ grp.cover }}" class="cover-banner" style="height:190px;">{% endif %}
        </div>
        <div style="padding:1.25rem;">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.8rem;">
                <div>
                    <h2>👥 {{ grp.name }}</h2>
                    <p style="color:var(--muted); font-size:0.88rem;">Gründer: @{{ grp.owner.nickname }} • {{ members|length }} Mitglieder</p>
                </div>
                {% if user %}
                <form method="post">
                    <input type="hidden" name="action" value="toggle_join">
                    <button type="submit" class="btn {{ 'btn-secondary' if is_member else '' }}">
                        {{ '✓ Mitglied (Verlassen)' if is_member else '➕ Gruppe beitreten' }}
                    </button>
                </form>
                {% endif %}
            </div>
            <p style="margin-top:0.6rem;">{{ grp.description }}</p>
            {% if is_owner %}
                <button type="button" class="btn-secondary btn-sm" style="margin-top:0.8rem;" onclick="document.getElementById('editGrpBox').style.display='block'">⚙️ Gruppe verwalten</button>
                <form id="editGrpBox" method="post" enctype="multipart/form-data" style="display:none; margin-top:0.8rem; padding:0.8rem; background:var(--bg); border-radius:8px;">
                    <input type="hidden" name="action" value="edit_group">
                    <div class="form-group"><label>Gruppen-Name</label><input name="name" value="{{ grp.name }}"></div>
                    <div class="form-group"><label>Neues Banner</label><input type="file" name="cover" accept="image/*"></div>
                    <div class="form-group"><label>Beschreibung</label><textarea name="description" rows="2">{{ grp.description }}</textarea></div>
                    <button type="submit" class="btn-sm">Speichern</button>
                </form>
            {% endif %}
        </div>
    </div>

    {% if is_member %}
    <form method="post" enctype="multipart/form-data" class="card">
        <input type="hidden" name="action" value="post">
        <textarea name="content" rows="3" placeholder="Schreib etwas in die Gruppe '{{ grp.name }}'..." required></textarea>
        <div style="display:flex; justify-content:space-between; margin-top:0.5rem;">
            <input type="file" name="media" accept="image/*,video/*" style="width:auto;">
            <button type="submit">In Gruppe posten</button>
        </div>
    </form>
    {% endif %}

    {% for p in posts %}
    <div class="card">
        <div style="display:flex; gap:0.6rem; align-items:center; margin-bottom:0.5rem;">
            <img src="{{ '/static/uploads/' + p.user.avatar if p.user.avatar else 'https://ui-avatars.com/api/?background=ec4899&color=fff&name=' + p.user.display_name }}" class="avatar-sm" style="width:36px;height:36px;">
            <div>
                <a href="{{ url_for('profile_by_nick', nickname=p.user.nickname) }}"><strong>{{ p.user.display_name }}</strong></a>
                <div style="font-size:0.74rem; color:var(--muted);">{{ p.created_at }}</div>
            </div>
        </div>
        <p style="white-space:pre-line;">{{ p.content }}</p>
        {% if p.media_file %}
            <img src="/static/uploads/{{ p.media_file }}" style="max-width:100%; max-height:360px; border-radius:8px; margin-top:0.5rem;">
        {% endif %}
    </div>
    {% endfor %}
    """, grp=grp, is_member=is_member, is_owner=is_owner, members=members, posts=posts)


# =========================================================
# 7. LIVE-STREAM STUDIO (/live) – FÜR ADMINS (SPÄTER ÄNDERBAR)
# =========================================================
def user_can_stream(u):
    if not u:
        return False
    if u.is_admin:
        return True
    perm = core.get_setting("live_permission")
    if perm == "all":
        return True
    if perm == "artists" and ("ARTIST" in (u.profile_badges or "") or "Musiker" in (u.profile_badges or "")):
        return True
    return False


def normalize_media_server_url(value):
    value = value.strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Bitte eine HTTP(S)-Basis-URL ohne Pfad angeben, z. B. https://stream.example.de:8889.")
    try:
        parsed.port
    except ValueError as error:
        raise ValueError("Der Streaming-Port in der URL ist ungültig.") from error
    return f"{parsed.scheme}://{parsed.netloc}"


def get_media_server_url():
    configured_url = core.get_setting("media_server_url").strip()
    if configured_url:
        return normalize_media_server_url(configured_url)
    hostname = urlsplit("//" + request.host).hostname
    if not hostname:
        raise ValueError("Der Hostname des Streaming-Servers konnte nicht ermittelt werden.")
    host = f"[{hostname}]" if ":" in hostname else hostname
    return f"{request.scheme}://{host}:8889"


@app.route("/live", methods=["GET", "POST"])
def live_studio():
    u = current_user()
    can_go_live = user_can_stream(u)

    if request.method == "POST" and u:
        action = request.form.get("action")
        if action == "save_streaming_settings" and u.is_admin:
            try:
                core.set_setting("media_server_url", normalize_media_server_url(request.form.get("media_server_url", "")))
            except ValueError as error:
                flash(str(error))
                return redirect(url_for("live_studio"))
            db.session.commit()
            flash("Streaming-Server-Adresse gespeichert.")
        elif action == "save_perm" and u.is_admin:
            core.set_setting("live_permission", request.form.get("live_permission", "admins"))
            db.session.commit()
            flash("🔴 Live-Stream Berechtigung wurde angepasst!")
        elif action == "start_stream" and can_go_live:
            LiveStream.query.filter_by(user_id=u.id, is_live=True).update({"is_live": False})
            db.session.add(LiveStream(
                user_id=u.id,
                title=request.form["title"].strip(),
                description=request.form.get("description", "").strip(),
                stream_url=request.form["stream_url"].strip(),
                is_live=True
            ))
            db.session.commit()
            flash("🔴 Dein Live-Stream ist jetzt ON AIR!")
        elif action == "stop_stream":
            stream = LiveStream.query.get_or_404(int(request.form["stream_id"]))
            if stream.user_id != u.id and not u.is_admin:
                return "Keine Berechtigung, diesen Stream zu beenden.", 403
            stream.is_live = False
            db.session.commit()
            flash("Stream beendet.")
        return redirect(url_for("live_studio"))

    active_streams = LiveStream.query.filter_by(is_live=True).order_by(LiveStream.id.desc()).all()
    perm_mode = core.get_setting("live_permission")

    return render_page("""
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.8rem; margin-bottom:1rem;">
        <h2>🔴 Live-Stream Studio & Bühne</h2>
        <p style="font-size:0.82rem; color:var(--muted);">Ein als live markierter Streamraum bestätigt noch kein Videosignal. Den Verbindungsstatus im Sender-Cockpit prüfen.</p>
        {% if user and user.is_admin %}
        <form method="post" style="display:flex; gap:0.4rem; align-items:center;">
            <input type="hidden" name="action" value="save_perm">
            <span style="font-size:0.82rem; color:var(--muted);">Wer darf live gehen?</span>
            <select name="live_permission" style="width:auto; font-size:0.84rem;">
                <option value="admins" {% if perm_mode == 'admins' %}selected{% endif %}>🛠️ Nur Admins (Standard)</option>
                <option value="artists" {% if perm_mode == 'artists' %}selected{% endif %}>🎵 Admins & ARTIST-Profile</option>
                <option value="all" {% if perm_mode == 'all' %}selected{% endif %}>🌍 Alle Mitglieder</option>
            </select>
            <button type="submit" class="btn-sm">Speichern</button>
        </form>
        <form method="post" style="display:flex; gap:0.4rem; align-items:center; margin-top:0.5rem;">
            <input type="hidden" name="action" value="save_streaming_settings">
            <label for="media_server_url" style="font-size:0.82rem; color:var(--muted);">MediaMTX-URL:</label>
            <input id="media_server_url" name="media_server_url" type="url" placeholder="{{ request.scheme }}://{{ request.host.split(':')[0] }}:8889" value="{{ cfg.media_server_url }}" style="width:min(360px, 100%);">
            <button type="submit" class="btn-sm">Speichern</button>
        </form>
        <p style="font-size:0.75rem; color:var(--muted); margin-top:0.35rem;">Leer lassen für lokale Tests. Für HTTPS-Betrieb muss hier die HTTPS-Adresse des MediaMTX-Reverse-Proxys stehen.</p>
        {% endif %}
    </div>

    {% if can_go_live %}
    <div class="card" style="border-color:#ef4444;">
        <h3>🎥 Live-Studio (Kamera / Mikrofon / Bildschirm)</h3>
        <p style="color:var(--muted); font-size:0.83rem; margin-bottom:0.8rem;">Wähle „Direkt über Browser“, starte das Cockpit und klicke dort auf „Übertragung starten“. Erlaube anschließend Kamera und Mikrofon. Dafür muss MediaMTX erreichbar sein; HTTPS ist außer auf localhost erforderlich.</p>
        <p style="color:var(--muted); font-size:0.83rem; margin-bottom:0.8rem;">Am Gerät des Senders ist normalerweise keine Portfreigabe nötig. Der Streaming-Server muss jedoch über das Netzwerk erreichbar sein; je nach Verbindung sind dort WebRTC-Ports oder ein TURN-Relay erforderlich. OBS kann RTMP oder WHIP verwenden.</p>
        <p style="margin-bottom:0.8rem;"><a class="btn btn-secondary" href="{{ url_for('live_preview') }}">🎛️ Lokale Studio-Vorschau (ohne Übertragung)</a></p>
        <form method="post" action="{{ url_for('start_direct_browser_stream') }}" style="background:rgba(239,68,68,0.12); padding:1rem; border-radius:10px; border:1px solid #ef4444; margin-bottom:1.2rem;">
            <div class="grid">
                <div class="form-group"><label>Titel deines Live-Streams *</label><input name="title" value="🔴 SAL Live Talk – Jetzt Live!" required></div>
                <div class="form-group"><label>Thema / Hinweis für Zuschauer</label><input name="description" placeholder="Schreibt gerne direkt in den Live-Chat!"></div>
            </div>
            <div class="form-group">
                <label>Wie möchtest du streamen? *</label>
                <select name="stream_mode">
                    <option value="browser">🎥 Direkt über Browser (Webcam / Mikrofon / Bildschirm teilen)</option>
                    <option value="obs">📡 Über OBS Studio (RTMP Stream-Server & Stream-Schlüssel)</option>
                </select>
            </div>
            <button type="submit" class="btn-danger" style="width:100%; padding:0.75rem; font-size:1rem;">
                🔴 Jetzt Live-Cockpit starten (Kamera oder OBS Studio)
            </button>
        </form>
        <h4 style="color:var(--muted); margin-bottom:0.5rem;">— Oder externen Stream-Link (YouTube / HLS) einbinden —</h4>
        <p style="font-size:0.83rem; color:var(--muted); margin-bottom:0.8rem;">
            Unterstützt YouTube-Live Embed-Links, Twitch, VDO.Ninja Räume (z.B. <code>https://example.local/?view=...</code>), Owncast oder direkte HLS-Streams (<code>.m3u8</code>).
        </p>
        <form method="post">
            <input type="hidden" name="action" value="start_stream">
            <div class="grid">
                <div class="form-group"><label>Stream-Titel *</label><input name="title" placeholder="z.B. SAL Live Talk – Ruf rein!" required></div>
                <div class="form-group"><label>Stream-URL / Embed-Link / .m3u8 *</label><input name="stream_url" placeholder="https://..." required></div>
            </div>
            <div class="form-group"><label>Beschreibung / Call-In Nummer</label><input name="description" placeholder="z.B. Heute sprechen wir offen über..."></div>
            <button type="submit" class="btn-danger">🔴 Jetzt LIVE gehen</button>
        </form>
    </div>
    {% elif not user %}
    <div class="card"><p>Zum Starten eines Streams bitte zuerst <a href="{{ url_for('login') }}">anmelden</a>.</p></div>
    {% else %}
    <div class="card"><p>Dein Konto hat derzeit keine Berechtigung zum Streamen. Ein Administrator kann sie im Live-Bereich freigeben.</p></div>
    {% endif %}

    {% for s in active_streams %}
    <div class="card" id="stream-{{ s.id }}">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.8rem;">
            <div>
                <span class="badge" style="background:#dc2626; color:white; border:none;">🔴 LIVE ON AIR</span>
                <strong style="font-size:1.15rem; margin-left:0.5rem;">{{ s.title }}</strong>
                <div style="font-size:0.82rem; color:var(--muted);">Stream von <a href="{{ url_for('profile_by_nick', nickname=s.user.nickname) }}">{{ s.user.display_name }}</a> • Start: {{ s.started_at }}</div>
            </div>
            {% if user and (user.id == s.user_id or user.is_admin) %}
            <div style="display:flex; gap:0.4rem;">
                {% if s.publish_key %}<a href="{{ url_for('live_broadcaster_cockpit', stream_id=s.id) }}" class="btn btn-secondary btn-sm">🎛️ Sender-Cockpit öffnen</a>{% endif %}
                <form method="post" style="display:inline;">
                <input type="hidden" name="action" value="stop_stream">
                <input type="hidden" name="stream_id" value="{{ s.id }}">
                <button type="submit" class="btn-danger btn-sm">⏹️ Stream beenden</button>
            </form></div>
            {% endif %}
        </div>

        <div class="split-layout" style="grid-template-columns: 1fr 310px;">
            <div style="background:#000; border-radius:12px; overflow:hidden; aspect-ratio:16/9; max-height:520px; width:100%;">
                {% if s.stream_url.endswith('.m3u8') or s.stream_url.endswith('.mp4') %}
                    <video src="{{ s.stream_url }}" controls autoplay style="width:100%; height:100%;"></video>
                {% else %}
                    <iframe src="{{ s.stream_url }}" style="width:100%; height:100%; border:none;" allow="autoplay; camera; microphone; fullscreen" allowfullscreen></iframe>
                {% endif %}
            </div>
            <div style="background:var(--bg); border:1px solid var(--border); border-radius:12px; display:flex; flex-direction:column; height:380px;">
                <div style="padding:0.55rem 0.8rem; border-bottom:1px solid var(--border); font-weight:700;">💬 Live-Chat zum Stream</div>
                <div id="viewerChat-{{ s.id }}" style="flex:1; overflow-y:auto; padding:0.65rem; font-size:0.84rem;"></div>
                {% if user %}
                <form onsubmit="sendViewerChat(event, {{ s.id }})" style="display:flex; gap:0.3rem; padding:0.45rem; border-top:1px solid var(--border);">
                    <input type="text" id="viewerInput-{{ s.id }}" placeholder="Nachricht..." required>
                    <button type="submit" class="btn-sm">➤</button>
                </form>
                {% endif %}
            </div>
        </div>
        <script>
        async function pollViewerChat_{{ s.id }}() {
            const r = await fetch('/api/live-chat/{{ s.id }}');
            if (!r.ok) return;
            const d = await r.json();
            const b = document.getElementById('viewerChat-{{ s.id }}');
            if (b) {
                b.replaceChildren(...d.messages.map(m => {
                    const line = document.createElement('div');
                    line.style.marginBottom = '4px';
                    const sender = document.createElement('strong');
                    sender.style.color = 'var(--accent)';
                    sender.textContent = m.sender + ': ';
                    line.append(sender, document.createTextNode(m.content));
                    return line;
                }));
                b.scrollTop = b.scrollHeight;
            }
        }
        async function sendViewerChat(e, sid) {
            e.preventDefault();
            const i = document.getElementById('viewerInput-' + sid);
            const t = i.value.trim();
            if (!t) return;
            i.value = '';
            await fetch('/api/live-chat/' + sid, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({content:t})});
            pollViewerChat_{{ s.id }}();
        }
        pollViewerChat_{{ s.id }}();
        setInterval(pollViewerChat_{{ s.id }}, 3000);
        </script>
        {% if s.description %}<p style="margin-top:0.8rem; color:var(--text);">{{ s.description }}</p>{% endif %}
    </div>
    {% else %}
    <div class="card" style="text-align:center; padding:2.5rem;">
        <h3>📺 Aktuell ist kein Stream live</h3>
        <p style="color:var(--muted); margin-top:0.4rem;">Schau später wieder vorbei oder starte selbst eine Übertragung, sobald du freigeschaltet bist.</p>
    </div>
    {% endfor %}
    """, active_streams=active_streams, can_go_live=can_go_live, perm_mode=perm_mode)


# =========================================================
# 8. VEREINFACHTE HANDY-CHAT-ANSICHT (/m/chat)
# =========================================================
@app.route("/m/chat")
def mobile_chat_view():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    contacts = User.query.filter(User.id != u.id).order_by(User.id.desc()).limit(40).all()
    groups = core.ChatGroup.query.order_by(core.ChatGroup.id.desc()).all()

    return render_page("""
    <div class="card" style="padding:0.9rem;">
        <h3 style="margin-bottom:0.75rem;">📱 Handy-Messenger ({{ user.display_name }})</h3>
        <p style="font-size:0.82rem; color:var(--muted); margin-bottom:0.8rem;">Tippe auf einen Kontakt oder eine Gruppe, um den Vollbild-Chat inkl. Sprachnachrichten & Fotos zu öffnen:</p>

        {% if groups %}
            <div style="font-size:0.75rem; color:var(--muted); margin:0.5rem 0; text-transform:uppercase;">👥 Gruppen-Chats</div>
            {% for g in groups %}
                <div onclick="openMiniChat({{ g.id }}, '👥 {{ g.name|replace(\"'\", \"\") }}', true)" style="display:flex; align-items:center; gap:0.75rem; padding:0.7rem; background:var(--bg); border-radius:10px; margin-bottom:0.5rem; cursor:pointer; border:1px solid var(--border);">
                    <div style="width:42px;height:42px;border-radius:50%;background:var(--accent2);display:flex;align-items:center;justify-content:center;">👥</div>
                    <div><strong>{{ g.name }}</strong><div style="font-size:0.75rem;color:var(--muted);">Gruppen-Raum</div></div>
                </div>
            {% endfor %}
        {% endif %}

        <div style="font-size:0.75rem; color:var(--muted); margin:0.8rem 0 0.4rem; text-transform:uppercase;">👤 Direkte Kontakte</div>
        {% for c in contacts %}
            <div onclick="openMiniChat({{ c.id }}, '{{ c.display_name|replace(\"'\", \"\") }}', false)" style="display:flex; align-items:center; justify-content:space-between; padding:0.7rem; background:var(--bg); border-radius:10px; margin-bottom:0.5rem; cursor:pointer; border:1px solid var(--border);">
                <div style="display:flex; align-items:center; gap:0.75rem;">
                    <img src="{{ '/static/uploads/' + c.avatar if c.avatar else 'https://ui-avatars.com/api/?background=ec4899&color=fff&name=' + c.display_name }}" class="avatar-sm">
                    <div>
                        <strong>{{ c.display_name }}</strong> {% if c.is_page %}<span class="badge">Seite</span>{% endif %}
                        <div style="font-size:0.75rem; color:var(--muted);">@{{ c.nickname }} • {{ c.city }}</div>
                    </div>
                </div>
                <span class="btn btn-sm">💬 Chatten</span>
            </div>
        {% endfor %}
    </div>
    """, contacts=contacts, groups=groups)
