import os
import re
import uuid
import smtplib
import subprocess
import hmac
import secrets
import jwt
from datetime import datetime, date
from email.message import EmailMessage
from urllib.parse import urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from flask import Flask, request, session, redirect, url_for, render_template_string, flash, jsonify, send_from_directory, abort
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import make_url
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key-v4-sal")
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL", "sqlite:////app/data/dating.db")
if os.environ.get('SAL_SOCIAL_DB_HOST'):
    database_url = make_url(app.config['SQLALCHEMY_DATABASE_URI'])
    if database_url.get_backend_name() == 'postgresql':
        app.config['SQLALCHEMY_DATABASE_URI'] = database_url.set(host=os.environ['SAL_SOCIAL_DB_HOST']).render_as_string(hide_password=False)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 120 * 1024 * 1024  # 120 MB für Video- & Audio-Uploads

UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "static", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
ALLOWED_IMG = {"png", "jpg", "jpeg", "gif", "webp", "svg"}
ALLOWED_VID = {"mp4", "webm", "ogg", "mov"}
ALLOWED_AUD = {"webm", "ogg", "mp3", "wav", "m4a"}

db = SQLAlchemy(app)

AVAILABLE_BADGES = ["VIP", "ARTIST", "Musiker", "Gründer", "Moderator", "Supporter", "Original"]


# =========================================================
# DATENBANK-MODELLE (V4)
# =========================================================
class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    nickname = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    display_name = db.Column(db.String(100), nullable=False)
    age = db.Column(db.Integer, nullable=False, default=25)
    birthday = db.Column(db.String(40), default="")
    city = db.Column(db.String(100), nullable=False, default="Berlin")
    plz_prefix = db.Column(db.String(5), nullable=False, default="10")
    relationship_status = db.Column(db.String(80), default="Single")
    looking_for = db.Column(db.String(200), default="Community & Austausch")
    interests = db.Column(db.Text, default="Musik, Natur")
    hobbies = db.Column(db.Text, default="")
    bio = db.Column(db.Text, default="Hallo, schön dass du auf meinem Profil bist!")
    my_story = db.Column(db.Text, default="")
    matrix_id = db.Column(db.String(120), default="")
    avatar = db.Column(db.String(255), default="")
    cover = db.Column(db.String(255), default="")
    is_admin = db.Column(db.Boolean, default=False)
    is_moderator = db.Column(db.Boolean, default=False)
    is_verified = db.Column(db.Boolean, default=False)          # Blauer Haken
    status = db.Column(db.String(20), default="active")         # active | inactive | blocked
    profile_badges = db.Column(db.String(200), default="")      # Max 3 Tags (z.B. "VIP,ARTIST,Musiker")
    default_post_visibility = db.Column(db.String(30), default="public")  # public | platform | friends | private
    privacy_profile = db.Column(db.String(30), default="public")
    allow_messages = db.Column(db.String(30), default="everyone")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))


class SuiteAccountLink(db.Model):
    __tablename__ = 'suite_account_links'
    suite_user_id = db.Column(db.Integer, primary_key=True)
    social_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), unique=True, nullable=False)


class SuiteProfileSelection(db.Model):
    __tablename__ = 'suite_profile_selections'
    social_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    music_artist_id = db.Column(db.Integer, nullable=True)
    video_channel_id = db.Column(db.Integer, nullable=True)


class PageMusicLink(db.Model):
    __tablename__ = 'page_music_links'
    social_page_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    music_artist_id = db.Column(db.Integer, nullable=False)


class PageVideoLink(db.Model):
    __tablename__ = "page_video_links"
    social_page_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    video_channel_id = db.Column(db.Integer, nullable=False)


class PageBioPreference(db.Model):
    __tablename__ = 'page_bio_preferences'
    social_page_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    source = db.Column(db.String(12), nullable=False, default='auto')


class PageMusicLabelLink(db.Model):
    __tablename__ = 'page_music_label_links'
    social_page_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    music_label_id = db.Column(db.Integer, nullable=False)


class Album(db.Model):
    __tablename__ = "albums"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    album_type = db.Column(db.String(20), default="image")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))


class MediaItem(db.Model):
    __tablename__ = "media_items"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    album_id = db.Column(db.Integer, db.ForeignKey("albums.id", ondelete="SET NULL"), nullable=True)
    filename = db.Column(db.String(255), nullable=False)
    media_type = db.Column(db.String(20), nullable=False)
    caption = db.Column(db.String(255), default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))


class UserWebsite(db.Model):
    __tablename__ = "user_websites"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    url = db.Column(db.String(500), nullable=False)
    title = db.Column(db.String(255), default="")
    description = db.Column(db.Text, default="")
    image = db.Column(db.String(500), default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))


class Post(db.Model):
    __tablename__ = "posts"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    content = db.Column(db.Text, nullable=False)
    visibility = db.Column(db.String(30), default="public")  # public | platform | friends | private
    media_file = db.Column(db.String(255), default="")
    media_type = db.Column(db.String(20), default="")
    link_url = db.Column(db.String(500), default="")
    link_title = db.Column(db.String(255), default="")
    link_desc = db.Column(db.Text, default="")
    link_image = db.Column(db.String(500), default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    user = db.relationship("User", backref=db.backref("posts", lazy=True, cascade="all, delete-orphan"))


class PostReaction(db.Model):
    __tablename__ = "post_reactions"
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    reaction = db.Column(db.String(15), nullable=False)


class Comment(db.Model):
    __tablename__ = "comments"
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    parent_id = db.Column(db.Integer, db.ForeignKey("comments.id", ondelete="CASCADE"), nullable=True)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    user = db.relationship("User")
    post = db.relationship("Post", backref=db.backref("comments", lazy=True, cascade="all, delete-orphan"))


class PostReport(db.Model):
    __tablename__ = "post_reports"
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(30), default="open")  # open | resolved | dismissed
    mod_reason = db.Column(db.Text, default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    post = db.relationship("Post")
    reporter = db.relationship("User", foreign_keys=[reporter_id])


class Relation(db.Model):
    __tablename__ = "relations"
    id = db.Column(db.Integer, primary_key=True)
    from_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    to_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    rel_type = db.Column(db.String(20), nullable=False)  # friend | follow | subscribe
    status = db.Column(db.String(20), default="accepted")  # pending | accepted


class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    ntype = db.Column(db.String(40), nullable=False)  # friend_request | friend_accept | like | comment | mod_decision
    text = db.Column(db.Text, nullable=False)
    link = db.Column(db.String(300), default="/")
    ref_id = db.Column(db.Integer, nullable=True)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))


class Message(db.Model):
    __tablename__ = "messages"
    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    group_id = db.Column(db.Integer, db.ForeignKey("chat_groups.id", ondelete="CASCADE"), nullable=True)
    content = db.Column(db.Text, default="")
    media_file = db.Column(db.String(255), default="")
    media_type = db.Column(db.String(20), default="")  # image | video | audio
    is_read = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    created_date = db.Column(db.String(20), default=lambda: date.today().isoformat())
    sender = db.relationship("User", foreign_keys=[sender_id])


class ChatGroup(db.Model):
    __tablename__ = "chat_groups"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    creator_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    matrix_room_id = db.Column(db.String(200), default="")
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%d.%m.%Y"))


class ChatGroupMember(db.Model):
    __tablename__ = "chat_group_members"
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("chat_groups.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


class Setting(db.Model):
    __tablename__ = "settings"
    key = db.Column(db.String(100), primary_key=True)
    value = db.Column(db.Text, nullable=False)


# =========================================================
# STANDARD-EINSTELLUNGEN (CMS, SEO, SPENDEN, MATRIX, SSO)
# =========================================================
DEFAULT_SETTINGS = {
    "music_public_url": "https://music.sal-sys.de",
    "video_public_url": "https://videos.sal-sys.de",
    "chat_public_url": os.environ.get("CHAT_PUBLIC_URL", "https://chat.sal-sys.de").strip().rstrip("/") or "https://chat.sal-sys.de",
    "platform_style": "community", 
    "site_title": "SAL Social – Echte Verbindungen & Community",
    "site_logo_text": "💜 SAL Social",
    "site_logo_img": "",
    "site_description": "Die kostenlose Open-Source Community- & Kennenlern-Plattform ohne Swipe-Casino und ohne versteckte Gebühren.",
    "meta_keywords": "Community, Kennenlernen, Dating ohne Swipen, Empathic Community, Open Source, Kostenlos",
    "meta_author": "SAL Unternehmensgruppe",
    "seo_robots": "index, follow",
    "seo_canonical": "",
    "og_title": "SAL Social – Echt. Offen. Miteinander.",
    "og_description": "Lerne Menschen über echte Interessen, Geschichten und den Community-Ticker kennen.",
    "og_image": "",
    "landing_hero_title": "Warum es diese Plattform gibt – Echt statt Oberflächlich.",
    "landing_hero_sub": "Keine Coins, keine Bezahl-Schranken, kein oberflächliches Rechts-Links-Wischen.",
    "landing_story_html": (
        "<p>Auf herkömmlichen Dating-Apps entscheiden Algorithmen und der Geldbeutel darüber, ob man gesehen wird. "
        "Viele ehrliche, tiefgründige oder sensible Menschen gehen in diesem oberflächlichen Swipe-Casino komplett unter.</p>"
        "<p style='margin-top:0.8rem;'>Genau deshalb habe ich diese Plattform ins Leben gerufen: Ein geschützter, komplett "
        "kostenloser Ort, an dem <strong>deine Geschichte, deine Interessen und deine Persönlichkeit</strong> im Mittelpunkt stehen. "
        "Stöbere frei durch Profile, teile Gedanken im Community-Ticker und lerne Menschen auf Augenhöhe kennen.</p>"
    ),
    "footer_html": 'Ein Projekt der <a href="https://s-sal.de" target="_blank"><strong>SAL Unternehmensgruppe</strong></a> • Kostenlos & Open Source',
    "donation_footer_text": "☕ Spendiere mir gerne einen Kaffee (PayPal)",
    "donation_paypal_url": "https://paypal.me/",
    "donation_shop_text": "🛍️ Unterstütze das Projekt über unseren Shop-Spendenlink",
    "donation_shop_url": "https://s-sal.de",
    "impressum_html": "<h3>Angaben gemäß § 5 DDG</h3><p>SAL Unternehmensgruppe<br>Sandro Salvatore<br>Berlin, Deutschland<br>E-Mail: sandro@s-sal.de</p>",
    "contact_recipient": "sandro@s-sal.de",
    "mail_enabled": "1",
    "mail_mode": "local",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_pass": "",
    "smtp_sender": "noreply@s-sal.de",
    "smtp_tls": "1",
    "sso_enabled": "0",
    "sso_button_text": "Mit SAL Login anmelden",
    "sso_auth_url": "https://auth.s-sal.de/application/o/authorize/",
    "sso_token_url": "https://auth.s-sal.de/application/o/token/",
    "sso_userinfo_url": "https://auth.s-sal.de/application/o/userinfo/",
    "sso_client_id": "",
    "sso_client_secret": ""
}


def get_setting(key):
    s = db.session.get(Setting, key)
    return s.value if s else DEFAULT_SETTINGS.get(key, "")


def set_setting(key, val):
    s = db.session.get(Setting, key)
    if s:
        s.value = val
    else:
        db.session.add(Setting(key=key, value=val))


def current_user():
    if "user_id" not in session:
        return None
    u = db.session.get(User, session["user_id"])
    if u and (getattr(u, "status", None) or "active") != "active":
        session.pop("user_id", None)
        return None
    return u


def clean_nickname(raw_nick):
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", (raw_nick or "").lstrip("@"))
    return cleaned or f"user{uuid.uuid4().hex[:6]}"


def suite_profile_choices(user):
    owner_id = user.owner_id if getattr(user, 'is_page', False) and user.owner_id else user.id
    link = SuiteAccountLink.query.filter_by(social_user_id=owner_id).first()
    if not link:
        return [], [], []
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    services = (
        ('SAL Music', 'SAL_MUSIC_API_URL', '/api/agency/v1/social-profile/', 'artists'),
        ('SAL Videos', 'SAL_VIDEO_INTERNAL_URL', '/internal/social-profile/', 'channels'),
    )
    results, errors = [], []
    for label, variable, path, field in services:
        base = os.environ.get(variable, '').strip().rstrip('/')
        if not base or not key:
            results.append([])
            errors.append(f'{label} ist nicht eingerichtet.')
            continue
        try:
            params = {}
            if field == 'channels' and results:
                selection = db.session.get(SuiteProfileSelection, user.id)
                artist = selected_suite_profile(results[0], selection.music_artist_id if selection else None,
                                                auto=not getattr(user, 'is_page', False))
                if artist and artist.get('video_channel_id'):
                    params['linked_channel_id'] = artist['video_channel_id']
            response = requests.get(base + path + str(link.suite_user_id),
                                    headers={'Authorization': 'Bearer ' + key}, params=params, timeout=3)
            response.raise_for_status()
            payload = response.json()
            choices = payload[field]
            if not isinstance(choices, list):
                raise ValueError('Ungültige Plattformdaten')
            results.append(choices)
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('%s-Profil konnte nicht geladen werden: %s', label, exc)
            results.append([])
            errors.append(f'{label} ist derzeit nicht erreichbar.')
    return results[0], results[1], errors


def selected_suite_profile(choices, selected_id, auto=True):
    if selected_id is not None:
        return next((item for item in choices if item['id'] == selected_id), None)
    return choices[0] if auto and len(choices) == 1 else None


def music_artist_catalog():
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        raise ValueError('SAL Music ist nicht eingerichtet.')
    response = requests.get(base + '/api/agency/v1/public-artists',
                            headers={'Authorization': 'Bearer ' + key}, timeout=3)
    response.raise_for_status()
    artists = response.json()
    if not isinstance(artists, list) or any(
        not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] < 1
        or not isinstance(item.get('name'), str) for item in artists
    ):
        raise ValueError('Ungültiger Künstlerkatalog')
    return artists


def is_label_page(page):
    return bool(page.is_page and ('label' in (getattr(page, 'page_category', '') or '').casefold() or 'LABEL' in [b.upper() for b in parse_list(page.profile_badges)]))


def music_label_catalog():
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        raise ValueError('SAL Music ist nicht eingerichtet.')
    response = requests.get(base + '/api/agency/v1/label-directory', headers={'Authorization': 'Bearer ' + key}, timeout=3)
    response.raise_for_status()
    labels = response.json()
    if not isinstance(labels, list) or any(not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] < 1 or not isinstance(item.get('name'), str) for item in labels):
        raise ValueError('Ungültiger Labelkatalog')
    return labels


def music_label_detail(label_id):
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        raise ValueError('SAL Music ist nicht eingerichtet.')
    response = requests.get(base + '/api/agency/v1/public-labels/' + str(label_id),
                            headers={'Authorization': 'Bearer ' + key}, timeout=3)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get('id') != label_id or not isinstance(data.get('artists'), list) or not isinstance(data.get('releases'), list):
        raise ValueError('Ungültige Labeldaten')
    return data


def label_content(label, artist_filter, include_videos=False, own_channel_id=None):
    artists = {a['id']: a for a in label['artists']}
    for t in label['releases']:
        artists.setdefault(t['artist_id'], {'id': t['artist_id'], 'name': t['artist_name']})
    if artist_filter not in artists:
        artist_filter = None
    tracks = {t['id']: {**t, 'cover': bool(t.get('cover_filename'))} for t in label['releases']
              if not artist_filter or t['artist_id'] == artist_filter}
    releases = music_releases({'tracks': list(tracks.values())})
    for release in releases:
        release['artist_name'] = ', '.join(dict.fromkeys(t['artist_name'] for t in release['tracks']))
    videos, errors = {}, []
    if include_videos:
        channels = {}
        for a in artists.values():
            if artist_filter and a['id'] != artist_filter:
                continue
            channel_id = a.get('video_channel_id')
            if channel_id:
                channels.setdefault(channel_id, []).append(a['name'])
        if not artist_filter:
            for channel_id in (own_channel_id, label.get('video_channel_id')):
                if channel_id:
                    channels.setdefault(channel_id, [label['name']])
        for channel_id, names in channels.items():
            try:
                channel = admin_video_profile(channel_id)
                for video in channel['videos']:
                    videos.setdefault(video['id'], {**video, 'artist_name': ', '.join(names)})
            except (requests.RequestException, ValueError, KeyError, TypeError):
                errors.append('SAL Videos: Kanal von ' + ', '.join(names) + ' nicht erreichbar.')
    return sorted(artists.values(), key=lambda a: a['name'].casefold()), artist_filter, releases, sorted(videos.values(), key=lambda v: str(v.get('created_at') or ''), reverse=True), errors


def video_channel_catalog():
    base = os.environ.get('SAL_VIDEO_INTERNAL_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        raise ValueError('SAL Videos ist nicht eingerichtet.')
    response = requests.get(base + '/internal/music/admin/channels',
                            headers={'Authorization': 'Bearer ' + key}, timeout=3)
    response.raise_for_status()
    channels = response.json()['channels']
    if not isinstance(channels, list) or any(
        not isinstance(c, dict) or type(c.get('id')) is not int or c['id'] < 1
        or not isinstance(c.get('name'), str) or not isinstance(c.get('title'), str)
        for c in channels):
        raise ValueError('Ungültiger Kanalkatalog')
    return channels


def admin_video_profile(channel_id):
    base = os.environ.get('SAL_VIDEO_INTERNAL_URL', '').strip().rstrip('/')
    if not base:
        raise ValueError('SAL Videos ist nicht eingerichtet.')
    response = requests.get(base + '/internal/public/channel-summary/' + str(channel_id), timeout=3)
    response.raise_for_status()
    channel = response.json()
    if channel.get('id') != channel_id:
        raise ValueError('Ungültiger Kanal')
    response = requests.get(base + '/internal/public/channel-videos/' + str(channel_id), timeout=3)
    response.raise_for_status()
    return {**channel, 'videos': response.json()}


def admin_page_music_profile(artist_id):
    """Resolve an admin link through public APIs, independently of the page owner."""
    try:
        artist = next((item for item in music_artist_catalog() if item['id'] == artist_id), None)
        if not artist:
            return None, None, ['Das verknüpfte SAL-Music-Profil wurde nicht gefunden.']
        base = os.environ['SAL_MUSIC_API_URL'].strip().rstrip('/')
        key = os.environ['SAL_MUSIC_API_KEY'].strip()
        response = requests.get(base + '/api/agency/v1/public-artists/' + str(artist_id),
                                headers={'Authorization': 'Bearer ' + key}, timeout=3)
        response.raise_for_status()
        detail = response.json()
        if not isinstance(detail, dict) or detail.get('id') != artist_id or not isinstance(detail.get('tracks'), list):
            raise ValueError('Ungültiges Künstlerprofil')
        tracks = []
        for track in detail['tracks']:
            if not isinstance(track, dict) or type(track.get('id')) is not int or not isinstance(track.get('title'), str):
                raise ValueError('Ungültige Veröffentlichung')
            tracks.append({**track, 'cover': bool(track.get('cover_filename'))})
        artist = {**artist, 'tracks': tracks}
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        app.logger.warning('SAL-Music-Seitenverknüpfung konnte nicht geladen werden: %s', exc)
        return None, None, ['SAL Music ist derzeit nicht erreichbar.']

    channel_id = artist.get('video_channel_id')
    if type(channel_id) is not int or channel_id < 1:
        return artist, None, []
    try:
        video_base = os.environ.get('SAL_VIDEO_INTERNAL_URL', '').strip().rstrip('/')
        if not video_base:
            raise ValueError('SAL Videos ist nicht eingerichtet.')
        response = requests.get(video_base + '/internal/public/channel-videos/' + str(channel_id), timeout=3)
        response.raise_for_status()
        videos = response.json()
        if not isinstance(videos, list):
            raise ValueError('Ungültige Kanaldaten')
        return artist, {'id': channel_id, 'title': artist['name'], 'videos': videos}, []
    except (requests.RequestException, ValueError, TypeError) as exc:
        app.logger.warning('SAL-Video-Seitenverknüpfung konnte nicht geladen werden: %s', exc)
        return artist, None, ['SAL Videos ist derzeit nicht erreichbar.']


def bio_missing(page):
    return (page.bio or '').strip() in ('', 'Hallo, schön dass du auf meinem Profil bist!')


def sync_page_bio(page, overwrite=False):
    if not page.is_page or (not overwrite and not bio_missing(page)):
        return False
    pref = db.session.get(PageBioPreference, page.id)
    source = pref.source if pref else 'auto'
    if source not in ('auto', 'music', 'video'):
        return False
    selection = db.session.get(SuiteProfileSelection, page.id)
    music_link = db.session.get(PageMusicLink, page.id)
    video_link = db.session.get(PageVideoLink, page.id)
    artist_id = music_link.music_artist_id if music_link else (selection.music_artist_id if selection else None)
    channel_id = video_link.video_channel_id if video_link else (selection.video_channel_id if selection else None)
    artist = None
    if artist_id:
        try:
            artist = next((a for a in music_artist_catalog() if a['id'] == artist_id), None)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
    if not video_link and music_link:
        channel_id = artist.get('video_channel_id') if artist else None
    elif not channel_id and artist:
        channel_id = artist.get('video_channel_id')
    for origin in (('music', 'video') if source == 'auto' else (source,)):
        try:
            if origin == 'music' and artist:
                base = os.environ.get('SAL_MUSIC_API_URL', '').rstrip('/')
                key = os.environ.get('SAL_MUSIC_API_KEY', '')
                r = requests.get(base + '/api/agency/v1/public-artists/' + str(artist_id), headers={'Authorization': 'Bearer ' + key}, timeout=3, allow_redirects=False)
                field, expected = 'about_text', artist_id
            elif origin == 'video' and type(channel_id) is int:
                base = os.environ.get('SAL_VIDEO_INTERNAL_URL', '').rstrip('/')
                if not base:
                    continue
                r = requests.get(base + '/internal/public/channel-summary/' + str(channel_id), timeout=3, allow_redirects=False)
                field, expected = 'description', channel_id
            else:
                continue
            if r.status_code != 200:
                continue
            data = r.json()
            value = data.get(field) if isinstance(data, dict) and data.get('id') == expected else None
            if isinstance(value, str) and value.strip() and (overwrite or bio_missing(page)):
                page.bio = value.strip()
                return True
        except (requests.RequestException, ValueError, KeyError, TypeError):
            continue
    return False


def sync_page_images(page, fields=('avatar', 'cover'), source='auto', overwrite=False, artist=None, channel=None):
    """Copy only images belonging to the effective linked public profiles."""
    fields = [f for f in fields if overwrite or not getattr(page, f)]
    if not page.is_page or not fields:
        return []
    if artist is None and channel is None:
        artists, channels, _ = suite_profile_choices(page)
        selection = db.session.get(SuiteProfileSelection, page.id)
        artist = selected_suite_profile(artists, selection.music_artist_id if selection else None, auto=False)
        channel = selected_suite_profile(channels, selection.video_channel_id if selection else None, auto=False)
        link = db.session.get(PageMusicLink, page.id)
        if link:
            artist, channel, _ = admin_page_music_profile(link.music_artist_id)
        elif not channel and artist:
            channel = next((c for c in channels if c['id'] == artist.get('video_channel_id')), None)
        video_link = db.session.get(PageVideoLink, page.id)
        if video_link:
            channel = {'id': video_link.video_channel_id}
    candidates = {'music': {}, 'video': {}}
    if artist and source in ('auto', 'music'):
        try:
            detail = next((a for a in music_artist_catalog() if a['id'] == artist['id']), {})
            base = os.environ.get('SAL_MUSIC_API_URL', '').rstrip('/')
            for field, key in [('avatar', 'profile_image_filename'), ('cover', 'banner_image_filename')]:
                name = detail.get(key) or ''
                if base and re.fullmatch(r'[0-9a-f]{32}\.webp', name):
                    candidates['music'][field] = base + '/media/' + name
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
    if channel and source in ('auto', 'video'):
        base = os.environ.get('SAL_VIDEO_INTERNAL_URL', '').rstrip('/')
        if base and type(channel.get('id')) is int:
            try:
                r = requests.get(base + '/internal/public/channel-summary/' + str(channel['id']), timeout=3, allow_redirects=False)
                r.raise_for_status()
                detail = r.json()
                if detail.get('id') == channel['id']:
                    for field, key in [('avatar', 'avatar'), ('cover', 'banner')]:
                        if detail.get(key):
                            candidates['video'][field] = base + '/channels/' + str(channel['id']) + '/' + key
            except (requests.RequestException, ValueError, KeyError, TypeError):
                pass
    changed = []
    for field in fields:
        for origin in (('music', 'video') if source == 'auto' else (source,)):
            url = candidates[origin].get(field)
            if not url:
                continue
            try:
                with requests.get(url, timeout=(3, 5), stream=True, allow_redirects=False) as response:
                    if response.status_code != 200:
                        continue
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > 10 * 1024 * 1024:
                            raise ValueError('Bild zu groß')
                if data[:3] == b'\xff\xd8\xff':
                    ext = 'jpg'
                elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
                    ext = 'webp'
                else:
                    continue
                name = uuid.uuid4().hex + '.' + ext
                with open(os.path.join(UPLOAD_FOLDER, name), 'xb') as f:
                    f.write(data)
                if not overwrite and getattr(page, field):
                    os.unlink(os.path.join(UPLOAD_FOLDER, name))
                    break
                setattr(page, field, name)
                changed.append(field)
                break
            except (requests.RequestException, ValueError, OSError):
                app.logger.warning('Fanpage-Bild konnte nicht synchronisiert werden.')
    return changed


def music_releases(artist):
    releases = {}
    for track in artist['tracks'] if artist else []:
        kind = track.get('release_type') if track.get('release_type') in ('album', 'ep', 'single') else 'single'
        key = ('album', track['album_id']) if track.get('album_id') else ('track', track['id'])
        if key not in releases:
            releases[key] = {'title': track.get('album_title') or track['title'], 'kind': kind,
                             'tracks': [], 'cover_id': None}
        releases[key]['tracks'].append(track)
        if not releases[key]['cover_id'] and track.get('cover'):
            releases[key]['cover_id'] = track['id']
    return sorted(releases.values(), key=lambda release: ({'album': 0, 'ep': 1, 'single': 2}[release['kind']], release['title'].casefold()))


def parse_list(val_str):
    return [i.strip() for i in (val_str or "").split(",") if i.strip()]


def create_notification(user_id, ntype, text_msg, link="/", actor_id=None, ref_id=None):
    if user_id == actor_id and ntype in ("like", "comment"):
        return
    db.session.add(Notification(
        user_id=user_id, actor_id=actor_id, ntype=ntype,
        text=text_msg, link=link, ref_id=ref_id
    ))
    db.session.commit()


def are_friends(u1_id, u2_id):
    if not u1_id or not u2_id:
        return False
    if u1_id == u2_id:
        return True
    return Relation.query.filter(
        (((Relation.from_user_id == u1_id) & (Relation.to_user_id == u2_id)) |
         ((Relation.from_user_id == u2_id) & (Relation.to_user_id == u1_id))) &
        (Relation.rel_type == "friend") &
        (Relation.status == "accepted")
    ).count() > 0


def can_view_post(post, viewer):
    vis = post.visibility or "public"
    if vis == "public":
        return True
    if not viewer:
        return False
    if viewer.id == post.user_id or viewer.is_admin or viewer.is_moderator:
        return True
    if vis == "platform":
        return True
    if vis == "friends":
        return are_friends(post.user_id, viewer.id)
    if vis == "private":
        return viewer.id == post.user_id
    return True


def save_upload(file_obj):
    if not file_obj or not file_obj.filename:
        return "", ""
    ext = file_obj.filename.rsplit(".", 1)[-1].lower() if "." in file_obj.filename else ""
    ctype = (file_obj.content_type or "").lower()
    if "audio" in ctype or file_obj.filename.startswith("voice_"):
        mtype = "audio"
    elif ext in ALLOWED_IMG:
        mtype = "image"
    elif ext in ALLOWED_VID:
        mtype = "video"
    elif ext in ALLOWED_AUD:
        mtype = "audio"
    else:
        return "", ""
    fname = f"{uuid.uuid4().hex[:12]}_{secure_filename(file_obj.filename)}"
    file_obj.save(os.path.join(UPLOAD_FOLDER, fname))
    return fname, mtype


def fetch_url_metadata(url):
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        resp = requests.get(url, timeout=4, headers={"User-Agent": "Mozilla/5.0 (SAL-MetaBot/4.0)"})
        if resp.status_code != 200 or "text/html" not in resp.headers.get("Content-Type", ""):
            return url, url, "", ""
        soup = BeautifulSoup(resp.text, "html.parser")
        og_title = soup.find("meta", property="og:title")
        og_desc = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
        og_img = soup.find("meta", property="og:image")
        title = og_title["content"].strip() if og_title and og_title.get("content") else (soup.title.string.strip() if soup.title and soup.title.string else url)
        desc = og_desc["content"].strip() if og_desc and og_desc.get("content") else ""
        img = og_img["content"].strip() if og_img and og_img.get("content") else ""
        if img and img.startswith("/"):
            img = urljoin(url, img)
        return url, title[:200], desc[:350], img[:500]
    except Exception:
        return url, url, "", ""


def extract_link_preview(text_str):
    plain = BeautifulSoup(text_str or "", "html.parser").get_text(" ")
    match = re.search(r"(https?://[^\s<>\"]+)", plain)
    if not match:
        return "", "", "", ""
    return fetch_url_metadata(match.group(1))



def sal_video_id(content, link_url=""):
    """Find a SAL Videos watch link without trusting arbitrary embed URLs."""
    soup = BeautifulSoup(content or "", "html.parser")
    candidates = [a.get("href", "") for a in soup.find_all("a")]
    candidates.extend(re.findall(r'https?://[^\s<>"\']+', soup.get_text(" ")))
    for candidate in candidates:
        candidate = candidate.rstrip('.,!?;:)]}')
        try:
            parts = urlsplit(candidate)
            if (parts.scheme not in {"http", "https"} or parts.hostname not in {"sal-sys.de", "www.sal-sys.de"}
                    or parts.username or parts.password or parts.port not in (None, 80, 443)):
                continue
            match = re.fullmatch(r"/SALVideos/watch/([a-f0-9]{32})/?", parts.path)
            if match:
                return match.group(1)
        except ValueError:
            continue
    return ""


def send_system_email(subject, body_text, reply_to=""):
    if get_setting("mail_enabled") != "1":
        return False, "Mail-Versand ist deaktiviert."
    recipient = get_setting("contact_recipient") or "sandro@s-sal.de"
    sender = get_setting("smtp_sender") or "noreply@s-sal.de"
    mode = get_setting("mail_mode")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body_text)

    if mode == "smtp" and get_setting("smtp_host"):
        try:
            host = get_setting("smtp_host").strip()
            port = int(get_setting("smtp_port") or 587)
            user = get_setting("smtp_user").strip()
            pw = get_setting("smtp_pass")
            if port == 465:
                server = smtplib.SMTP_SSL(host, port, timeout=15)
            else:
                server = smtplib.SMTP(host, port, timeout=15)
                if get_setting("smtp_tls") == "1":
                    server.starttls()
            if user and pw:
                server.login(user, pw)
            server.send_message(msg)
            server.quit()
            return True, "Nachricht erfolgreich über SMTP gesendet!"
        except Exception as e:
            return False, f"SMTP-Fehler: {e}"

    try:
        proc = subprocess.Popen(["/usr/sbin/sendmail", "-t", "-oi"], stdin=subprocess.PIPE)
        proc.communicate(msg.as_bytes())
        return True, "Nachricht über lokalen Mailer gesendet!"
    except Exception as e:
        return False, f"Mailer-Fehler: {e}"


# =========================================================
# AUTO-MIGRATION FÜR BESTEHENDE DATENBANKEN (V2/V3 -> V4)
# =========================================================
def create_database_tables():
    if db.engine.dialect.name == 'postgresql':
        with db.engine.begin() as connection:
            connection.execute(text('SELECT pg_advisory_xact_lock(738291644)'))
            db.metadata.create_all(bind=connection)
    else:
        db.create_all()


with app.app_context():
    try:
        create_database_tables()
        alter_statements = [
            "ALTER TABLE users ADD COLUMN nickname VARCHAR(80)",
            "ALTER TABLE users ADD COLUMN birthday VARCHAR(40) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN relationship_status VARCHAR(80) DEFAULT 'Single'",
            "ALTER TABLE users ADD COLUMN hobbies TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN my_story TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN is_moderator BOOLEAN DEFAULT FALSE",
            "ALTER TABLE users ADD COLUMN is_verified BOOLEAN DEFAULT FALSE",
            "ALTER TABLE users ADD COLUMN status VARCHAR(20) DEFAULT 'active'",
            "ALTER TABLE users ADD COLUMN profile_badges VARCHAR(200) DEFAULT ''",
            "ALTER TABLE users ADD COLUMN default_post_visibility VARCHAR(30) DEFAULT 'public'",
            "ALTER TABLE users ADD COLUMN privacy_profile VARCHAR(30) DEFAULT 'public'",
            "ALTER TABLE users ADD COLUMN allow_messages VARCHAR(30) DEFAULT 'everyone'",
            "ALTER TABLE posts ADD COLUMN visibility VARCHAR(30) DEFAULT 'public'",
            "ALTER TABLE comments ADD COLUMN parent_id INTEGER",
            "ALTER TABLE messages ADD COLUMN group_id INTEGER",
            "ALTER TABLE messages ADD COLUMN media_file VARCHAR(255) DEFAULT ''",
            "ALTER TABLE messages ADD COLUMN media_type VARCHAR(20) DEFAULT ''",
            "ALTER TABLE messages ALTER COLUMN receiver_id DROP NOT NULL"
        ]
        for stmt in alter_statements:
            try:
                db.session.execute(text(stmt))
                db.session.commit()
            except Exception:
                db.session.rollback()

        for k, v in DEFAULT_SETTINGS.items():
            if not db.session.get(Setting, k):
                db.session.add(Setting(key=k, value=v))
        # Migrate only the original default branding; leave administrator edits intact.
        for key, old in {
            'site_title': 'dating.s-sal.de – Echte Verbindungen & Community',
            'site_logo_text': '💜 dating.s-sal.de',
            'seo_canonical': 'https://dating.s-sal.de',
            'og_title': 'dating.s-sal.de – Echt. Ohne Swipen. 100 % Kostenlos.',
        }.items():
            setting = db.session.get(Setting, key)
            if setting and setting.value == old:
                setting.value = DEFAULT_SETTINGS[key]
        db.session.commit()

        admin_u = User.query.filter_by(username="admin").first()
        if not admin_u:
            init_pw = os.environ.get("ADMIN_INITIAL_PASS", "admin123")
            admin_u = User(
                username="admin", nickname="EmpathicLeon",
                password_hash=generate_password_hash(init_pw),
                display_name="Empathic Leon", age=32, city="Berlin", plz_prefix="13",
                is_admin=True, is_moderator=True, is_verified=True,
                profile_badges="VIP,ARTIST,Musiker"
            )
            db.session.add(admin_u)
            db.session.commit()
        else:
            if not admin_u.nickname:
                admin_u.nickname = "EmpathicLeon"
            admin_u.is_verified = True
            admin_u.is_moderator = True
            if not admin_u.profile_badges:
                admin_u.profile_badges = "VIP,ARTIST,Musiker"
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        print("Migration Info:", e)

    if 'is_read' not in {column['name'] for column in inspect(db.engine).get_columns('messages')}:
        try:
            db.session.execute(text('ALTER TABLE messages ADD COLUMN is_read BOOLEAN NOT NULL DEFAULT FALSE'))
            db.session.commit()
        except Exception:
            db.session.rollback()
            if 'is_read' not in {column['name'] for column in inspect(db.engine).get_columns('messages')}:
                raise


# =========================================================
# HAUPT-LAYOUT (V4) INKL. GLOCKE, USER-DROPDOWN & MULTIMEDIA-CHAT
# =========================================================
BASE_HTML = """
<!DOCTYPE html>
<html lang="de" data-theme="{{ 'dating' if cfg.platform_style == 'dating' else 'community' }}">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <script>
        try {
            const savedTheme = localStorage.getItem('dating-theme');
            if (savedTheme === 'community' || savedTheme === 'dating') document.documentElement.dataset.theme = savedTheme;
        } catch (error) { console.error('Theme konnte nicht geladen werden:', error); }
    </script>
    <title>{{ cfg.site_title }}</title>
    <meta name="description" content="{{ cfg.site_description }}">
    <meta name="keywords" content="{{ cfg.meta_keywords }}">
    <meta name="author" content="{{ cfg.meta_author }}">
    <meta name="robots" content="{{ cfg.seo_robots }}">
    <link rel="manifest" href="/manifest.json">
    <meta name="theme-color" content="#0b1120">
    <meta name="mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
    <link rel="canonical" href="{{ cfg.seo_canonical }}">
    <!-- Social Media / OpenGraph Meta -->
    <meta property="og:title" content="{{ cfg.og_title or cfg.site_title }}">
    <meta property="og:description" content="{{ cfg.og_description or cfg.site_description }}">
    <meta property="og:type" content="website">
    {% if cfg.og_image %}<meta property="og:image" content="{{ cfg.og_image }}">{% endif %}
    <!-- Quill Rich-Text Editor -->
    <link href="https://cdn.quilljs.com/1.3.7/quill.snow.css" rel="stylesheet">
    <script src="https://cdn.quilljs.com/1.3.7/quill.min.js"></script>
    <style>
        :root, :root[data-theme='community'] {
            --bg: #f0f2f5; --bg2: #f1f5f9; --card: #ffffff; --card2: #f8fafc;
            --border: #d7dce3; --text: #1c1e21; --muted: #526170;
            --accent: #c21e70; --accent2: #7040cc;
            --button-start: #a81757; --button-end: #6332ad;
            --header: rgba(255, 255, 255, 0.96); --success: #087c58; --blue: #2563eb;
        }
        :root[data-theme='dating'] {
            --bg: #090d16; --bg2: #101725; --card: #161e2e; --card2: #1e293b;
            --border: #334155; --text: #f8fafc; --muted: #b6c3d2;
            --accent: #fb719a; --accent2: #a78bfa;
            --button-start: #a81757; --button-end: #6332ad;
            --header: rgba(15, 23, 42, 0.96); --success: #10b981; --blue: #3b82f6;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: system-ui, -apple-system, sans-serif; }
        body { background: var(--bg); color: var(--text); line-height: 1.6; display: flex; flex-direction: column; min-height: 100vh; }
        a { color: var(--accent); text-decoration: none; }
        header {
            background: var(--header); border-bottom: 1px solid var(--border);
            padding: 0.75rem 1.5rem; display: flex; justify-content: space-between; align-items: center;
            position: sticky; top: 0; z-index: 80; backdrop-filter: blur(10px); flex-wrap: wrap; gap: 0.6rem;
        }
        .logo { display: flex; align-items: center; gap: 0.5rem; font-size: 1.25rem; font-weight: 800; color: var(--text); }
        .logo span { background: linear-gradient(90deg, var(--accent), var(--accent2)); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
        .nav-links { display: flex; gap: 0.55rem; align-items: center; flex-wrap: wrap; }
        .nav-btn { color: var(--text); font-size: 0.88rem; font-weight: 500; padding: 0.45rem 0.8rem; border-radius: 8px; background: var(--card); border: 1px solid var(--border); cursor: pointer; }
        .nav-btn:hover { border-color: var(--accent); }
        .nav-btn.primary { background: linear-gradient(90deg, var(--button-start), var(--button-end)); border: none; color: white; }

        /* GLOCKE & BENUTZER-MENÜ DROPDOWNS */
        .dropdown-wrap { position: relative; }
        .bell-btn { position: relative; font-size: 1.15rem; padding: 0.35rem 0.65rem; border-radius: 50%; background: var(--card); border: 1px solid var(--border); cursor: pointer; color: var(--text); }
        .bell-badge { position: absolute; top: -4px; right: -4px; background: #ef4444; color: white; font-size: 0.68rem; font-weight: 700; padding: 1px 5px; border-radius: 999px; }
        .user-menu-trigger { display: flex; align-items: center; gap: 0.45rem; cursor: pointer; padding: 0.25rem 0.6rem 0.25rem 0.25rem; border-radius: 999px; background: var(--card); border: 1px solid var(--border); }
        .user-menu-trigger img { width: 34px; height: 34px; border-radius: 50%; object-fit: cover; border: 2px solid var(--accent); }
        .dropdown-panel {
            display: none; position: absolute; right: 0; top: calc(100% + 8px); width: 290px;
            background: var(--card); border: 1px solid var(--border); border-radius: 12px;
            box-shadow: 0 12px 30px rgba(0,0,0,0.6); padding: 0.5rem; z-index: 120;
        }
        .dropdown-panel.open { display: block; }
        #userDropdown { width: min(440px, calc(100vw - 24px)); max-height: calc(100vh - 80px); overflow-y: auto; }
        details.dropdown-wrap[open] > .dropdown-panel { display: block; }
        details.dropdown-wrap > summary { list-style: none; }
        details.dropdown-wrap > summary::-webkit-details-marker { display: none; }
        .dropdown-panel a, .dropdown-item {
            display: flex; align-items: center; gap: 0.6rem; padding: 0.55rem 0.75rem;
            color: var(--text); border-radius: 8px; font-size: 0.9rem;
        }
        .dropdown-panel a:hover { background: rgba(255,255,255,0.06); }

        /* VERIFIZIERUNGS-HAKEN & BANNER-BADGES */
        .verified-check {
            display: inline-flex; align-items: center; justify-content: center;
            width: 18px; height: 18px; border-radius: 50%; background: var(--blue);
            color: white; font-size: 0.7rem; font-weight: 900; margin-left: 4px; vertical-align: middle;
        }
        .cover-wrap { position: relative; width: 100%; height: 250px; background: linear-gradient(135deg, #ec4899, #8b5cf6, #1e293b); }
        .cover-banner { width: 100%; height: 250px; object-fit: cover; display: block; }
        .banner-badges { position: absolute; bottom: 12px; right: 16px; display: flex; gap: 0.5rem; flex-wrap: wrap; }
        .role-tag {
            padding: 0.3rem 0.85rem; border-radius: 999px; font-size: 0.78rem; font-weight: 800;
            letter-spacing: 0.5px; text-transform: uppercase; color: white;
            background: rgba(15, 23, 42, 0.78); border: 1px solid var(--accent);
            backdrop-filter: blur(6px); box-shadow: 0 4px 12px rgba(0,0,0,0.4);
        }
        .role-tag.VIP { background: linear-gradient(90deg, #f59e0b, #d97706); border-color: #fde68a; }
        .role-tag.ARTIST, .role-tag.Musiker { background: linear-gradient(90deg, #ec4899, #8b5cf6); border-color: #f9a8d4; }

        .container { max-width: 1120px; width: 100%; margin: 1.5rem auto; padding: 0 1rem; flex: 1; }
        .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 1.25rem; margin-bottom: 1.25rem; }
        .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 1.2rem; }
        .flash { background: #3b0764; color: white; border-left: 4px solid var(--accent); padding: 0.8rem 1rem; border-radius: 8px; margin-bottom: 1.2rem; }
        input, select, textarea { background: var(--bg); border: 1px solid var(--border); color: var(--text); padding: 0.6rem 0.85rem; border-radius: 8px; width: 100%; }
        button, .btn { background: linear-gradient(90deg, var(--button-start), var(--button-end)); color: white; border: none; padding: 0.55rem 1rem; border-radius: 8px; font-weight: 600; cursor: pointer; display: inline-block; font-size: 0.88rem; }
        .btn-secondary { background: var(--border); color: var(--text); }
        .btn-danger { background: #dc2626; color: white; }
        .btn-sm { padding: 0.3rem 0.65rem; font-size: 0.78rem; border-radius: 6px; }
        .badge-row { display: flex; gap: 0.4rem; flex-wrap: wrap; margin: 0.5rem 0; }
        .badge { font-size: 0.75rem; padding: 0.2rem 0.6rem; border-radius: 999px; background: var(--bg); border: 1px solid var(--border); color: var(--muted); }
        .badge.match { background: rgba(16, 185, 129, 0.15); border-color: var(--success); color: var(--success); font-weight: 600; }
        .avatar-sm { width: 44px; height: 44px; border-radius: 50%; object-fit: cover; border: 2px solid var(--accent); background: var(--bg); flex-shrink: 0; }
        .avatar-lg { width: 125px; height: 125px; border-radius: 50%; object-fit: cover; border: 4px solid var(--card); background: var(--bg); margin-top: -65px; position: relative; z-index: 5; }

        /* SEITENLEISTEN-LAYOUT FÜR ADMIN & EINSTELLUNGEN */
        .split-layout { display: grid; grid-template-columns: 250px 1fr; gap: 1.5rem; align-items: start; }
        @media (max-width: 820px) { .split-layout { grid-template-columns: 1fr; } }
        .side-nav { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 0.6rem; position: sticky; top: 80px; }
        .side-nav a { display: block; padding: 0.65rem 0.9rem; border-radius: 8px; color: var(--muted); font-weight: 600; font-size: 0.9rem; margin-bottom: 0.2rem; }
        .side-nav a.active, .side-nav a:hover { background: linear-gradient(90deg, rgba(236,72,153,0.2), rgba(139,92,246,0.2)); color: var(--text); }

        .profile-tabs { display: flex; gap: 0.3rem; flex-wrap: wrap; border-top: 1px solid var(--border); margin-top: 1rem; padding-top: 0.75rem; }
        .profile-tabs a { padding: 0.5rem 0.95rem; border-radius: 8px; color: var(--muted); font-weight: 600; font-size: 0.88rem; }
        .profile-tabs a.active { background: rgba(236,72,153,0.18); color: var(--text); border-bottom: 3px solid var(--accent); }

        .link-preview { display: flex; gap: 1rem; background: var(--bg); border: 1px solid var(--border); border-radius: 10px; padding: 0.8rem; margin-top: 0.75rem; align-items: center; }
        .link-preview img { width: 100px; height: 75px; object-fit: cover; border-radius: 6px; flex-shrink: 0; }
        .gallery-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 0.85rem; margin-top: 0.85rem; }
        .gallery-grid img, .gallery-grid video { width: 100%; height: 165px; object-fit: cover; border-radius: 8px; border: 1px solid var(--border); }
        .form-group { margin-bottom: 0.9rem; }
        .form-group label { display: block; margin-bottom: 0.3rem; font-size: 0.85rem; color: var(--muted); }

        /* QUILL DARK MODE ANPASSUNG */
        .ql-toolbar.ql-snow { background: var(--bg); border-color: var(--border) !important; border-radius: 8px 8px 0 0; }
        .ql-container.ql-snow { background: var(--bg); border-color: var(--border) !important; border-radius: 0 0 8px 8px; color: var(--text); min-height: 110px; font-size: 0.95rem; }
        .ql-snow .ql-stroke { stroke: var(--text); }
        .ql-snow .ql-fill { fill: var(--text); }
        .ql-snow .ql-picker { color: var(--text); }

        /* EMOJI PICKER POPUP */
        .emoji-bar { display: flex; gap: 0.35rem; flex-wrap: wrap; padding: 0.4rem; background: var(--bg); border: 1px solid var(--border); border-radius: 8px; margin-top: 0.4rem; }
        .emoji-btn { cursor: pointer; font-size: 1.15rem; padding: 2px 5px; border-radius: 4px; background: transparent; border: none; }
        .emoji-btn:hover { background: var(--card); }

        /* CHAT DOCK UNTEN RECHTS (INKL. GRUPPEN, BILDER, SPRACHNACHRICHTEN) */
        .chat-sidebar-dock { position: fixed; bottom: 0; right: 18px; display: flex; gap: 12px; align-items: flex-end; z-index: 95; }
        .chat-contacts-panel { width: 270px; background: var(--card); border: 1px solid var(--border); border-bottom: none; border-radius: 12px 12px 0 0; overflow: hidden; box-shadow: 0 -4px 20px rgba(0,0,0,0.5); }
        .chat-header-bar { background: linear-gradient(90deg, var(--button-start), var(--button-end)); color: white; padding: 0.6rem 0.9rem; font-weight: 700; font-size: 0.88rem; cursor: pointer; display: flex; justify-content: space-between; align-items: center; }
        .chat-contacts-list { max-height: 320px; overflow-y: auto; display: none; padding: 0.4rem; }
        .chat-contacts-list.open { display: block; }
        .chat-contact-item { display: flex; align-items: center; gap: 0.6rem; padding: 0.45rem 0.6rem; border-radius: 8px; cursor: pointer; color: var(--text); font-size: 0.86rem; }
        .chat-contact-item:hover { background: var(--bg); }
        .chat-popup-box { width: 340px; background: var(--card); border: 1px solid var(--border); border-bottom: none; border-radius: 12px 12px 0 0; display: none; flex-direction: column; box-shadow: 0 -4px 24px rgba(0,0,0,0.6); }
        .chat-popup-box.active { display: flex; }
        .chat-popup-messages { height: 270px; overflow-y: auto; padding: 0.75rem; background: var(--bg); font-size: 0.84rem; }
        .chat-msg-row { display: flex; gap: 0.5rem; margin-bottom: 0.6rem; align-items: flex-end; }
        .chat-msg-row.mine { flex-direction: row-reverse; }
        .chat-msg-avatar { width: 28px; height: 28px; border-radius: 50%; object-fit: cover; flex-shrink: 0; }
        .chat-bubble { padding: 0.45rem 0.7rem; border-radius: 10px; max-width: 78%; background: var(--card); border: 1px solid var(--border); }
        .chat-msg-row.mine .chat-bubble { background: var(--button-end); color: white; border: none; }

        footer { background: var(--card); border-top: 1px solid var(--border); padding: 1.4rem; text-align: center; font-size: 0.9rem; color: var(--muted); margin-top: 3rem; }
        footer .footer-links { margin-top: 0.6rem; display: flex; justify-content: center; gap: 1.2rem; flex-wrap: wrap; align-items: center; }
        .coffee-btn { background: linear-gradient(90deg, #f59e0b, #ea580c); color: white !important; padding: 0.35rem 0.85rem; border-radius: 999px; font-weight: 700; font-size: 0.82rem; }

        @media (max-width: 680px) {
            header { padding: 0.6rem 0.8rem; }
            .nav-links { width: 100%; justify-content: space-between; overflow-x: auto; padding-bottom: 4px; }
            .chat-sidebar-dock { right: 0; left: 0; width: 100%; flex-direction: column; align-items: stretch; }
            .chat-contacts-panel { width: 100%; border-radius: 12px 12px 0 0; }
            .chat-popup-box.active { position: fixed; inset: 0; width: 100%; height: 100vh; z-index: 200; border-radius: 0; }
            .chat-popup-messages { flex: 1; height: auto; }
        }

        /* NATIVE ANDROID APP FEEL AUF DEM HANDY */
        .mobile-bottom-nav {
            display: none; position: fixed; bottom: 0; left: 0; right: 0; height: 62px;
            background: var(--header); border-top: 1px solid var(--border);
            z-index: 150; justify-content: space-around; align-items: center;
            backdrop-filter: blur(12px); padding-bottom: env(safe-area-inset-bottom);
        }
        .mobile-bottom-nav a {
            display: flex; flex-direction: column; align-items: center; color: var(--muted);
            font-size: 0.68rem; font-weight: 600; gap: 2px; text-decoration: none;
        }
        .mobile-bottom-nav a span.ico { font-size: 1.25rem; }
        .mobile-bottom-nav a.active { color: var(--accent); }
        @media (max-width: 768px) {
            body { padding-bottom: 70px; }
            header .nav-links .nav-btn { display: none; }
            .mobile-bottom-nav { display: flex; }
            .chat-contacts-panel { display: none; }
            .chat-popup-box.active { position: fixed; inset: 0; bottom: 62px; width: 100%; height: calc(100vh - 62px); z-index: 200; border-radius: 0; }
            .chat-popup-messages { flex: 1; height: auto; }
        }
    
        .card { box-shadow: 0 2px 8px rgba(0,0,0,0.08); }
        .dropdown-panel a:hover { background: var(--bg); }
        .theme-picker { padding: 0.55rem 0.75rem; }
        .theme-picker label { display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 0.3rem; }
        .document-dialog { width: min(720px, 94vw); max-height: 85vh; margin: auto; padding: 1.25rem; background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 14px; }
        .document-dialog::backdrop { background: rgba(0,0,0,0.65); }
        .document-dialog header { position: static; padding: 0 0 0.8rem; background: transparent; }
        .document-dialog pre { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.65; margin-top: 1rem; }
        .document-dialog pre, .document-dialog pre * { font-family: inherit; }
    </style>
</head>
<body>
<header>
    <a href="{{ url_for('landing') }}" class="logo">
        {% if cfg.site_logo_img %}<img src="/static/uploads/{{ cfg.site_logo_img }}" style="height:32px; border-radius:6px;">{% endif %}
        <span>{{ cfg.site_logo_text }}</span>
    </a>

    <nav class="nav-links">
        <a href="{{ url_for('landing') }}" class="nav-btn">🏠 Startseite</a>
        <a href="{{ url_for('discover') }}" class="nav-btn">👥 Menschen finden</a>
        <a href="{{ url_for('feed') }}" class="nav-btn">🌍 Ticker</a>
        <a href="{{ url_for('live_studio') }}" class="nav-btn">🔴 Live & Studio</a>
        <a href="{{ url_for('forum_index') }}" class="nav-btn">🏛️ Forum</a>
        <a href="{{ url_for('groups_list') }}" class="nav-btn">👥 Gruppen</a>
        <a href="{{ url_for('manage_pages') }}" class="nav-btn">🚩 Seiten</a>
        
        {% if user %}<a href="{{ cfg.chat_public_url }}/" class="nav-btn" onclick="if(window.openSalChatWith){event.preventDefault();window.openSalChatWith(null);}">💬 Chat</a>{% endif %}

        {% if user %}
            <!-- BENACHRICHTIGUNGS-GLOCKE -->
            <!-- BRIEFUMSCHLAG DROPDOWN V6 -->
            <div class="dropdown-wrap" style="position:relative; display:inline-block;">
                <button type="button" class="bell-btn" onclick="toggleV6Mail(event)" title="Nachrichten" style="position:relative;">
                    ✉️
                    <span class="bell-badge" id="v6-top-mail-badge" {% if not v6_unread_messages %}hidden{% endif %}>{{ v6_unread_messages }}</span>
                </button>
                <div id="v6MailDropdown" class="dropdown-panel" style="display:none; position:absolute; right:0; top:calc(100% + 8px); width:330px; max-width:90vw; max-height:420px; overflow-y:auto; border-radius:14px; z-index:9999; padding:0;">
                    <div style="padding:0.85rem 1rem; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; font-weight:700;">
                        <span>✉️ Letzte Nachrichten</span>
                        <a href="{{ url_for('inbox') }}" style="font-size:0.78rem; color:var(--accent); text-decoration:none;">Alle ansehen →</a>
                    </div>
                    <div id="v6MailError" role="status" hidden style="padding:0.6rem 1rem; color:#fca5a5; font-size:0.8rem;">Nachrichten konnten nicht aktualisiert werden.</div>
                    <div id="v6MailList">
                        {% for m in v6_recent_messages %}
                        <a href="{{ url_for('inbox') }}" data-sender-id="{{ m.sender_id }}" data-sender-name="{{ m.sender_name }}" onclick="openMailChat(event, this)" style="display:flex; gap:10px; align-items:center; padding:0.75rem 1rem; border-bottom:1px solid var(--border); text-decoration:none; color:var(--text); background:{{ 'rgba(236,72,153,0.12)' if m.unread else 'transparent' }};">
                            {% if m.sender_avatar %}
                                <img src="{{ m.sender_avatar }}" style="width:36px; height:36px; border-radius:50%; object-fit:cover; flex-shrink:0;">
                            {% else %}
                                <div style="width:36px; height:36px; border-radius:50%; background:linear-gradient(135deg,#ec4899,#8b5cf6); color:#fff; display:flex; align-items:center; justify-content:center; font-weight:700; flex-shrink:0;">{{ m.sender_name[:1] }}</div>
                            {% endif %}
                            <div style="flex:1; min-width:0;">
                                <div style="font-weight:600; font-size:0.85rem; color:var(--text);">{{ m.sender_name }}{% if m.unread %} · {{ m.unread }} neu{% endif %}</div>
                                <div style="font-size:0.8rem; color:var(--muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">{{ m.content }}</div>
                                <div style="font-size:0.68rem; color:var(--muted);">{{ m.created_at }}</div>
                            </div>
                        </a>
                        {% else %}
                        <div style="padding:1.5rem; text-align:center; color:var(--muted); font-size:0.85rem;">Noch keine Nachrichten</div>
                        {% endfor %}
                    </div>
                </div>
            </div>

            <div class="dropdown-wrap">
                <button type="button" class="bell-btn" onclick="toggleDropdown('bellDropdown')">
                    🔔
                    {% if unread_notifications|length > 0 %}
                        <span class="bell-badge">{{ unread_notifications|length }}</span>
                    {% endif %}
                </button>
                <div id="bellDropdown" class="dropdown-panel" style="width:340px;">
                    <div style="display:flex; justify-content:space-between; align-items:center; padding:0.4rem 0.6rem; border-bottom:1px solid var(--border);">
                        <strong>🔔 Benachrichtigungen</strong>
                        <a href="{{ url_for('mark_notifications_read') }}" style="font-size:0.75rem; padding:0;">Alle gelesen</a>
                    </div>
                    <div style="max-height:320px; overflow-y:auto;">
                        {% for n in recent_notifications %}
                            <div style="padding:0.55rem; border-bottom:1px solid var(--border); font-size:0.82rem; background:{{ 'rgba(236,72,153,0.1)' if not n.is_read else 'transparent' }};">
                                <div>{{ n.text }}</div>
                                <div style="font-size:0.7rem; color:var(--muted); margin-top:2px;">{{ n.created_at }}</div>
                                {% if n.ntype == 'friend_request' and n.ref_id %}
                                    <div style="display:flex; gap:0.4rem; margin-top:0.4rem;">
                                        <form method="post" action="{{ url_for('respond_friend_request', rel_id=n.ref_id, decision='accept') }}">
                                            <button type="submit" class="btn-sm">✓ Bestätigen</button>
                                        </form>
                                        <form method="post" action="{{ url_for('respond_friend_request', rel_id=n.ref_id, decision='decline') }}">
                                            <button type="submit" class="btn-secondary btn-sm">✖ Ablehnen</button>
                                        </form>
                                    </div>
                                {% else %}
                                    <a href="{{ n.link }}" style="font-size:0.75rem; color:var(--accent); padding:0;">Ansehen →</a>
                                {% endif %}
                            </div>
                        {% else %}
                            <div style="padding:1rem; color:var(--muted); text-align:center; font-size:0.85rem;">Keine neuen Meldungen.</div>
                        {% endfor %}
                    </div>
                </div>
            </div>

            <!-- FACEBOOK-STYLE PROFILBILD MENÜ OBEN RECHTS -->
            <details class="dropdown-wrap">
                <summary class="user-menu-trigger" aria-label="Profilmenü öffnen">
                    <img src="{{ '/static/uploads/' + user.avatar if user.avatar else 'https://ui-avatars.com/api/?background=ec4899&color=fff&name=' + user.display_name }}">
                    <span style="font-size:0.88rem; font-weight:600;">{{ user.display_name }}</span>
                    <span style="font-size:0.7rem; color:var(--muted);">▼</span>
                </summary>
                <div id="userDropdown" class="dropdown-panel">
                    <div style="padding:0.6rem 0.75rem; border-bottom:1px solid var(--border);">
                        <div style="font-weight:700;">{{ user.display_name }} {% if user.is_verified %}<span class="verified-check">✓</span>{% endif %}</div>
                        <div style="font-size:0.78rem; color:var(--muted);">@{{ user.nickname }}</div>
                    </div>
                    <a href="{{ url_for('profile_by_nick', nickname=user.nickname) }}">👤 Mein Profil / Aktive Ansicht</a>
                    <a href="{{ url_for('live_studio') }}">🔴 Live & Studio</a>
                    <a href="{{ url_for('manage_pages') }}">🚩 Meine Seiten erstellen & verwalten</a>
                    <a href="{{ url_for('edit_profile', section='general') }}">⚙️ Meine Einstellungen</a>
                    <a href="{{ url_for('edit_profile', section='privacy') }}">🛡️ Privatsphäre-Einstellungen</a>
                    <hr style="border-color:var(--border); margin:0.3rem 0;">
                    <details data-profile-switch style="padding:0.5rem 0.75rem;">
                        <summary style="cursor:pointer;">Profil wechseln</summary>
                        <div data-profile-switch-choices>Auswahl öffnen …</div>
                        <p data-profile-switch-status role="status"></p>
                    </details>
                    {% if master_user and user.id != master_user.id %}
                        <a href="{{ url_for('switch_account', target_id=master_user.id) }}">👤 Hauptprofil ({{ master_user.display_name }})</a>
                    {% endif %}
                    <div class="theme-picker">
                        <label for="themeChoice">Darstellung (auf diesem Gerät)</label>
                        <select id="themeChoice" onchange="setTheme(this.value)">
                            <option value="community">Community – hell</option>
                            <option value="dating">Dating – dunkel</option>
                        </select>
                    </div>
                    {% if user.is_moderator or user.is_admin %}
                        <a href="{{ url_for('moderation_panel') }}">⚖️ Moderation ({{ open_reports_count }})</a>
                    {% endif %}
                    {% if user.is_admin %}
                        <a href="{{ url_for('admin_panel', cat='general') }}" style="color:#f472b6; font-weight:700;">🛠️ Admin-Verwaltung</a>
                    {% endif %}
                    <hr style="border-color:var(--border); margin:0.3rem 0;">
                    <a href="{{ cfg.music_public_url }}/">SAL Music</a><a href="{{ cfg.video_public_url }}/">SAL Videos</a><a href="{{ url_for('logout') }}" style="color:#f87171;">🚪 Logout</a>
                </div>
            </details>
        {% else %}
            <a href="{{ url_for('login') }}" class="nav-btn">Login</a>
            <a href="{{ url_for('register') }}" class="nav-btn primary">Registrieren</a>
        {% endif %}
    </nav>
</header>

<div class="container" id="sal-social-main">
    {% with messages = get_flashed_messages() %}
        {% if messages %}
            {% for m in messages %}<div class="flash">{{ m }}</div>{% endfor %}
        {% endif %}
    {% endwith %}
    {{ body|safe }}
</div>

{% if user %}
<!-- Alter lokaler Chat wurde durch das zentrale SAL-Chat-Dock ersetzt -->
{% endif %}

<footer>
    <div>{{ cfg.footer_html|safe }}</div>
    <div class="footer-links">
        <a href="{{ url_for('impressum') }}">Impressum</a>
        <a href="{{ url_for('contact') }}">Kontakt</a>
        <a href="{{ url_for('project_document', name='roadmap') }}" data-document-title="Roadmap" onclick="openDocument(event, this)">Roadmap</a>
        <a href="{{ url_for('project_document', name='changelog') }}" data-document-title="Changelog" onclick="openDocument(event, this)">Changelog</a>
        {% if cfg.donation_paypal_url %}
            <a href="{{ cfg.donation_paypal_url }}" target="_blank" class="coffee-btn">{{ cfg.donation_footer_text }}</a>
        {% endif %}
    </div>
</footer>

<dialog id="documentDialog" class="document-dialog" aria-labelledby="documentTitle">
    <header><h2 id="documentTitle"></h2><button type="button" onclick="document.getElementById('documentDialog').close()" aria-label="Schließen">✕</button></header>
    <pre id="documentContent" role="status"></pre>
</dialog>

<script>
const themeChoice = document.getElementById('themeChoice');
if (themeChoice) themeChoice.value = document.documentElement.dataset.theme;
function setTheme(theme) {
    if (theme !== 'community' && theme !== 'dating') return;
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('dating-theme', theme); }
    catch (error) { console.error('Theme konnte nicht gespeichert werden:', error); alert('Die Darstellung konnte nicht dauerhaft gespeichert werden.'); }
}
let documentRequest = 0;
async function openDocument(event, link) {
    const dialog = document.getElementById('documentDialog');
    if (!dialog || typeof dialog.showModal !== 'function') return;
    event.preventDefault();
    const requestId = ++documentRequest;
    document.getElementById('documentTitle').textContent = link.dataset.documentTitle;
    const content = document.getElementById('documentContent');
    content.textContent = 'Wird geladen …';
    if (!dialog.open) dialog.showModal();
    try {
        const response = await fetch(link.href);
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const text = await response.text();
        if (requestId === documentRequest) content.textContent = text;
    } catch (error) {
        console.error('Dokument konnte nicht geladen werden:', error);
        if (requestId === documentRequest) content.textContent = 'Das Dokument konnte nicht geladen werden. Bitte versuche es später erneut.';
    }
}
function toggleDropdown(id) {
    document.querySelectorAll('.dropdown-panel').forEach(el => {
        if (el.id !== id) el.classList.remove('open');
    });
    const panel = document.getElementById(id);
    if (panel) panel.classList.toggle('open');
}
document.addEventListener('click', (e) => {
    if (!e.target.closest('.dropdown-wrap')) {
        document.querySelectorAll('.dropdown-panel').forEach(el => el.classList.remove('open'));
    }
});

function insertText(inputId, text) {
    const el = document.getElementById(inputId);
    if (!el) return;
    el.value += text;
    el.focus();
}

// AJAX LIKE & DISLIKE OHNE SEITEN-RELOAD
async function reactPostAjax(postId, rtype) {
    const res = await fetch(`/api/post/${postId}/react/${rtype}`, {method: 'POST'});
    if (!res.ok) return;
    const data = await res.json();
    document.getElementById(`like-count-${postId}`).innerText = data.likes;
    document.getElementById(`dislike-count-${postId}`).innerText = data.dislikes;
}

// AJAX KOMMENTAR & ANTWORT OHNE SEITEN-RELOAD
async function submitCommentAjax(e, postId, parentId = null) {
    e.preventDefault();
    const inputId = parentId ? `reply-input-${parentId}` : `comment-input-${postId}`;
    const input = document.getElementById(inputId);
    const content = input.value.trim();
    if (!content) return;
    const res = await fetch(`/api/post/${postId}/comment`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({content: content, parent_id: parentId})
    });
    if (!res.ok) return;
    const data = await res.json();
    input.value = '';
    const list = parentId ? document.getElementById(`reply-form-${parentId}`).parentElement : document.getElementById(`comments-list-${postId}`);
    const div = document.createElement('div');
    div.style.marginTop = '0.45rem';
    div.style.marginLeft = parentId ? '1.5rem' : '0';
    const link = document.createElement('a');
    link.href = {{ url_for('index')|tojson }} + '@' + encodeURIComponent(data.nickname);
    const author = document.createElement('strong');
    author.textContent = data.display_name;
    link.appendChild(author);
    div.append(link, document.createTextNode(': ' + data.content + ' (' + data.created_at + ')'));
    list.appendChild(div);
}

// LIVE CHAT & SPRACHNACHRICHTEN (MEDIARECORDER)
let activeChatId = null;
let activeChatIsGroup = false;
let mediaRecorder = null;
let audioChunks = [];

function escapeChatHtml(value) {
    const element = document.createElement('span');
    element.textContent = value || '';
    return element.innerHTML.split(String.fromCharCode(34)).join('&quot;').split(String.fromCharCode(39)).join('&#39;');
}

function openMiniChat(id, title, isGroup, handle) {
    if (typeof window.openSalChatWith === 'function') {
        window.openSalChatWith({ externalId: Number(id || 0), name: String(title || ''), handle: String(handle || ''), isGroup: !!isGroup });
    }
}
function closeMiniChat() {
    if (typeof window.closeSalChatDock === 'function') window.closeSalChatDock();
}
function openSalChatFromBtn(btn) {
    if (!btn || typeof window.openSalChatWith !== 'function') return;
    window.openSalChatWith({
        externalId: Number(btn.dataset.chatId || 0),
        name: btn.dataset.chatName || '',
        handle: btn.dataset.chatHandle || '',
        isPage: btn.dataset.chatPage === '1'
    });
}
async function loadMiniChatMessages() {
    if (!activeChatId) return;
    const chatId = activeChatId;
    const isGroup = activeChatIsGroup;
    const url = isGroup ? `/api/group-chat/${chatId}` : `/api/chat/${chatId}`;
    const res = await fetch(url);
    if (!res.ok) { console.error('Chat konnte nicht geladen werden:', res.status); return; }
    const data = await res.json();
    if (activeChatId !== chatId || activeChatIsGroup !== isGroup) return;
    const box = document.getElementById('chatPopupMessages');
    box.innerHTML = data.messages.map(m => {
        let mediaHtml = '';
        if (m.media_file) {
            const file = encodeURIComponent(m.media_file);
            if (m.media_type === 'image') mediaHtml = `<img src="/static/uploads/${file}" style="max-width:100%; border-radius:8px; margin-top:4px;">`;
            else if (m.media_type === 'video') mediaHtml = `<video src="/static/uploads/${file}" controls style="max-width:100%; border-radius:8px; margin-top:4px;"></video>`;
            else if (m.media_type === 'audio') mediaHtml = `<audio src="/static/uploads/${file}" controls style="max-width:210px; height:34px; margin-top:4px;"></audio>`;
        }
        let statusHtml = m.mine ? `<span style="font-size:0.65rem; margin-left:4px; opacity:0.8;">${m.status}</span>` : '';
        return `<div class="chat-msg-row ${m.mine ? 'mine' : ''}">
            <img src="${escapeChatHtml(m.avatar)}" class="chat-msg-avatar" title="${escapeChatHtml(m.sender_name)}">
            <div class="chat-bubble">
                ${m.content ? `<div>${escapeChatHtml(m.content)}</div>` : ''}
                ${mediaHtml}
                <div style="display:flex; justify-content:flex-end; align-items:center; font-size:0.64rem; opacity:0.70; margin-top:2px; gap:2px;">
                    <span>${escapeChatHtml(m.time)}</span>${statusHtml}
                </div>
            </div>
        </div>`;
    }).join('') || '<div style="color:var(--muted); text-align:center; margin-top:2rem;">Schreib die erste Nachricht!</div>';
    box.scrollTop = box.scrollHeight;
    if (!isGroup && data.messages.length) {
        const lastId = data.messages[data.messages.length - 1].id;
        const read = await fetch(`/api/chat/${chatId}/read`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({last_id: lastId})
        });
        if (!read.ok) console.error('Lesestatus konnte nicht gespeichert werden:', read.status);
        else refreshMail();
    }
}
async function sendMiniChat(e) {
    e.preventDefault();
    const input = document.getElementById('chatInputText');
    const text = input.value.trim();
    if (!text || !activeChatId) return;
    input.value = '';
    const fd = new FormData();
    fd.append('content', text);
    const url = activeChatIsGroup ? `/api/group-chat/${activeChatId}` : `/api/chat/${activeChatId}`;
    await fetch(url, {method: 'POST', body: fd});
    loadMiniChatMessages();
}
async function sendChatMediaFile() {
    const fileInput = document.getElementById('chatMediaFile');
    if (!fileInput.files.length || !activeChatId) return;
    const fd = new FormData();
    fd.append('media', fileInput.files[0]);
    const url = activeChatIsGroup ? `/api/group-chat/${activeChatId}` : `/api/chat/${activeChatId}`;
    await fetch(url, {method: 'POST', body: fd});
    fileInput.value = '';
    loadMiniChatMessages();
}
async function toggleVoiceRecording() {
    const btn = document.getElementById('voiceRecBtn');
    if (!mediaRecorder || mediaRecorder.state === 'inactive') {
        try {
            const stream = await navigator.mediaDevices.getUserMedia({audio: true});
            mediaRecorder = new MediaRecorder(stream);
            audioChunks = [];
            mediaRecorder.ondataavailable = e => audioChunks.push(e.data);
            mediaRecorder.onstop = async () => {
                const blob = new Blob(audioChunks, {type: 'audio/webm'});
                const fd = new FormData();
                fd.append('media', blob, 'voice_message.webm');
                const url = activeChatIsGroup ? `/api/group-chat/${activeChatId}` : `/api/chat/${activeChatId}`;
                await fetch(url, {method: 'POST', body: fd});
                stream.getTracks().forEach(t => t.stop());
                loadMiniChatMessages();
            };
            mediaRecorder.start();
            btn.style.background = '#dc2626';
            btn.innerText = '⏹️';
        } catch (err) {
            alert('Mikrofon-Zugriff nicht möglich (HTTPS erforderlich).');
        }
    } else {
        mediaRecorder.stop();
        btn.style.background = '';
        btn.innerText = '🎤';
    }
}
setInterval(() => { if (activeChatId) loadMiniChatMessages(); }, 4000);
</script>

<nav class="mobile-bottom-nav">
    <a href="{{ url_for('discover') }}"><span class="ico">👥</span><span>Entdecken</span></a>
    <a href="{{ url_for('feed') }}"><span class="ico">🌍</span><span>Ticker</span></a>
    <a href="{{ url_for('live_studio') }}"><span class="ico">🔴</span><span>Live</span></a>
    <a href="{{ url_for('mobile_chat_view') }}"><span class="ico">💬</span><span>Chats</span></a>
    {% if user %}
        <a href="{{ url_for('profile_by_nick', nickname=user.nickname) }}"><span class="ico">👤</span><span>Profil</span></a>
    {% else %}
        <a href="{{ url_for('login') }}"><span class="ico">🔑</span><span>Login</span></a>
    {% endif %}
</nav>

<script>
// ANDROID PWA SERVICE WORKER & ECHTZEIT-PUSH-BENACHRICHTIGUNGEN
if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js');
}

function enableAppNotifications() {
    if (!('Notification' in window)) {
        alert('Dein Browser unterstützt keine direkten System-Benachrichtigungen.');
        return;
    }
    Notification.requestPermission().then(perm => {
        if (perm === 'granted') {
            navigator.serviceWorker.ready.then(reg => {
                reg.showNotification('💜 SAL App Benachrichtigungen aktiv!', {
                    body: 'Du erhältst neue Chat-Nachrichten und Anfragen jetzt direkt auf dein Handy.',
                    vibrate: [200, 100, 200]
                });
            });
        }
    });
}

function playPingSound() {
    try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(880, ctx.currentTime);
        gain.gain.setValueAtTime(0.08, ctx.currentTime);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.15);
    } catch(e) {}
}

let lastSeenMsgId = parseInt(localStorage.getItem('sal_last_msg_id') || '0');
let lastSeenNotifId = parseInt(localStorage.getItem('sal_last_notif_id') || '0');

async function pollAndroidNotifications() {
    try {
        const res = await fetch('/api/mobile/poll-events');
        const data = await res.json();
        if (!data.authenticated) return;

        if (data.latest_msg && data.latest_msg.id > lastSeenMsgId) {
            if (lastSeenMsgId !== 0) {
                playPingSound();
                if (Notification.permission === 'granted') {
                    navigator.serviceWorker.ready.then(reg => {
                        reg.showNotification('💬 Neue Nachricht von ' + data.latest_msg.sender_name, {
                            body: data.latest_msg.content,
                            vibrate: [200, 100, 200],
                            data: { url: '/m/chat' }
                        });
                    });
                }
            }
            lastSeenMsgId = data.latest_msg.id;
            localStorage.setItem('sal_last_msg_id', lastSeenMsgId);
        }

        if (data.latest_notif && data.latest_notif.id > lastSeenNotifId) {
            if (lastSeenNotifId !== 0) {
                playPingSound();
                if (Notification.permission === 'granted') {
                    navigator.serviceWorker.ready.then(reg => {
                        reg.showNotification('🔔 SAL Community', {
                            body: data.latest_notif.text,
                            vibrate: [150, 80, 150],
                            data: { url: data.latest_notif.link }
                        });
                    });
                }
            }
            lastSeenNotifId = data.latest_notif.id;
            localStorage.setItem('sal_last_notif_id', lastSeenNotifId);
        }
    } catch(e) {}
}
setInterval(pollAndroidNotifications, 6000);
pollAndroidNotifications();
</script>


<script>
function toggleV6Mail(e) {
    e.stopPropagation();
    const el = document.getElementById('v6MailDropdown');
    if (el) {
        el.style.display = (el.style.display === 'block') ? 'none' : 'block';
        if (el.style.display === 'block') refreshMail();
    }
}
function openMailChat(event, link) {
    event.preventDefault();
    document.getElementById('v6MailDropdown').style.display = 'none';
    openMiniChat(Number(link.dataset.senderId), link.dataset.senderName, false);
}
let mailRefreshSequence = 0;
async function refreshMail() {
    const list = document.getElementById('v6MailList');
    if (!list) return;
    const sequence = ++mailRefreshSequence;
    try {
        const response = await fetch('/api/mail-summary', {cache: 'no-store'});
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const data = await response.json();
        if (sequence !== mailRefreshSequence) return;
        document.getElementById('v6MailError').hidden = true;
        const badge = document.getElementById('v6-top-mail-badge');
        badge.textContent = data.unread;
        badge.hidden = data.unread === 0;
        list.replaceChildren();
        if (!data.messages.length) {
            const empty = document.createElement('div');
            empty.style.cssText = 'padding:1.5rem;text-align:center;color:var(--muted);font-size:0.85rem';
            empty.textContent = 'Noch keine Nachrichten';
            list.appendChild(empty);
        }
        data.messages.forEach(m => {
            const link = document.createElement('a');
            link.href = {{ url_for('inbox')|tojson }};
            link.dataset.senderId = m.sender_id;
            link.dataset.senderName = m.sender_name;
            link.addEventListener('click', event => openMailChat(event, link));
            link.style.cssText = 'display:flex;gap:10px;align-items:center;padding:0.75rem 1rem;border-bottom:1px solid var(--border);color:var(--text);' + (m.unread ? 'background:rgba(236,72,153,0.12)' : '');
            const details = document.createElement('div');
            details.style.cssText = 'flex:1;min-width:0';
            const name = document.createElement('div');
            name.style.cssText = 'font-weight:600;font-size:0.85rem';
            name.textContent = m.sender_name + (m.unread ? ' · ' + m.unread + ' neu' : '');
            const content = document.createElement('div');
            content.style.cssText = 'font-size:0.8rem;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis';
            content.textContent = m.content;
            const time = document.createElement('div');
            time.style.cssText = 'font-size:0.68rem;color:var(--muted)';
            time.textContent = m.created_at;
            if (m.sender_avatar) {
                const avatar = document.createElement('img');
                avatar.src = m.sender_avatar;
                avatar.alt = '';
                avatar.style.cssText = 'width:36px;height:36px;border-radius:50%;object-fit:cover;flex-shrink:0';
                link.appendChild(avatar);
            }
            details.append(name, content, time);
            link.appendChild(details);
            list.appendChild(link);
        });
    } catch (error) {
        if (sequence === mailRefreshSequence) document.getElementById('v6MailError').hidden = false;
        console.error('Nachrichtenübersicht konnte nicht aktualisiert werden:', error);
    }
}
if (document.getElementById('v6MailList')) {
    setInterval(refreshMail, 4000);
    refreshMail();
}
document.addEventListener('click', function(e) {
    const el = document.getElementById('v6MailDropdown');
    if (el && !el.contains(e.target)) el.style.display = 'none';
});
</script>

{% if user %}<script src="{{ cfg.music_public_url }}/static/profile-switch.js?v=13" data-platform="social" data-music-public="{{ cfg.music_public_url }}/" data-video-public="{{ cfg.video_public_url }}/" data-social-public="{{ request.url_root }}" data-music-base="&#47;SALMUSIC/" data-social-base="{% if request.headers.get('X-SAL-Direct-Alias') == 'social' %}&#47;{% else %}&#47;SALSocial&#47;{% endif %}" defer onerror="document.querySelector('[data-profile-switch-status]').textContent='Profilwechsel nicht verfügbar. Bitte SAL Music und die Verbindung prüfen.'"></script>
<style>
  .sal-sc-panel{position:fixed;top:0;right:0;width:min(410px,96vw);height:100dvh;z-index:990;background:var(--bg,#120d1d);border-left:1px solid rgba(251,113,154,.25);box-shadow:-10px 0 36px rgba(15,10,30,.45);display:flex;flex-direction:column;transform:translateX(0);transition:transform .22s cubic-bezier(.22,1,.36,1),width .2s ease}
  .sal-sc-panel.is-wide{width:min(760px,96vw)}
  .sal-sc-panel.is-collapsed{transform:translateX(100%);box-shadow:none}
  .sal-sc-head{height:48px;padding:0 12px;background:linear-gradient(135deg,#c21e70 0%,#7040cc 100%);color:#fff;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-shrink:0}
  .sal-sc-head-title{display:flex;align-items:center;gap:7px;font-weight:800;font-size:14px}
  .sal-sc-head-actions{display:flex;align-items:center;gap:6px}
  .sal-sc-btn{width:30px;height:30px;border-radius:9px;border:1px solid rgba(255,255,255,.25);background:rgba(255,255,255,.14);color:#fff;cursor:pointer;display:inline-grid;place-items:center;font-size:13px;text-decoration:none;padding:0}
  .sal-sc-btn:hover{background:rgba(255,255,255,.28)}
  .sal-sc-frame{flex:1;width:100%;border:0;background:transparent}
  .sal-sc-tab{position:fixed;right:18px;bottom:22px;z-index:989;display:inline-flex;align-items:center;gap:8px;padding:11px 18px;border:0;border-radius:999px;background:linear-gradient(135deg,#c21e70 0%,#7040cc 100%);color:#fff;font-weight:800;font-size:13.5px;box-shadow:0 10px 28px rgba(194,30,112,.4);cursor:pointer;transition:transform .15s,filter .15s}
  .sal-sc-tab:hover{transform:translateY(-2px);filter:brightness(1.08)}
  .sal-sc-tab[hidden]{display:none!important}
  .sal-sc-badge{min-width:20px;height:20px;padding:0 6px;border-radius:999px;background:#fff;color:#c21e70;font-size:11px;font-weight:800;display:inline-flex;align-items:center;justify-content:center}
  .sal-sc-badge[hidden]{display:none!important}
  @media(max-width:760px){.sal-sc-tab{bottom:74px;right:14px}}
</style>
<script>
(()=>{
  if(window.__salSocialChatDock)return;window.__salSocialChatDock=true;
  const K='sal_social_chat_collapsed_v1',W='sal_social_chat_wide_v1';
  const SL=String.fromCharCode(47);
  const seg=location.pathname.split(SL)[1]||'';
  const apiPrefix=/^SALSocial$/i.test(seg)?(SL+seg):'';
  const base={{ ((cfg.chat_public_url or 'https://chat.sal-sys.de').rstrip('/') + '/')|tojson }};
  const detectTheme=()=>{const bg=getComputedStyle(document.body).backgroundColor||'';const m=bg.match(/[0-9]+/g);if(m&&m.length>=3){const lum=(+m[0]*299+ +m[1]*587+ +m[2]*114)/1000;return lum<130?'dark':'light';}return 'dark';};
  let collapsed=true,wide=false;
  try{collapsed=localStorage.getItem(K)!=='0';wide=localStorage.getItem(W)==='1';}catch(_){}
  const tab=document.createElement('button');tab.type='button';tab.className='sal-sc-tab';
  tab.innerHTML='<span>💬</span><span>SAL Chat</span><span class="sal-sc-badge" data-sc-b hidden>0</span>';
  const panel=document.createElement('aside');panel.className='sal-sc-panel';
  panel.innerHTML='<div class="sal-sc-head"><div class="sal-sc-head-title"><span>💜</span><span>SAL Chat</span></div><div class="sal-sc-head-actions"><button type="button" class="sal-sc-btn" data-sc-w title="Breiter Modus für Video-Calls">⤢</button><a class="sal-sc-btn" href="'+base+'" target="_blank" rel="noopener" title="Im neuen Tab öffnen">↗</a><button type="button" class="sal-sc-btn" data-sc-c title="Ausblenden">✕</button></div></div><iframe class="sal-sc-frame" data-sc-f allow="camera; microphone; display-capture; autoplay; fullscreen; clipboard-write" title="SAL Chat"></iframe>';
  const frame=panel.querySelector('[data-sc-f]');let loaded=false;let pendingTarget=null;
  const sendOpenTarget=()=>{if(!pendingTarget||!frame.contentWindow)return;try{frame.contentWindow.postMessage({type:'sal-chat-open-contact',platform:'social',externalId:Number(pendingTarget.externalId||0),name:String(pendingTarget.name||''),handle:String(pendingTarget.handle||''),isPage:!!pendingTarget.isPage},'*');}catch(_){} };
  const loadFrame=async()=>{if(loaded)return;loaded=true;try{const r=await fetch(apiPrefix+SL+'api'+SL+'chat-sso-token',{credentials:'same-origin',cache:'no-store'});if(r.ok){const d=await r.json();if(d&&d.authenticated&&d.token){frame.src=base+'embed-sso?token='+encodeURIComponent(d.token)+'&platform=social&theme='+detectTheme();return;} } }catch(_){}frame.src=base+'?embed=1&platform=social&theme='+detectTheme();};
  const sync=()=>{panel.classList.toggle('is-collapsed',collapsed);panel.classList.toggle('is-wide',wide);tab.hidden=!collapsed;if(!collapsed)loadFrame();try{localStorage.setItem(K,collapsed?'1':'0');localStorage.setItem(W,wide?'1':'0');}catch(_){} };
  frame.addEventListener('load',()=>{if(pendingTarget)setTimeout(sendOpenTarget,250);});
  window.openSalChatWith=(target)=>{pendingTarget=target||null;collapsed=false;sync();if(loaded)sendOpenTarget();};
  window.closeSalChatDock=()=>{collapsed=true;sync();};
  tab.onclick=()=>{collapsed=false;sync();};
  panel.querySelector('[data-sc-c]').onclick=()=>{collapsed=true;sync();};
  panel.querySelector('[data-sc-w]').onclick=()=>{wide=!wide;sync();};
  window.addEventListener('message',ev=>{if(!ev.data)return;if(ev.data.type==='sal-chat-unread'){const n=Number(ev.data.count||0),b=tab.querySelector('[data-sc-b]');b.textContent=n>99?'99+':String(n);b.hidden=n<=0;}if(ev.data.type==='sal-chat-ready'&&pendingTarget){sendOpenTarget();pendingTarget=null;} });
  document.body.append(tab,panel);sync();
})();
</script>{% endif %}
<script>
(()=>{
  if(window.__salSocialSpa||!window.fetch||!window.DOMParser||!history.pushState)return;
  window.__salSocialSpa=true;
  let ctrl=null,bar=null;
  const SL=String.fromCharCode(47);
  const ensureBar=()=>{if(bar)return bar;bar=document.createElement('div');bar.style.cssText='position:fixed;top:0;left:0;height:3px;width:0;z-index:99999;background:linear-gradient(90deg,#c21e70,#7040cc);transition:width .25s ease,opacity .2s ease;opacity:0;pointer-events:none;';document.body.appendChild(bar);return bar;};
  const startBar=()=>{const b=ensureBar();b.style.opacity='1';b.style.width='35%';requestAnimationFrame(()=>{if(b.style.opacity==='1')b.style.width='78%';});};
  const stopBar=()=>{if(!bar)return;bar.style.width='100%';setTimeout(()=>{if(!bar)return;bar.style.opacity='0';setTimeout(()=>{if(bar)bar.style.width='0';},220);},120);};
  const blockedSegs=['login','logout','register','sso','admin','live','live-studio','api','static','webchat','download','salvideos','salmusic','salchat','salmail','salcalendar'];
  const isExcluded=(u)=>{
    if(u.origin!==location.origin)return true;
    const parts=u.pathname.toLowerCase().split(SL).filter(Boolean);
    for(const seg of parts){if(blockedSegs.includes(seg))return true;}
    const last=parts[parts.length-1]||'';
    if(last.includes('.')&&!last.endsWith('.html'))return true;
    return false;
  };
  const runScripts=async(box)=>{
    const list=Array.from(box.querySelectorAll('script'));
    for(const old of list){
      const s=document.createElement('script');
      for(const a of old.attributes)s.setAttribute(a.name,a.value);
      s.removeAttribute('defer');
      if(old.src){await new Promise(res=>{s.onload=res;s.onerror=res;old.replaceWith(s);});}
      else{s.textContent=old.textContent;old.replaceWith(s);}
    }
  };
  const navigate=async(rawUrl,push)=>{
    const target=new URL(rawUrl,location.href);
    if(isExcluded(target)){location.assign(target.href);return;}
    if(ctrl)ctrl.abort();
    ctrl=new AbortController();
    startBar();
    try{
      const res=await fetch(target.href,{credentials:'same-origin',headers:{'X-SAL-SPA':'1'},signal:ctrl.signal});
      const ct=(res.headers.get('content-type')||'').toLowerCase();
      if(!res.ok||!ct.includes('text/html')){location.assign(target.href);return;}
      const finalUrl=new URL(res.url||target.href,location.origin);
      if(isExcluded(finalUrl)){location.assign(finalUrl.href);return;}
      const html=await res.text();
      const doc=new DOMParser().parseFromString(html,'text/html');
      const nextBox=doc.getElementById('sal-social-main');
      const curBox=document.getElementById('sal-social-main');
      if(!nextBox||!curBox){location.assign(finalUrl.href);return;}
      curBox.querySelectorAll('video,audio').forEach(m=>{try{m.pause();}catch(_){} });
      document.querySelectorAll('.dropdown-panel.open').forEach(el=>el.classList.remove('open'));
      document.querySelectorAll('details[open]').forEach(el=>el.removeAttribute('open'));
      const samePath=finalUrl.pathname===location.pathname;
      const savedY=(!push&&history.state&&typeof history.state.scrollY==='number')?history.state.scrollY:null;
      if(push){try{history.replaceState({...(history.state||{}),spa:true,scrollY:window.scrollY},'',location.href);}catch(_){} history.pushState({spa:true,scrollY:0},'',finalUrl.href);}
      document.title=doc.title||document.title;
      curBox.innerHTML=nextBox.innerHTML;
      await runScripts(curBox);
      if(savedY!==null)window.scrollTo(0,savedY);
      else if(finalUrl.hash){const t=document.getElementById(finalUrl.hash.slice(1));if(t)t.scrollIntoView();}
      else if(!samePath)window.scrollTo(0,0);
    }catch(err){
      if(err&&err.name==='AbortError')return;
      location.assign(target.href);
    }finally{stopBar();}
  };
  document.addEventListener('click',ev=>{
    if(ev.defaultPrevented||ev.button!==0||ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey)return;
    const a=ev.target&&ev.target.closest?ev.target.closest('a[href]'):null;
    if(!a)return;
    if(a.target&&a.target!=='_self')return;
    if(a.hasAttribute('download')||a.hasAttribute('data-no-spa')||a.hasAttribute('onclick'))return;
    const href=a.getAttribute('href')||'';
    if(!href||href.startsWith('#')||href.startsWith('javascript:')||href.startsWith('mailto:'))return;
    let u;try{u=new URL(a.href,location.href);}catch(_){return;}
    if(isExcluded(u))return;
    if(u.pathname===location.pathname&&u.search===location.search&&u.hash)return;
    ev.preventDefault();
    navigate(u.href,true);
  });
  document.addEventListener('submit',ev=>{
    const f=ev.target;
    if(!f||f.tagName!=='FORM')return;
    if((f.method||'get').toLowerCase()!=='get')return;
    if(f.target&&f.target!=='_self'||f.hasAttribute('data-no-spa'))return;
    let u;try{u=new URL(f.getAttribute('action')||location.href,location.href);}catch(_){return;}
    if(isExcluded(u))return;
    u.search=new URLSearchParams(new FormData(f)).toString();
    ev.preventDefault();
    navigate(u.href,true);
  });
  window.addEventListener('popstate',()=>{navigate(location.href,false);});
})();
</script>
</body>
</html>
"""



def mail_summary(user_id):
    received = Message.query.filter_by(receiver_id=user_id, group_id=None)
    unread = received.filter_by(is_read=False).count()
    latest = db.session.query(db.func.max(Message.id).label('id')).filter(
        Message.receiver_id == user_id, Message.group_id.is_(None)
    ).group_by(Message.sender_id).subquery()
    messages = Message.query.join(latest, Message.id == latest.c.id).order_by(Message.id.desc()).limit(20).all()
    counts = dict(db.session.query(Message.sender_id, db.func.count(Message.id)).filter_by(
        receiver_id=user_id, group_id=None, is_read=False
    ).group_by(Message.sender_id).all())
    return {
        'unread': unread,
        'messages': [{
            'id': m.id, 'sender_id': m.sender_id,
            'sender_name': m.sender.display_name if m.sender else 'Mitglied',
            'sender_avatar': url_for('static', filename='uploads/' + m.sender.avatar) if m.sender and m.sender.avatar else '',
            'content': m.content or ('📎 Mediendatei' if m.media_file else ''),
            'created_at': m.created_at, 'unread': counts.get(m.sender_id, 0)
        } for m in messages]
    }


@app.route('/api/chat-sso-token', methods=['GET'])
def api_chat_sso_token():
    import base64 as _b64, hashlib as _hl, json as _json, time as _time
    user = current_user()
    if not user:
        resp = jsonify({'authenticated': False})
        resp.headers['Cache-Control'] = 'no-store'
        return resp
    key = (os.environ.get('SAL_MUSIC_API_KEY') or os.environ.get('SAL_CHAT_SOCIAL_KEY') or os.environ.get('SAL_SESSION_SECRET') or '').strip()
    if not key:
        resp = jsonify({'authenticated': False})
        resp.headers['Cache-Control'] = 'no-store'
        return resp
    is_page = bool(getattr(user, 'is_page', False))
    owner_id = user.owner_id if (is_page and getattr(user, 'owner_id', None)) else user.id
    owner = db.session.get(User, owner_id) or user
    link = SuiteAccountLink.query.filter_by(social_user_id=owner_id).first()
    claims = {
        'platform': 'social',
        'suite_subject': str(link.suite_user_id) if link else '',
        'username': str(getattr(owner, 'nickname', '') or f'social_{owner.id}'),
        'display_name': str(getattr(owner, 'display_name', '') or getattr(owner, 'nickname', '') or 'SAL Social'),
        'external_id': int(user.id) if is_page else 0,
        'external_name': str(user.display_name or user.nickname) if is_page else '',
        'is_admin': bool(getattr(owner, 'is_admin', False)),
        'exp': int(_time.time()) + 90,
    }
    b64 = _b64.urlsafe_b64encode(_json.dumps(claims, separators=(',', ':')).encode('utf-8')).decode('ascii').rstrip('=')
    sig = hmac.new(key.encode('utf-8'), b64.encode('utf-8'), _hl.sha256).hexdigest()
    resp = jsonify({'authenticated': True, 'token': f'{b64}.{sig}'})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/mail-summary')
def api_mail_summary():
    user = current_user()
    if not user:
        return jsonify({'error': 'unauthenticated'}), 401
    return jsonify(mail_summary(user.id))


@app.context_processor
def inject_v6_globals():
    u = current_user()
    summary = mail_summary(u.id) if u else {'unread': 0, 'messages': []}
    return dict(Message=Message, User=User, sal_video_id=sal_video_id, v6_unread_messages=summary['unread'],
                v6_recent_messages=summary['messages'])

def render_page(body_html, **kwargs):
    u = current_user()
    unread_messages_count = Message.query.filter_by(receiver_id=u.id, group_id=None, is_read=False).count() if u else 0
    cfg = {k: get_setting(k) for k in DEFAULT_SETTINGS.keys()}
    sidebar_users = []
    chat_groups = []
    recent_notifications = []
    unread_notifications = []
    open_reports_count = 0

    if u:
        sidebar_users = User.query.filter(User.id != u.id).order_by(User.id.desc()).limit(25).all()
        chat_groups = ChatGroup.query.order_by(ChatGroup.id.desc()).all()
        recent_notifications = Notification.query.filter_by(user_id=u.id).order_by(Notification.id.desc()).limit(15).all()
        unread_notifications = [n for n in recent_notifications if not n.is_read]
        if u.is_admin or u.is_moderator:
            open_reports_count = PostReport.query.filter_by(status="open").count()

    return render_template_string(
        BASE_HTML,
        body=render_template_string(body_html, cfg=cfg, user=u, **kwargs),
        user=u, cfg=cfg, sidebar_users=sidebar_users, chat_groups=chat_groups,
        recent_notifications=recent_notifications, unread_notifications=unread_notifications, unread_messages_count=unread_messages_count,
        open_reports_count=open_reports_count
    )


# =========================================================
# POST-EDITOR & POST-LISTE (QUILL, EMOJIS, AJAX, ANTWORTEN)
# =========================================================
POST_COMPOSER_MACRO = """
{% if user %}
<div class="card">
    <h3 style="margin-bottom:0.6rem;">✍️ Neuen Beitrag veröffentlichen</h3>
    <form method="post" action="{{ url_for('feed') }}" enctype="multipart/form-data" onsubmit="syncQuillContent()">
        <div id="quillEditor"></div>
        <input type="hidden" name="content" id="hiddenPostContent">

        <div class="emoji-bar">
            <span style="font-size:0.78rem; color:var(--muted); align-self:center; margin-right:4px;">Emojis:</span>
            {% for em in ['😀','😂','🥰','😎','🤩','🤔','❤️','💜','🔥','✨','🎶','🎤','🌈','☕','🙌','👍'] %}
                <button type="button" class="emoji-btn" onclick="insertQuillEmoji('{{ em }}')">{{ em }}</button>
            {% endfor %}
        </div>

        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.6rem; margin-top:0.8rem;">
            <div style="display:flex; gap:0.5rem; align-items:center; flex-wrap:wrap;">
                <input type="file" name="media" accept="image/*,video/*" style="width:auto; font-size:0.82rem;">
                <select name="visibility" style="width:auto; font-size:0.84rem;">
                    <option value="public" {% if user.default_post_visibility == 'public' %}selected{% endif %}>🌍 Öffentlich (auch außerhalb der Plattform)</option>
                    <option value="platform" {% if user.default_post_visibility == 'platform' %}selected{% endif %}>👥 Auf der Plattform (nur Eingeloggte)</option>
                    <option value="friends" {% if user.default_post_visibility == 'friends' %}selected{% endif %}>🤝 Nur Freunde</option>
                    <option value="private" {% if user.default_post_visibility == 'private' %}selected{% endif %}>🔒 Nur für mich</option>
                </select>
            </div>
            <button type="submit">🚀 Beitrag posten</button>
        </div>
    </form>
</div>
<script>
var quill = new Quill('#quillEditor', {
    theme: 'snow',
    placeholder: 'Teile deine Gedanken, Geschichten, Fotos oder einen Link (Vorschau lädt automatisch)...',
    modules: { toolbar: [['bold', 'italic', 'underline'], [{'list': 'ordered'}, {'list': 'bullet'}], ['link', 'clean']] }
});
function insertQuillEmoji(em) {
    const range = quill.getSelection(true);
    quill.insertText(range.index, em);
}
function syncQuillContent() {
    document.getElementById('hiddenPostContent').value = quill.root.innerHTML;
}
</script>
{% endif %}
"""

POST_LIST_MACRO = """
{% for p in posts %}
<div class="card" id="post-{{ p.id }}">
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.75rem; flex-wrap:wrap; gap:0.5rem;">
        <div style="display:flex; gap:0.75rem; align-items:center;">
            <img src="{{ '/static/uploads/' + p.user.avatar if p.user.avatar else 'https://ui-avatars.com/api/?background=ec4899&color=fff&name=' + p.user.display_name }}" class="avatar-sm">
            <div>
                <a href="{{ url_for('profile_by_nick', nickname=p.user.nickname) }}" style="font-weight:700; color:var(--text);">
                    {{ p.user.display_name }}
                    {% if p.user.is_verified %}<span class="verified-check">✓</span>{% endif %}
                    <span style="color:var(--muted); font-weight:400;">(@{{ p.user.nickname }})</span>
                </a>
                <div style="font-size:0.75rem; color:var(--muted);">
                    {{ p.created_at }} • 📍 {{ p.user.city }} •
                    {% if p.visibility == 'public' %}🌍 Öffentlich
                    {% elif p.visibility == 'platform' %}👥 Plattform
                    {% elif p.visibility == 'friends' %}🤝 Nur Freunde
                    {% else %}🔒 Nur ich{% endif %}
                </div>
            </div>
        </div>
        <div style="display:flex; gap:0.4rem;">
            {% if user and (user.id == p.user_id or user.is_admin) %}
                <button type="button" class="btn-secondary btn-sm" onclick="document.getElementById('edit-box-{{ p.id }}').style.display='block'">✏️ Bearbeiten</button>
                <form method="post" action="{{ url_for('delete_post', post_id=p.id) }}" onsubmit="return confirm('Beitrag wirklich löschen?');">
                    <button type="submit" class="btn-danger btn-sm">🗑️</button>
                </form>
            {% endif %}
            {% if user and user.id != p.user_id %}
                <button type="button" class="btn-secondary btn-sm" onclick="document.getElementById('report-box-{{ p.id }}').style.display='block'">🚩 Melden</button>
            {% endif %}
        </div>
    </div>

    <div class="post-body">{{ p.content|safe }}</div>

    {% if user and (user.id == p.user_id or user.is_admin) %}
    <div id="edit-box-{{ p.id }}" style="display:none; margin-top:0.8rem; padding:0.8rem; background:var(--bg); border-radius:8px;">
        <form method="post" action="{{ url_for('edit_post', post_id=p.id) }}">
            <textarea name="content" rows="3" required>{{ p.content }}</textarea>
            <div style="display:flex; gap:0.5rem; margin-top:0.4rem;">
                <select name="visibility" style="width:auto;">
                    <option value="public" {% if p.visibility == 'public' %}selected{% endif %}>🌍 Öffentlich</option>
                    <option value="platform" {% if p.visibility == 'platform' %}selected{% endif %}>👥 Plattform</option>
                    <option value="friends" {% if p.visibility == 'friends' %}selected{% endif %}>🤝 Freunde</option>
                    <option value="private" {% if p.visibility == 'private' %}selected{% endif %}>🔒 Nur für mich</option>
                </select>
                <button type="submit" class="btn-sm">Speichern</button>
                <button type="button" class="btn-secondary btn-sm" onclick="document.getElementById('edit-box-{{ p.id }}').style.display='none'">Abbrechen</button>
            </div>
        </form>
    </div>
    {% endif %}

    {% if user %}
    <div id="report-box-{{ p.id }}" style="display:none; margin-top:0.8rem; padding:0.8rem; background:var(--bg); border-radius:8px;">
        <form method="post" action="{{ url_for('report_post', post_id=p.id) }}" style="display:flex; gap:0.4rem;">
            <input type="text" name="reason" placeholder="Grund für die Meldung an die Moderation..." required>
            <button type="submit" class="btn-danger btn-sm">Meldung absenden</button>
        </form>
    </div>
    {% endif %}

    {% if p.media_file %}
        <div style="margin-top:0.75rem;">
            {% if p.media_type == 'video' %}
                <video src="/static/uploads/{{ p.media_file }}" controls style="max-width:100%; max-height:420px; border-radius:10px;"></video>
            {% else %}
                <img src="/static/uploads/{{ p.media_file }}" style="max-width:100%; max-height:420px; border-radius:10px;">
            {% endif %}
        </div>
    {% endif %}

    {% set embedded_video_id = sal_video_id(p.content, p.link_url) %}
    {% if embedded_video_id %}
        <div class="sal-video-embed" style="margin-top:0.75rem;">
            <video controls playsinline preload="none" poster="{{ cfg.video_public_url }}/api/videos/{{ embedded_video_id }}/thumbnail" style="display:block;width:100%;max-height:420px;background:#000;border-radius:10px;" aria-label="SAL Video abspielen">
                <source src="{{ cfg.video_public_url }}/media/{{ embedded_video_id }}">
                Dein Browser unterst&#252;tzt die Videowiedergabe nicht.
            </video>
            <a href="{{ cfg.video_public_url }}/watch/{{ embedded_video_id }}">Auf SAL Videos ansehen</a>
        </div>
    {% endif %}

    {% if p.link_url and not embedded_video_id %}
        <a href="{{ p.link_url }}" target="_blank" class="link-preview" rel="noopener noreferrer">
            {% if p.link_image %}<img src="{{ p.link_image }}" alt="Preview">{% endif %}
            <div>
                <div style="font-weight:700; color:var(--text);">{{ p.link_title or p.link_url }}</div>
                {% if p.link_desc %}<div style="font-size:0.84rem; color:var(--muted);">{{ p.link_desc }}</div>{% endif %}
                <div style="font-size:0.75rem; color:var(--accent);">{{ p.link_url }}</div>
            </div>
        </a>
    {% endif %}

    <!-- AJAX LIKE / DISLIKE LEISTE OHNE RELOAD -->
    <div style="display:flex; gap:0.6rem; margin-top:0.9rem; padding-top:0.7rem; border-top:1px solid var(--border); align-items:center;">
        <button type="button" class="btn-secondary btn-sm" onclick="reactPostAjax({{ p.id }}, 'like')">
            👍 <span id="like-count-{{ p.id }}">{{ like_counts.get(p.id, 0) }}</span>
        </button>
        <button type="button" class="btn-secondary btn-sm" onclick="reactPostAjax({{ p.id }}, 'dislike')">
            👎 <span id="dislike-count-{{ p.id }}">{{ dislike_counts.get(p.id, 0) }}</span>
        </button>
        <span style="font-size:0.82rem; color:var(--muted); margin-left:0.4rem;">💬 {{ p.comments|length }} Kommentare</span>
    </div>

    <!-- KOMMENTARE & ANTWORTEN -->
    <div id="comments-list-{{ p.id }}" style="margin-top:0.6rem; padding-left:0.75rem; border-left:2px solid var(--border);">
        {% for c in p.comments if not c.parent_id %}
            <div style="font-size:0.86rem; margin-bottom:0.45rem;">
                <a href="{{ url_for('profile_by_nick', nickname=c.user.nickname) }}"><strong>{{ c.user.display_name }}</strong></a>:
                {{ c.content }} <span style="font-size:0.72rem; color:var(--muted);">({{ c.created_at }})</span>
                {% if user %}
                    <a href="javascript:void(0)" onclick="document.getElementById('reply-form-{{ c.id }}').style.display='flex'" style="font-size:0.74rem; margin-left:6px;">↩ Antworten</a>
                    <form id="reply-form-{{ c.id }}" onsubmit="submitCommentAjax(event, {{ p.id }}, {{ c.id }})" style="display:none; gap:0.35rem; margin-top:0.3rem;">
                        <input type="text" id="reply-input-{{ c.id }}" placeholder="Antwort an {{ c.user.display_name }}..." style="padding:0.25rem 0.5rem; font-size:0.8rem;">
                        <button type="submit" class="btn-sm">Senden</button>
                    </form>
                {% endif %}
                {% for sub in p.comments if sub.parent_id == c.id %}
                    <div style="margin-left:1.5rem; margin-top:0.3rem; font-size:0.83rem; color:var(--text);">
                        ↳ <a href="{{ url_for('profile_by_nick', nickname=sub.user.nickname) }}"><strong>{{ sub.user.display_name }}</strong></a>:
                        {{ sub.content }} <span style="font-size:0.7rem; color:var(--muted);">({{ sub.created_at }})</span>
                    </div>
                {% endfor %}
            </div>
        {% endfor %}
    </div>

    {% if user %}
    <form onsubmit="submitCommentAjax(event, {{ p.id }})" style="display:flex; gap:0.4rem; margin-top:0.55rem;">
        <input type="text" id="comment-input-{{ p.id }}" placeholder="Kommentar schreiben..." required style="padding:0.4rem 0.65rem; font-size:0.84rem;">
        <button type="submit" class="btn-sm">Kommentieren</button>
    </form>
    {% endif %}
</div>
{% else %}
<p style="color:var(--muted);">Noch keine sichtbaren Beiträge vorhanden.</p>
{% endfor %}
"""


def get_reaction_counts():
    likes, dislikes = {}, {}
    for r in PostReaction.query.all():
        if r.reaction == "like":
            likes[r.post_id] = likes.get(r.post_id, 0) + 1
        else:
            dislikes[r.post_id] = dislikes.get(r.post_id, 0) + 1
    return likes, dislikes


# =========================================================
# STARTSEITE (WARUM ICH DIE SEITE BAUE) & ENTDECKEN
# =========================================================
@app.route("/dokumente/<name>")
def project_document(name):
    documents = {"roadmap": "ROADMAP.md", "changelog": "CHANGELOG.md"}
    if name not in documents:
        abort(404)
    return send_from_directory(app.root_path, documents[name], mimetype="text/plain", conditional=True)


@app.route("/")
def index():
    if current_user():
        return redirect(url_for("discover"))
    return redirect(url_for("landing"))


@app.route("/willkommen")
def landing():
    recent_public_posts = [p for p in Post.query.order_by(Post.id.desc()).limit(10).all() if p.visibility == "public"][:4]
    return render_page("""
    <div class="card" style="padding:2.2rem; background: linear-gradient(135deg, rgba(236,72,153,0.18), rgba(139,92,246,0.18)); text-align:center;">
        <h1 style="font-size:2rem; margin-bottom:0.6rem;">{{ cfg.landing_hero_title }}</h1>
        <p style="font-size:1.1rem; color:var(--muted); max-width:720px; margin:0 auto 1.4rem;">{{ cfg.landing_hero_sub }}</p>
        <div style="display:flex; justify-content:center; gap:0.8rem; flex-wrap:wrap;">
            {% if not user %}
                <a href="{{ url_for('register') }}" class="btn" style="padding:0.75rem 1.5rem; font-size:1rem;">🚀 Jetzt kostenlos mitmachen</a>
                <a href="{{ url_for('discover') }}" class="btn btn-secondary" style="padding:0.75rem 1.5rem; font-size:1rem;">👥 Profile anschauen</a>
            {% else %}
                <a href="{{ url_for('discover') }}" class="btn">👥 Menschen entdecken</a>
                <a href="{{ url_for('feed') }}" class="btn btn-secondary">🌍 Zum Community-Ticker</a>
            {% endif %}
        </div>
    </div>

    <div class="card">
        <h2>❤️ Hintergrund & Mission dieser Plattform</h2>
        <div style="margin-top:0.8rem; color:var(--text); line-height:1.75;">
            {{ cfg.landing_story_html|safe }}
        </div>
    </div>

    {% if public_posts %}
    <h3 style="margin:1.5rem 0 0.8rem;">🌍 Aktuelle öffentliche Einblicke aus dem Community-Ticker</h3>
    <div class="grid">
        {% for p in public_posts %}
        <div class="card">
            <div style="font-weight:700;">{{ p.user.display_name }} (@{{ p.user.nickname }})</div>
            <div style="font-size:0.75rem; color:var(--muted); margin-bottom:0.5rem;">{{ p.created_at }}</div>
            <div>{{ p.content|safe }}</div>
        </div>
        {% endfor %}
    </div>
    {% endif %}
    """, public_posts=recent_public_posts)


@app.route("/entdecken")
def discover():
    user = current_user()
    city_filter = request.args.get("city", "").strip()
    interest_filter = request.args.get("interest", "").strip()

    all_users = User.query.order_by(User.id.desc()).all()
    my_interests = set(i.lower() for i in parse_list(user.interests)) if user else set()
    profiles = []

    for u in all_users:
        if user and u.id == user.id:
            continue
        if u.privacy_profile == "registered" and not user:
            continue
        if u.privacy_profile == "friends" and (not user or not are_friends(u.id, user.id)):
            continue
        if city_filter and city_filter.lower() not in u.city.lower() and not u.plz_prefix.startswith(city_filter):
            continue
        if interest_filter and interest_filter.lower() not in u.interests.lower():
            continue

        their_interests = parse_list(u.interests)
        shared = [i for i in their_interests if i.lower() in my_interests]
        same_city = bool(user and user.city.lower() == u.city.lower())
        same_region = bool(user and user.plz_prefix[:2] == u.plz_prefix[:2])
        score = len(shared) * 2 + (3 if same_city else (1 if same_region else 0))

        profiles.append({
            "u": u, "interests": their_interests, "shared": shared,
            "same_city": same_city, "same_region": same_region, "score": score,
            "badges": parse_list(u.profile_badges)[:3]
        })

    if user:
        profiles.sort(key=lambda x: x["score"], reverse=True)

    return render_page("""
    <form class="card" method="get" style="display:flex; gap:0.75rem; flex-wrap:wrap;">
        <input type="text" name="city" placeholder="Stadt oder PLZ (z.B. Berlin oder 13)" value="{{ city_filter }}" style="flex:1; min-width:180px;">
        <input type="text" name="interest" placeholder="Interesse (z.B. Musik, IT)" value="{{ interest_filter }}" style="flex:1; min-width:180px;">
        <button type="submit">Filtern</button>
        {% if city_filter or interest_filter %}<a href="{{ url_for('discover') }}" class="btn btn-secondary">Reset</a>{% endif %}
    </form>

    <div class="grid">
        {% for p in profiles %}
        <div class="card" style="display:flex; flex-direction:column; justify-content:space-between;">
            <div>
                <div style="display:flex; gap:0.85rem; align-items:center;">
                    <img src="{{ '/static/uploads/' + p.u.avatar if p.u.avatar else 'https://ui-avatars.com/api/?background=ec4899&color=fff&name=' + p.u.display_name }}" class="avatar-sm">
                    <div>
                        <h3>
                            <a href="{{ url_for('profile_by_nick', nickname=p.u.nickname) }}" style="color:var(--text);">{{ p.u.display_name }}, {{ p.u.age }}</a>
                            {% if p.u.is_verified %}<span class="verified-check">✓</span>{% endif %}
                        </h3>
                        <span style="font-size:0.8rem; color:var(--muted);">@{{ p.u.nickname }} • 📍 {{ p.u.city }}</span>
                    </div>
                </div>
                {% if p.badges %}
                <div class="badge-row" style="margin-top:0.5rem;">
                    {% for b in p.badges %}<span class="role-tag {{ b }}" style="font-size:0.68rem; padding:0.15rem 0.55rem;">{{ b }}</span>{% endfor %}
                </div>
                {% endif %}
                <p style="font-size:0.9rem; color:var(--text); margin:0.6rem 0;">{{ p.u.bio[:150] }}</p>
            </div>
            <div style="display:flex; gap:0.5rem; margin-top:0.8rem;">
                <a href="{{ url_for('profile_by_nick', nickname=p.u.nickname) }}" class="btn btn-secondary" style="flex:1;">👤 Profil</a>
                {% if user %}
                <button type="button" class="btn" style="flex:1;" data-chat-id="{{ p.u.id }}" data-chat-name="{{ p.u.display_name or p.u.nickname }}" data-chat-handle="{{ p.u.nickname or '' }}" data-chat-page="{{ '1' if p.u.is_page else '0' }}" onclick="openSalChatFromBtn(this)">💬 Nachricht</button>
                {% endif %}
            </div>
        </div>
        {% else %}
        <p>Keine Profile gefunden.</p>
        {% endfor %}
    </div>
    """, profiles=profiles, city_filter=city_filter, interest_filter=interest_filter)


# =========================================================
# COMMUNITY-TICKER (DIREKT POSTEN + FILTERBARE SICHTBARKEIT)
# =========================================================
@app.route("/feed", methods=["GET", "POST"])
def feed():
    user = current_user()
    if request.method == "POST":
        if not user:
            return redirect(url_for("login"))
        content = request.form.get("content", "").strip()
        vis = request.form.get("visibility", user.default_post_visibility or "public")
        fname, mtype = save_upload(request.files.get("media"))
        l_url, l_title, l_desc, l_img = extract_link_preview(content)

        if content or fname:
            post = Post(
                user_id=user.id, content=content, visibility=vis,
                media_file=fname, media_type=mtype,
                link_url=l_url, link_title=l_title, link_desc=l_desc, link_image=l_img
            )
            db.session.add(post)
            db.session.commit()
            flash("Dein Beitrag wurde veröffentlicht!")
        return redirect(request.referrer or url_for("feed"))

    all_posts = Post.query.order_by(Post.id.desc()).limit(80).all()
    visible_posts = [p for p in all_posts if can_view_post(p, user)]
    likes, dislikes = get_reaction_counts()

    html = "<h2 style='margin-bottom:1rem;'>🌍 Community-Ticker – Direkt posten & austauschen</h2>" + POST_COMPOSER_MACRO + POST_LIST_MACRO
    return render_page(html, posts=visible_posts, like_counts=likes, dislike_counts=dislikes)


@app.route("/post/<int:post_id>/edit", methods=["POST"])
def edit_post(post_id):
    u = current_user()
    post = Post.query.get_or_404(post_id)
    if u and (u.id == post.user_id or u.is_admin):
        post.content = request.form.get("content", "").strip()
        post.visibility = request.form.get("visibility", post.visibility)
        db.session.commit()
        flash("Beitrag aktualisiert!")
    return redirect(request.referrer or url_for("feed"))


@app.route("/post/<int:post_id>/delete", methods=["POST"])
def delete_post(post_id):
    u = current_user()
    post = Post.query.get_or_404(post_id)
    if u and (u.id == post.user_id or u.is_admin or u.is_moderator):
        db.session.delete(post)
        db.session.commit()
        flash("Beitrag gelöscht.")
    return redirect(request.referrer or url_for("feed"))


@app.route("/post/<int:post_id>/report", methods=["POST"])
def report_post(post_id):
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    reason = request.form.get("reason", "").strip()
    if reason:
        db.session.add(PostReport(post_id=post_id, reporter_id=u.id, reason=reason))
        db.session.commit()
        flash("Beitrag wurde an die Moderation gemeldet.")
    return redirect(request.referrer or url_for("feed"))


# =========================================================
# AJAX API FÜR LIKES & KOMMENTARE (OHNE RELOAD)
# =========================================================
@app.route("/api/post/<int:post_id>/react/<rtype>", methods=["POST"])
def api_react_post(post_id, rtype):
    u = current_user()
    if not u or rtype not in ("like", "dislike"):
        return jsonify({"error": "unauthenticated"}), 401
    post = Post.query.get_or_404(post_id)
    if not can_view_post(post, u):
        abort(404)
    existing = PostReaction.query.filter_by(post_id=post_id, user_id=u.id).first()
    if existing:
        if existing.reaction == rtype:
            db.session.delete(existing)
        else:
            existing.reaction = rtype
    else:
        db.session.add(PostReaction(post_id=post_id, user_id=u.id, reaction=rtype))
        create_notification(
            post.user_id, "like",
            f"👍 {u.display_name} hat auf deinen Beitrag reagiert.",
            link=url_for("profile_by_nick", nickname=post.user.nickname, tab="wall"),
            actor_id=u.id
        )
    db.session.commit()
    likes = PostReaction.query.filter_by(post_id=post_id, reaction="like").count()
    dislikes = PostReaction.query.filter_by(post_id=post_id, reaction="dislike").count()
    return jsonify({"likes": likes, "dislikes": dislikes})


@app.route("/api/post/<int:post_id>/comment", methods=["POST"])
def api_comment_post(post_id):
    u = current_user()
    if not u:
        return jsonify({"error": "unauthenticated"}), 401
    post = Post.query.get_or_404(post_id)
    if not can_view_post(post, u):
        abort(404)
    data = request.get_json(silent=True) or {}
    content = (data.get("content") or "").strip()
    parent_id = data.get("parent_id")
    if not content:
        return jsonify({"error": "empty"}), 400
    if parent_id is not None:
        if not isinstance(parent_id, int) or not Comment.query.filter_by(id=parent_id, post_id=post_id).first():
            return jsonify({"error": "invalid_parent"}), 400
    c = Comment(post_id=post_id, user_id=u.id, parent_id=parent_id, content=content)
    db.session.add(c)
    db.session.commit()
    create_notification(
        post.user_id, "comment",
        f"💬 {u.display_name} hat deinen Beitrag kommentiert: '{content[:40]}'",
        link=url_for("profile_by_nick", nickname=post.user.nickname, tab="wall"),
        actor_id=u.id
    )
    return jsonify({
        "id": c.id, "content": c.content, "created_at": c.created_at,
        "display_name": u.display_name, "nickname": u.nickname
    })


# =========================================================
# PROFILSEITE (/@NICKNAME) MIT BLAUEM HAKEN & BANNER-TAGS
# =========================================================
@app.post('/profile/suite-platform')
def select_suite_platform():
    user = current_user()
    if not user:
        abort(401)
    if not session.get('suite_profile_csrf') or not hmac.compare_digest(
            session['suite_profile_csrf'], request.form.get('csrf_token', '')):
        abort(403)
    kind = request.form.get('kind')
    if kind not in ('music', 'video'):
        abort(400)
    try:
        selected_id = int(request.form.get('profile_id', ''))
    except ValueError:
        abort(400)
    artists, channels, errors = suite_profile_choices(user)
    if any(error.startswith('SAL Music' if kind == 'music' else 'SAL Videos') for error in errors):
        flash('Die Plattformzuordnung konnte nicht geprüft werden. Bitte später erneut versuchen.')
        return redirect(url_for('profile_by_nick', nickname=user.nickname), code=303)
    choices = artists if kind == 'music' else channels
    if selected_id != 0 and not any(item['id'] == selected_id for item in choices):
        abort(403)
    selection = db.session.get(SuiteProfileSelection, user.id)
    if not selection:
        selection = SuiteProfileSelection(social_user_id=user.id)
        db.session.add(selection)
    if kind == 'music':
        selection.music_artist_id = selected_id or None
    else:
        selection.video_channel_id = selected_id or None
    db.session.commit()
    flash('Plattformprofil gespeichert.')
    return redirect(url_for('profile_by_nick', nickname=user.nickname), code=303)


@app.get("/fanpage/<int:page_id>")
def fanpage_by_id(page_id):
    page = User.query.filter_by(id=page_id, is_page=True).first_or_404()
    return redirect(url_for('profile_by_nick', nickname=page.nickname))


@app.route("/@<nickname>")
def profile_by_nick(nickname):
    u = User.query.filter(db.func.lower(User.nickname) == nickname.lower()).first_or_404()
    viewer = current_user()
    is_own = bool(viewer and viewer.id == u.id)
    tab = request.args.get("tab", "about")
    album_filter = request.args.get("album", type=int)

    all_user_posts = Post.query.filter_by(user_id=u.id).order_by(Post.id.desc()).all()
    posts = [p for p in all_user_posts if can_view_post(p, viewer)]
    likes, dislikes = get_reaction_counts()

    photo_albums = Album.query.filter_by(user_id=u.id, album_type="image").all()
    video_albums = Album.query.filter_by(user_id=u.id, album_type="video").all()
    photos_q = MediaItem.query.filter_by(user_id=u.id, media_type="image")
    videos_q = MediaItem.query.filter_by(user_id=u.id, media_type="video")
    if album_filter:
        photos_q = photos_q.filter_by(album_id=album_filter)
        videos_q = videos_q.filter_by(album_id=album_filter)
    photos = photos_q.order_by(MediaItem.id.desc()).all()
    videos = videos_q.order_by(MediaItem.id.desc()).all()
    websites = UserWebsite.query.filter_by(user_id=u.id).order_by(UserWebsite.id.desc()).all()
    suite_artists, suite_channels, suite_errors = suite_profile_choices(u)
    selection = db.session.get(SuiteProfileSelection, u.id)
    suite_artist = selected_suite_profile(suite_artists, selection.music_artist_id if selection else None, auto=not u.is_page)
    suite_channel = selected_suite_profile(suite_channels, selection.video_channel_id if selection else None, auto=not u.is_page)
    if not suite_channel and (not selection or selection.video_channel_id is None) and suite_artist:
        suite_channel = next((item for item in suite_channels if item['id'] == suite_artist.get('video_channel_id')), None)
    owner_artist, owner_channel = suite_artist, suite_channel
    admin_link = db.session.get(PageMusicLink, u.id) if u.is_page else None
    admin_label_link = db.session.get(PageMusicLabelLink, u.id) if u.is_page else None
    suite_label = None
    is_label = is_label_page(u)
    label_artists = []
    artist_filter = request.args.get('artist', type=int)
    if admin_label_link:
        try:
            suite_label = music_label_detail(admin_label_link.music_label_id) if is_label else next((item for item in music_label_catalog() if item['id'] == admin_label_link.music_label_id), None)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            suite_errors.append('SAL-Music-Label ist derzeit nicht erreichbar.')
    if admin_link:
        suite_artist, suite_channel, admin_errors = admin_page_music_profile(admin_link.music_artist_id)
        suite_errors += admin_errors
    video_link = db.session.get(PageVideoLink, u.id) if u.is_page else None
    if video_link:
        try:
            suite_channel = admin_video_profile(video_link.video_channel_id)
        except (requests.RequestException, ValueError, TypeError, KeyError):
            suite_channel = None
            suite_errors.append("SAL Videos: Verknüpfter Kanal nicht erreichbar.")
    if is_own and u.is_page:
        images_changed = sync_page_images(u, artist=suite_artist, channel=suite_channel)
        if sync_page_bio(u) or images_changed:
            db.session.commit()
    suite_releases = music_releases(suite_artist)
    suite_videos = suite_channel['videos'] if suite_channel else []
    if is_label:
        suite_releases, suite_videos = [], []
        if suite_label:
            label_artists, artist_filter, suite_releases, suite_videos, label_errors = label_content(
                suite_label, artist_filter, tab == 'videos', video_link.video_channel_id if video_link else None)
            suite_errors += label_errors
        elif not admin_label_link:
            suite_errors.append('Noch kein SAL-Music-Label verknüpft.')
    if is_own and (len(suite_artists) > 1 or len(suite_channels) > 1 or (u.is_page and (suite_artists or suite_channels))):
        session.setdefault('suite_profile_csrf', secrets.token_urlsafe(32))

    friends_count = Relation.query.filter(
        ((Relation.from_user_id == u.id) | (Relation.to_user_id == u.id)) &
        (Relation.rel_type == "friend") & (Relation.status == "accepted")
    ).count()
    followers_count = Relation.query.filter_by(to_user_id=u.id, rel_type="follow").count()
    subs_count = Relation.query.filter_by(to_user_id=u.id, rel_type="subscribe").count()

    friend_status = None
    my_rels = set()
    if viewer and not is_own:
        fr = Relation.query.filter(
            (((Relation.from_user_id == viewer.id) & (Relation.to_user_id == u.id)) |
             ((Relation.from_user_id == u.id) & (Relation.to_user_id == viewer.id))) &
            (Relation.rel_type == "friend")
        ).first()
        if fr:
            friend_status = fr.status
        for r in Relation.query.filter_by(from_user_id=viewer.id, to_user_id=u.id).all():
            my_rels.add(r.rel_type)

    badges = parse_list(u.profile_badges)[:3]
    live_stream = LiveStream.query.filter_by(user_id=u.id, is_live=True).order_by(LiveStream.id.desc()).first()

    profile_html = """
    <style>
        .suite-profile-content .grid { grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr)); }
        @media (max-width: 768px) { #suite-music-player { bottom: 62px !important; } }
    </style>

    <div class="card" style="padding:0; overflow:hidden;">
        <div class="cover-wrap">
            {% if u.cover %}<img src="/static/uploads/{{ u.cover }}" class="cover-banner">{% endif %}
            <!-- MAXIMAL 3 TAG-BUTTONS RECHTS UNTEN IM TITELBILD -->
            {% if badges or suite_artist or suite_channel or suite_label %}
            <div class="banner-badges">
                {% for b in badges %}<span class="role-tag {{ b }}">✦ {{ b }}</span>{% endfor %}
                {% if suite_artist %}<a class="role-tag ARTIST" href="{{ cfg.music_public_url }}/artists/{{ suite_artist.id }}">♫ Artist Profil</a>{% endif %}
                {% if suite_label %}<a class="role-tag ARTIST" href="{{ cfg.music_public_url }}/labels/{{ suite_label.id }}">♫ Label: {{ suite_label.name }}</a>{% if suite_label.video_channel_id %}<a class="role-tag ARTIST" href="{{ cfg.video_public_url }}/channel/{{ suite_label.video_channel_id }}">▶ Label-Channel</a>{% endif %}{% endif %}
                {% if suite_channel %}<a class="role-tag ARTIST" href="{{ cfg.video_public_url }}/channel/{{ suite_channel.id }}">▶ SAL Video Channel</a>{% endif %}
            </div>
            {% endif %}
        </div>

        <div style="padding: 0 1.5rem 1rem;">
            <div style="display:flex; justify-content:space-between; align-items:flex-end; flex-wrap:wrap; gap:1rem;">
                <div style="position:relative;">
                    <img src="{{ '/static/uploads/' + u.avatar if u.avatar else 'https://ui-avatars.com/api/?size=200&background=ec4899&color=fff&name=' + u.display_name }}" class="avatar-lg" {% if live_stream %}style="border-color:#ef4444;"{% endif %}>
                    {% if live_stream %}<a href="{{ url_for('live_studio') }}#stream-{{ live_stream.id }}" style="position:absolute; z-index:6; bottom:0; left:50%; transform:translateX(-50%); background:#dc2626; color:white; border-radius:999px; padding:2px 10px; font-size:0.75rem; font-weight:800;">LIVE</a>{% endif %}
                </div>
                <div style="display:flex; gap:0.45rem; flex-wrap:wrap;">
                    {% if is_own %}
                        <a href="{{ url_for('edit_profile', section='general') }}" class="btn btn-secondary">✏️ Profil bearbeiten</a>
                    {% elif user %}
                        <form method="post" action="{{ url_for('toggle_relation', target_id=u.id, rtype='friend') }}" style="display:inline;">
                            <button type="submit" class="btn {{ 'btn-secondary' if friend_status else '' }}">
                                {% if friend_status == 'accepted' %}🤝 Befreundet
                                {% elif friend_status == 'pending' %}⏳ Anfrage gesendet
                                {% else %}➕ Freundschaftsanfrage{% endif %}
                            </button>
                        </form>
                        <form method="post" action="{{ url_for('toggle_relation', target_id=u.id, rtype='follow') }}" style="display:inline;">
                            <button type="submit" class="btn btn-secondary">{{ '✓ Gefolgt' if 'follow' in my_rels else '👣 Folgen' }}</button>
                        </form>
                        <form method="post" action="{{ url_for('toggle_relation', target_id=u.id, rtype='subscribe') }}" style="display:inline;">
                            <button type="submit" class="btn btn-secondary">{{ '🔔 Abonniert' if 'subscribe' in my_rels else '🔔 Abonnieren' }}</button>
                        </form>
                        <button type="button" class="btn" data-chat-id="{{ u.id }}" data-chat-name="{{ u.display_name or u.nickname }}" data-chat-handle="{{ u.nickname or '' }}" data-chat-page="{{ '1' if u.is_page else '0' }}" onclick="openSalChatFromBtn(this)">💬 Nachricht</button>
                    {% endif %}
                </div>
            </div>

            {% if live_stream %}
            <a href="{{ url_for('live_studio') }}#stream-{{ live_stream.id }}" style="display:inline-block; margin-top:0.6rem; color:#f87171; font-weight:700;">🔴 Jetzt live: {{ live_stream.title }} – Stream ansehen</a>
            {% endif %}
            <h2 style="margin-top:0.6rem;">
                {{ u.display_name }}, {{ u.age }}
                {% if u.is_verified %}<span class="verified-check" title="Verifiziertes Profil">✓</span>{% endif %}
                <span style="font-size:0.95rem; color:var(--muted); font-weight:400;">(@{{ u.nickname }})</span>
            </h2>
            <p style="color:var(--muted); font-size:0.9rem;">
                📍 {{ u.city }} (PLZ {{ u.plz_prefix }}*) • 🎯 {{ u.looking_for }} •
                🤝 {{ friends_count }} Freunde • 👣 {{ followers_count }} Follower • 🔔 {{ subs_count }} Abonnenten
            </p>
            <p style="margin-top:0.6rem; white-space:pre-line;">{{ u.bio }}</p>

            <div class="badge-row" style="margin-top:0.75rem;">
                {% for tag in interests %}<a href="{{ url_for('discover', interest=tag) }}" class="badge">#{{ tag }}</a>{% endfor %}
            </div>

            <div class="profile-tabs">
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='about') }}" class="{{ 'active' if tab == 'about' else '' }}">📋 Über Mich</a>
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='wall') }}" class="{{ 'active' if tab == 'wall' else '' }}">📌 Pinnwand ({{ posts|length }})</a>
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='story') }}" class="{{ 'active' if tab == 'story' else '' }}">📖 Meine Geschichte</a>
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='photos') }}" class="{{ 'active' if tab == 'photos' else '' }}">📸 Meine Fotos ({{ photos|length }})</a>
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='videos') }}" class="{{ 'active' if tab == 'videos' else '' }}">🎬 {{ 'Unsere Videos' if is_label else 'Meine Videos' }}{% if not is_label %} ({{ videos|length + suite_videos|length }}){% endif %}</a>
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='sites') }}" class="{{ 'active' if tab == 'sites' else '' }}">🌐 Meine Seiten ({{ websites|length }})</a>
                {% if suite_artist or 'ARTIST' in (u.profile_badges or '') or 'Musiker' in (u.profile_badges or '') or u.is_page %}
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='music') }}" class="{{ 'active' if tab == 'music' else '' }}">🎵 {{ 'Unsere Musik' if is_label else 'Meine Musik-Releases' }}</a>
                {% endif %}
            </div>
            {% if is_own and (suite_artists|length > 1 or suite_channels|length > 1 or (u.is_page and (suite_artists or suite_channels))) %}
            <details style="margin-top:1rem;"><summary>Plattformprofile verbinden und auswählen</summary>
                {% if admin_link %}<p>Eine Admin-Verknüpfung bestimmt derzeit die angezeigten Plattformprofile. Deine Auswahl bleibt gespeichert.</p>{% endif %}
                {% for kind, choices, selected, title in [('music', suite_artists, owner_artist, 'SAL Music'), ('video', suite_channels, owner_channel, 'SAL Videos')] %}
                {% if choices|length > 1 or (u.is_page and choices) %}
                <form method="post" action="{{ url_for('select_suite_platform') }}" style="display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin:.6rem 0;">
                    <input type="hidden" name="csrf_token" value="{{ session.suite_profile_csrf }}"><input type="hidden" name="kind" value="{{ kind }}">
                    <label>{{ title }} <select name="profile_id" required><option value="0">Keine Verknüpfung</option>{% for item in choices %}<option value="{{ item.id }}" {% if selected and selected.id == item.id %}selected{% endif %}>{{ item.name if kind == 'music' else item.title }}</option>{% endfor %}</select></label>
                    <button class="btn btn-sm" type="submit">Speichern</button>
                </form>
                {% endif %}{% endfor %}
            </details>
            {% endif %}
            {% if suite_errors %}<p role="status" style="color:#fbbf24;">{{ suite_errors|join(' ') }}</p>{% endif %}
        </div>
    </div>

    {% if tab == 'about' %}
    <div class="card">
        <h3>📋 Über Mich – {{ u.display_name }}</h3>
        {% if u.is_page and u.bio %}<p style="white-space:pre-wrap; overflow-wrap:anywhere;">{{ u.bio }}</p>{% endif %}
        <div class="grid" style="margin-top:1rem;">
            <div style="background:var(--bg); padding:0.9rem; border-radius:10px; border:1px solid var(--border);">
                <div style="color:var(--muted); font-size:0.8rem;">Spitzname & URL</div>
                <div><strong>{{ u.display_name }}</strong> (<code>/@{{ u.nickname }}</code>)</div>
            </div>
            <div style="background:var(--bg); padding:0.9rem; border-radius:10px; border:1px solid var(--border);">
                <div style="color:var(--muted); font-size:0.8rem;">Geburtstag & Alter</div>
                <div>🎂 {{ u.birthday or 'Nicht angegeben' }} ({{ u.age }} Jahre)</div>
            </div>
            <div style="background:var(--bg); padding:0.9rem; border-radius:10px; border:1px solid var(--border);">
                <div style="color:var(--muted); font-size:0.8rem;">Wohnort</div>
                <div>📍 {{ u.city }} (PLZ {{ u.plz_prefix }}*)</div>
            </div>
            <div style="background:var(--bg); padding:0.9rem; border-radius:10px; border:1px solid var(--border);">
                <div style="color:var(--muted); font-size:0.8rem;">Beziehungsstatus & Suche</div>
                <div>💜 {{ u.relationship_status }} • {{ u.looking_for }}</div>
            </div>
            <div style="background:var(--bg); padding:0.9rem; border-radius:10px; border:1px solid var(--border); grid-column: 1 / -1;">
                <div style="color:var(--muted); font-size:0.8rem;">Hobbys & Alltag</div>
                <div>🎨 {{ u.hobbies or u.interests }}</div>
            </div>
        </div>
    </div>
    {% elif tab == 'wall' %}
        {% if is_own %}""" + POST_COMPOSER_MACRO + """{% endif %}
        """ + POST_LIST_MACRO + """
    {% elif tab == 'story' %}
    <div class="card">
        <h3>📖 Meine Geschichte</h3>
        <div style="margin-top:1rem; white-space:pre-line; background:var(--bg); padding:1.25rem; border-radius:10px; border:1px solid var(--border);">
            {{ u.my_story or 'Noch keine Geschichte eingetragen.' }}
        </div>
    </div>
    {% elif tab == 'photos' %}
    <div class="card">
        <h3>📸 Foto-Alben & Galerie</h3>
        <div class="badge-row" style="margin:0.8rem 0;">
            <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='photos') }}" class="badge {{ 'match' if not album_filter else '' }}">Alle Fotos</a>
            {% for alb in photo_albums %}
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='photos', album=alb.id) }}" class="badge {{ 'match' if album_filter == alb.id else '' }}">📁 {{ alb.title }}</a>
            {% endfor %}
        </div>
        {% if is_own %}
        <div class="grid" style="margin:1rem 0;">
            <form method="post" action="{{ url_for('create_album') }}" style="display:flex; gap:0.4rem;">
                <input type="hidden" name="album_type" value="image">
                <input type="text" name="title" placeholder="Neues Foto-Album..." required>
                <button type="submit">Anlegen</button>
            </form>
            <form method="post" action="{{ url_for('upload_media_multi') }}" enctype="multipart/form-data" style="display:flex; gap:0.4rem;">
                <input type="hidden" name="expected_type" value="image">
                <input type="file" name="media_files" accept="image/*" multiple required>
                <select name="album_id"><option value="">Kein Album</option>{% for alb in photo_albums %}<option value="{{ alb.id }}">{{ alb.title }}</option>{% endfor %}</select>
                <button type="submit">Hochladen</button>
            </form>
        </div>
        {% endif %}
        <div class="gallery-grid">
            {% for item in photos %}<a href="/static/uploads/{{ item.filename }}" target="_blank"><img src="/static/uploads/{{ item.filename }}"></a>{% else %}<p style="color:var(--muted);">Keine Fotos vorhanden.</p>{% endfor %}
        </div>
    </div>
    {% elif tab == 'videos' %}
    <div class="card suite-profile-content">
        <h3>🎬 {{ "Unsere Videos" if is_label else "Video-Alben & Clips" }}</h3>{% if is_label %}<div class="profile-tabs" style="display:flex;flex-wrap:wrap;margin:1rem 0;">
<a class="{{ 'active' if not artist_filter else '' }}" href="{{ url_for('profile_by_nick', nickname=u.nickname, tab=tab) }}">Alle anzeigen</a>
{% for artist in label_artists %}<a class="{{ 'active' if artist_filter == artist.id else '' }}" href="{{ url_for('profile_by_nick', nickname=u.nickname, tab=tab, artist=artist.id) }}">{{ artist.name }}</a>{% endfor %}</div>{% endif %}
        {% if suite_channel or is_label %}
        <h4 style="margin:1rem 0;">SAL Videos · {{ suite_label.name if is_label and suite_label else (suite_channel.title if suite_channel else u.display_name) }}</h4>
        <div class="gallery-grid" style="grid-template-columns:repeat(auto-fill,minmax(min(100%,220px),1fr));">
            {% for item in suite_videos %}
            <a href="{{ cfg.video_public_url }}/watch/{{ item.id }}" style="display:block;color:inherit;">
                {% if item.thumbnail %}<img src="{{ cfg.video_public_url }}/api/videos/{{ item.id }}/thumbnail" alt="" loading="lazy">{% else %}<div style="height:165px;display:grid;place-items:center;background:var(--bg);border-radius:8px;font-size:2rem;">▶</div>{% endif %}
                <strong>{{ item.title }}</strong>{% if is_label %}<br><small>{{ item.artist_name }}</small>{% endif %}
            </a>
            {% else %}<p style="color:var(--muted);">Keine öffentlichen SAL Videos vorhanden.</p>{% endfor %}
        </div>
        {% endif %}
        <div class="badge-row" style="margin:0.8rem 0;">
            <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='videos') }}" class="badge {{ 'match' if not album_filter else '' }}">Alle Videos</a>
            {% for alb in video_albums %}
                <a href="{{ url_for('profile_by_nick', nickname=u.nickname, tab='videos', album=alb.id) }}" class="badge {{ 'match' if album_filter == alb.id else '' }}">📁 {{ alb.title }}</a>
            {% endfor %}
        </div>
        {% if is_own %}
        <div class="grid" style="margin:1rem 0;">
            <form method="post" action="{{ url_for('create_album') }}" style="display:flex; gap:0.4rem;">
                <input type="hidden" name="album_type" value="video">
                <input type="text" name="title" placeholder="Neues Video-Album..." required>
                <button type="submit">Anlegen</button>
            </form>
            <form method="post" action="{{ url_for('upload_media_multi') }}" enctype="multipart/form-data" style="display:flex; gap:0.4rem;">
                <input type="hidden" name="expected_type" value="video">
                <input type="file" name="media_files" accept="video/*" multiple required>
                <select name="album_id"><option value="">Kein Album</option>{% for alb in video_albums %}<option value="{{ alb.id }}">{{ alb.title }}</option>{% endfor %}</select>
                <button type="submit">Hochladen</button>
            </form>
        </div>
        {% endif %}
        <div class="gallery-grid" style="grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));">
            {% for item in videos if not is_label or not artist_filter %}<video src="/static/uploads/{{ item.filename }}" controls style="height:200px;"></video>{% else %}<p style="color:var(--muted);">Keine Videos vorhanden.</p>{% endfor %}
        </div>
    </div>
    {% elif tab == 'sites' %}
    <div class="card">
        <h3>🌐 Meine Webseiten & Projekte</h3>
        {% if is_own %}
        <form method="post" action="{{ url_for('add_user_website') }}" style="display:flex; gap:0.5rem; margin:1rem 0;">
            <input type="text" name="url" placeholder="https://empathic-leon.de oder https://sos.s-sal.de" required>
            <button type="submit">🔍 Webseite hinzufügen</button>
        </form>
        {% endif %}
        <div class="grid">
            {% for site in websites %}
            <div class="card" style="background:var(--bg); margin:0;">
                {% if site.image %}<img src="{{ site.image }}" style="width:100%; height:140px; object-fit:cover; border-radius:8px; margin-bottom:0.6rem;">{% endif %}
                <h4><a href="{{ site.url }}" target="_blank">{{ site.title or site.url }}</a></h4>
                <p style="font-size:0.84rem; color:var(--muted); margin:0.4rem 0;">{{ site.description }}</p>
                <a href="{{ site.url }}" target="_blank" class="btn btn-sm">Besuchen</a>
            </div>
            {% else %}<p style="color:var(--muted);">Noch keine Webseiten hinterlegt.</p>{% endfor %}
        </div>
    </div>
    {% endif %}
    {% if tab == 'music' %}
    <div class="card suite-profile-content">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;">
            <h3>🎵 {{ "Unsere Musik" if is_label else "Meine Musik-Releases" }} · {{ u.display_name }}</h3>
            {% if not is_own and user %}
                <form method="post" action="{{ url_for('toggle_fan', page_id=u.id) }}">
                    <button type="submit" class="btn btn-sm">⭐ Fan werden ({{ Relation.query.filter_by(to_user_id=u.id, rel_type='fan').count() }} Fans)</button>
                </form>
            {% endif %}
        </div>

        {% if is_label %}<div class="profile-tabs" style="display:flex;flex-wrap:wrap;margin:1rem 0;">
<a class="{{ 'active' if not artist_filter else '' }}" href="{{ url_for('profile_by_nick', nickname=u.nickname, tab=tab) }}">Alle anzeigen</a>
{% for artist in label_artists %}<a class="{{ 'active' if artist_filter == artist.id else '' }}" href="{{ url_for('profile_by_nick', nickname=u.nickname, tab=tab, artist=artist.id) }}">{{ artist.name }}</a>{% endfor %}</div>{% endif %}
        {% if suite_artist or is_label %}
        <h4 style="margin:1.2rem 0 0.6rem;">SAL Music · {{ suite_label.name if is_label and suite_label else (suite_artist.name if suite_artist else u.display_name) }}</h4>
        {% for kind, heading in [('album','Alben'),('ep','EPs'),('single','Singles')] %}
        <h4 style="margin:1rem 0;">{{ heading }}</h4><div class="grid">
            {% for release in suite_releases if release.kind == kind %}
            <details class="card" style="background:var(--bg);margin:0;" data-release>
                <summary style="cursor:pointer;display:flex;gap:.75rem;align-items:center;">
                    {% if release.cover_id %}<img src="{{ cfg.music_public_url }}/tracks/{{ release.cover_id }}/cover" alt="" style="width:64px;height:64px;object-fit:cover;border-radius:8px;">{% else %}<span style="font-size:2rem;">♫</span>{% endif %}
                    <span><strong>{{ release.title }}</strong><br><small>{{ {'album':'Album', 'ep':'EP', 'single':'Single'}[release.kind] }} · {{ release.tracks|length }} Titel{% if is_label %} · {{ release.artist_name }}{% endif %}</small></span>
                </summary>
                {% for track in release.tracks %}
                <button type="button" class="btn btn-secondary btn-sm" style="display:block;width:100%;margin-top:.5rem;text-align:left;" data-music-track="{{ track.id }}" data-title="{{ track.title }}">▶ {{ track.title }}</button>
                {% endfor %}
            </details>
            {% else %}<p style="color:var(--muted);">Noch keine veröffentlichten SAL-Music-Releases vorhanden.</p>{% endfor %}
        </div>
        {% endfor %}
        <div id="suite-music-player" hidden style="position:fixed;z-index:1000;bottom:0;left:0;right:0;background:#111827;color:#fff;border-top:1px solid #475569;padding:.7rem 1rem;box-shadow:0 -4px 20px #0008;">
            <div style="max-width:900px;margin:auto;display:flex;align-items:center;gap:.75rem;flex-wrap:wrap;">
                <strong id="suite-music-title"></strong><audio id="suite-music-audio" controls preload="none" style="flex:1;min-width:220px;"></audio>
                <button type="button" class="btn btn-sm" id="suite-music-close" aria-label="Player schließen">✕</button>
                <span id="suite-music-error" role="status" style="color:#fca5a5;"></span>
            </div>
        </div>
        <script>
        (() => {
            const player = document.getElementById('suite-music-player'), audio = document.getElementById('suite-music-audio');
            const title = document.getElementById('suite-music-title'), error = document.getElementById('suite-music-error');
            let current = null;
            function play(button) {
                current = button; title.textContent = button.dataset.title; error.textContent = ''; player.hidden = false;
                audio.src = new URL({{ ('stream/public/' if is_label else 'stream/')|tojson }} + button.dataset.musicTrack, {{ (cfg.music_public_url.rstrip('/') + '/')|tojson }}).href;
                audio.play().catch(() => { error.textContent = 'Wiedergabe nicht möglich. Bitte erneut versuchen.'; });
            }
            document.querySelectorAll('[data-release] > summary').forEach(summary => summary.addEventListener('click', () => {
                if (!summary.parentElement.open) {
                    const first = summary.parentElement.querySelector('[data-music-track]');
                    if (first) play(first);
                }
            }));
            document.querySelectorAll('[data-music-track]').forEach(button => button.addEventListener('click', () => play(button)));
            audio.addEventListener('ended', () => {
                const buttons = Array.from(current.closest('[data-release]').querySelectorAll('[data-music-track]'));
                const next = buttons[buttons.indexOf(current) + 1]; if (next) play(next);
            });
            audio.addEventListener('error', () => { error.textContent = 'Der Titel konnte nicht geladen werden.'; });
            document.getElementById('suite-music-close').addEventListener('click', () => { audio.pause(); audio.removeAttribute('src'); audio.load(); player.hidden = true; });
        })();
        </script>
        {% endif %}

        <!-- STREAMING PLATTFORM LINKS -->
        <div class="badge-row" style="margin:1rem 0;">
            {% if u.spotify_url %}<a href="{{ u.spotify_url }}" target="_blank" class="btn" style="background:#1DB954;">🎧 Spotify</a>{% endif %}
            {% if u.soundcloud_url %}<a href="{{ u.soundcloud_url }}" target="_blank" class="btn" style="background:#ff5500;">☁️ SoundCloud</a>{% endif %}
            {% if u.apple_music_url %}<a href="{{ u.apple_music_url }}" target="_blank" class="btn" style="background:#fa243c;">🍎 Apple Music</a>{% endif %}
            {% if u.youtube_url %}<a href="{{ u.youtube_url }}" target="_blank" class="btn" style="background:#ff0000;">▶️ YouTube / Artist</a>{% endif %}
            {% if u.bandcamp_url %}<a href="{{ u.bandcamp_url }}" target="_blank" class="btn" style="background:#629aa9;">💿 Bandcamp</a>{% endif %}
        </div>

        {% if u.featured_embed %}
        <div style="margin:1rem 0; border-radius:12px; overflow:hidden;">
            <iframe src="{{ u.featured_embed }}" width="100%" height="160" frameborder="0" allow="encrypted-media"></iframe>
        </div>
        {% endif %}

        <!-- DIREKT EINGEBUNDENE SONGS (AUDIO PLAYER) -->
        <h4 style="margin:1.2rem 0 0.6rem;">🎶 Direkt anhören (Songs & Releases)</h4>
        <div class="grid">
            {% for tr in ArtistTrack.query.filter_by(user_id=u.id).order_by(ArtistTrack.id.desc()).all() if not is_label or not artist_filter %}
            <div class="card" style="background:var(--bg); margin:0; display:flex; flex-direction:column; gap:0.6rem;">
                <div style="display:flex; gap:0.75rem; align-items:center;">
                    {% if tr.cover_file %}
                        <img src="/static/uploads/{{ tr.cover_file }}" style="width:55px;height:55px;border-radius:8px;object-fit:cover;">
                    {% else %}
                        <div style="width:55px;height:55px;border-radius:8px;background:linear-gradient(135deg,#ec4899,#8b5cf6);display:flex;align-items:center;justify-content:center;font-size:1.4rem;">🎵</div>
                    {% endif %}
                    <div>
                        <strong>{{ tr.title }}</strong>
                        <div style="font-size:0.75rem; color:var(--muted);">{{ u.display_name }} • {{ tr.created_at }}</div>
                    </div>
                </div>
                {% if tr.audio_file %}
                    <audio src="/static/uploads/{{ tr.audio_file }}" controls style="width:100%; height:36px;"></audio>
                {% endif %}
                {% if tr.embed_url %}
                    <a href="{{ tr.embed_url }}" target="_blank" class="btn btn-secondary btn-sm">🔗 Extern öffnen</a>
                {% endif %}
                {% if is_own %}
                    <form method="post" action="{{ url_for('delete_artist_track', track_id=tr.id) }}">
                        <button type="submit" class="btn-danger btn-sm">Song entfernen</button>
                    </form>
                {% endif %}
            </div>
            {% else %}
            <p style="color:var(--muted);">Noch keine direkten Audio-Tracks hochgeladen.</p>
            {% endfor %}
        </div>

        {% if is_own %}
        <hr style="border-color:var(--border); margin:1.5rem 0;">
        <div class="grid">
            <form method="post" action="{{ url_for('save_artist_links') }}" style="background:var(--bg); padding:1rem; border-radius:10px;">
                <h4>🔗 Künstler-Profile verlinken</h4>
                <div class="form-group" style="margin-top:0.5rem;"><label>Spotify Artist URL</label><input name="spotify_url" value="{{ u.spotify_url or '' }}"></div>
                <div class="form-group"><label>SoundCloud URL</label><input name="soundcloud_url" value="{{ u.soundcloud_url or '' }}"></div>
                <div class="form-group"><label>Apple Music URL</label><input name="apple_music_url" value="{{ u.apple_music_url or '' }}"></div>
                <div class="form-group"><label>YouTube Channel URL</label><input name="youtube_url" value="{{ u.youtube_url or '' }}"></div>
                <div class="form-group"><label>Spotify/SoundCloud Embed-Iframe URL (optional)</label><input name="featured_embed" value="{{ u.featured_embed or '' }}" placeholder="https://open.spotify.com/embed/artist/..."></div>
                <button type="submit" class="btn-sm">Links speichern</button>
            </form>

            <form method="post" action="{{ url_for('upload_artist_track') }}" enctype="multipart/form-data" style="background:var(--bg); padding:1rem; border-radius:10px;">
                <h4>📤 Eigenen Song (MP3/WAV) direkt einbinden</h4>
                <div class="form-group" style="margin-top:0.5rem;"><label>Song-Titel *</label><input name="title" placeholder="z.B. Schüchternheit im Licht" required></div>
                <div class="form-group"><label>Audio-Datei (MP3, WAV, OGG)</label><input type="file" name="audio_file" accept="audio/*"></div>
                <div class="form-group"><label>Single-/Album-Cover (Bild)</label><input type="file" name="cover_file" accept="image/*"></div>
                <div class="form-group"><label>Oder externer Streaming-Link</label><input name="embed_url" placeholder="https://..."></div>
                <button type="submit" class="btn-sm">🎶 Song hochladen</button>
            </form>
        </div>
        {% endif %}
    </div>
    {% endif %}
    """

    return render_page(
        profile_html, u=u, is_own=is_own, tab=tab, interests=parse_list(u.interests),
        posts=posts, like_counts=likes, dislike_counts=dislikes,
        photo_albums=photo_albums, video_albums=video_albums,
        photos=photos, videos=videos, websites=websites,
        is_label=is_label, label_artists=label_artists, artist_filter=artist_filter,
        suite_artists=suite_artists, suite_channels=suite_channels, suite_artist=suite_artist, suite_label=suite_label,
        owner_artist=owner_artist, owner_channel=owner_channel, admin_link=admin_link,
        suite_channel=suite_channel, suite_videos=suite_videos, suite_releases=suite_releases, suite_errors=suite_errors,
        album_filter=album_filter, friends_count=friends_count,
        followers_count=followers_count, subs_count=subs_count,
        friend_status=friend_status, my_rels=my_rels, badges=badges, live_stream=live_stream
    )


# =========================================================
# FREUNDSCHAFTSANFRAGEN BESTÄTIGEN & GLOCKE
# =========================================================
@app.route("/relation/<int:target_id>/<rtype>", methods=["POST"])
def toggle_relation(target_id, rtype):
    u = current_user()
    if not u or u.id == target_id or rtype not in ("friend", "follow", "subscribe"):
        return redirect(url_for("login"))
    target = User.query.get_or_404(target_id)
    existing = Relation.query.filter_by(from_user_id=u.id, to_user_id=target_id, rel_type=rtype).first()
    if existing:
        db.session.delete(existing)
        db.session.commit()
    else:
        status = "pending" if rtype == "friend" else "accepted"
        rel = Relation(from_user_id=u.id, to_user_id=target_id, rel_type=rtype, status=status)
        db.session.add(rel)
        db.session.commit()
        if rtype == "friend":
            create_notification(
                target_id, "friend_request",
                f"🤝 {u.display_name} (@{u.nickname}) möchte mit dir befreundet sein.",
                link=url_for("profile_by_nick", nickname=u.nickname),
                actor_id=u.id, ref_id=rel.id
            )
            flash("Freundschaftsanfrage wurde gesendet!")
    return redirect(url_for("profile_by_nick", nickname=target.nickname))


@app.route("/friend-request/<int:rel_id>/<decision>", methods=["POST"])
def respond_friend_request(rel_id, decision):
    u = current_user()
    rel = Relation.query.get_or_404(rel_id)
    if not u or rel.to_user_id != u.id:
        return redirect(url_for("index"))
    sender = db.session.get(User, rel.from_user_id)
    if decision == "accept":
        rel.status = "accepted"
        db.session.commit()
        if sender:
            create_notification(
                sender.id, "friend_accept",
                f"🎉 {u.display_name} hat deine Freundschaftsanfrage bestätigt!",
                link=url_for("profile_by_nick", nickname=u.nickname), actor_id=u.id
            )
        flash("Freundschaftsanfrage angenommen!")
    else:
        db.session.delete(rel)
        db.session.commit()
        flash("Anfrage abgelehnt.")
    return redirect(request.referrer or url_for("discover"))


@app.route("/notifications/read")
def mark_notifications_read():
    u = current_user()
    if u:
        Notification.query.filter_by(user_id=u.id, is_read=False).update({"is_read": True})
        db.session.commit()
    return redirect(request.referrer or url_for("discover"))


# =========================================================
# PROFIL & PRIVATSPHÄRE BEARBEITEN (MIT SEITENMENÜ LINKS)
# =========================================================
@app.route("/settings", methods=["GET", "POST"])
def edit_profile():
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    section = request.args.get("section", "general")  # general | media | story | badges | privacy | password

    if request.method == "POST":
        sec = request.form.get("section", section)
        if sec == "media" and request.form.get("sync_image"):
            field = request.form.get("sync_image")
            source = request.form.get("sync_source", "auto")
            token = session.get("image_sync_csrf", "")
            if not user.is_page or field not in ("avatar", "cover") or source not in ("auto", "music", "video") or not token or not hmac.compare_digest(token, request.form.get("image_sync_csrf", "")):
                abort(403)
            changed = sync_page_images(user, (field,), source, overwrite=True)
            db.session.commit()
            flash("Bild synchronisiert." if changed else "Kein Bild verfügbar oder Plattform nicht erreichbar. Vorhandenes Bild bleibt erhalten.")
            return redirect(url_for("edit_profile", section="media"), code=303)
        if sec == "general" and user.is_page:
            token = session.get('image_sync_csrf', '')
            if not token or not hmac.compare_digest(token, request.form.get('image_sync_csrf', '')):
                abort(403)
            source = request.form.get('bio_source', 'auto')
            if source not in ('auto', 'music', 'video', 'own'):
                abort(400)
            pref = db.session.get(PageBioPreference, user.id)
            if not pref:
                pref = PageBioPreference(social_page_id=user.id)
                db.session.add(pref)
            pref.source = source
            if request.form.get('sync_bio'):
                db.session.flush()
                changed = sync_page_bio(user, overwrite=True)
                db.session.commit()
                flash('Über-mich-Text synchronisiert.' if changed else 'Kein Text verfügbar oder eigene Quelle gewählt. Vorhandener Text bleibt erhalten.')
                return redirect(url_for('edit_profile', section='general'), code=303)
        if sec == "general":
            new_nick = clean_nickname(request.form["nickname"].strip())
            if not User.query.filter(db.func.lower(User.nickname) == new_nick.lower(), User.id != user.id).first():
                user.nickname = new_nick
            user.display_name = request.form["display_name"].strip()
            user.age = int(request.form["age"])
            user.birthday = request.form.get("birthday", "").strip()
            user.city = request.form["city"].strip()
            user.plz_prefix = request.form["plz_prefix"].strip()[:2]
            user.relationship_status = request.form.get("relationship_status", "").strip()
            user.looking_for = request.form["looking_for"].strip()
            user.interests = request.form["interests"].strip()
            user.hobbies = request.form.get("hobbies", "").strip()
            user.bio = request.form["bio"].strip()
            if user.is_page:
                db.session.flush()
                sync_page_bio(user)
        elif sec == "media":
            av_file, av_type = save_upload(request.files.get("avatar"))
            if av_file and av_type == "image":
                user.avatar = av_file
            cov_file, cov_type = save_upload(request.files.get("cover"))
            if cov_file and cov_type == "image":
                user.cover = cov_file
        elif sec == "story":
            user.my_story = request.form.get("my_story", "").strip()
        elif sec == "badges":
            chosen = request.form.getlist("badges")[:3]
            user.profile_badges = ",".join(chosen)
        elif sec == "privacy":
            user.default_post_visibility = request.form.get("default_post_visibility", "public")
            user.privacy_profile = request.form.get("privacy_profile", "public")
            user.allow_messages = request.form.get("allow_messages", "everyone")
        elif sec == "password":
            new_pw = request.form.get("new_password", "").strip()
            if len(new_pw) >= 6:
                user.password_hash = generate_password_hash(new_pw)

        db.session.commit()
        flash("Deine Einstellungen wurden gespeichert!")
        return redirect(url_for("edit_profile", section=sec))

    if section == 'general' and user.is_page:
        session.setdefault('image_sync_csrf', secrets.token_urlsafe(32))
        if sync_page_bio(user):
            db.session.commit()
    if section == "media" and user.is_page:
        session.setdefault("image_sync_csrf", secrets.token_urlsafe(32))
        if sync_page_images(user):
            db.session.commit()
    my_badges = parse_list(user.profile_badges)
    return render_page("""
    <h2 style="margin-bottom:1rem;">⚙️ Meine Einstellungen & Privatsphäre</h2>
    <div class="split-layout">
        <div class="side-nav">
            <a href="{{ url_for('edit_profile', section='general') }}" class="{{ 'active' if section == 'general' else '' }}">👤 Basisdaten & Steckbrief</a>
            <a href="{{ url_for('edit_profile', section='media') }}" class="{{ 'active' if section == 'media' else '' }}">🖼️ Profil- & Titelbild</a>
            <a href="{{ url_for('edit_profile', section='story') }}" class="{{ 'active' if section == 'story' else '' }}">📖 Meine Geschichte</a>
            <a href="{{ url_for('edit_profile', section='badges') }}" class="{{ 'active' if section == 'badges' else '' }}">🏷️ Titelbild-Tags (max. 3)</a>
            <a href="{{ url_for('edit_profile', section='privacy') }}" class="{{ 'active' if section == 'privacy' else '' }}">🛡️ Privatsphäre</a>
            <a href="{{ url_for('edit_profile', section='password') }}" class="{{ 'active' if section == 'password' else '' }}">🔑 Passwort & Sicherheit</a>
        </div>

        <form method="post" enctype="multipart/form-data" class="card">
            <input type="hidden" name="section" value="{{ section }}">
            {% if section == 'general' %}
                <h3>👤 Basisdaten & Steckbrief</h3>
                <div class="grid" style="margin-top:1rem;">
                    <div class="form-group"><label>@Nickname (URL)</label><input name="nickname" value="{{ user.nickname }}" required></div>
                    <div class="form-group"><label>Angezeigter Spitzname</label><input name="display_name" value="{{ user.display_name }}" required></div>
                    <div class="form-group"><label>Alter</label><input type="number" name="age" value="{{ user.age }}" required></div>
                    <div class="form-group"><label>Geburtstag</label><input name="birthday" value="{{ user.birthday }}" placeholder="z.B. 14. Mai"></div>
                    <div class="form-group"><label>Stadt</label><input name="city" value="{{ user.city }}" required></div>
                    <div class="form-group"><label>PLZ (erste 2 Ziffern)</label><input name="plz_prefix" maxlength="2" value="{{ user.plz_prefix }}" required></div>
                    <div class="form-group"><label>Beziehungsstatus</label><input name="relationship_status" value="{{ user.relationship_status }}"></div>
                    <div class="form-group"><label>Was suchst du?</label><input name="looking_for" value="{{ user.looking_for }}"></div>
                </div>
                <div class="form-group"><label>Interessen-Tags (Komma-getrennt)</label><input name="interests" value="{{ user.interests }}"></div>
                <div class="form-group"><label>Hobbys</label><input name="hobbies" value="{{ user.hobbies }}"></div>
                <div class="form-group"><label>{{ 'Über mich' if user.is_page else 'Kurze Bio' }}</label><textarea name="bio" rows="8">{{ user.bio or '' }}</textarea></div>
                {% if user.is_page %}<input type="hidden" name="image_sync_csrf" value="{{ session.image_sync_csrf }}"><div class="form-group"><label>Quelle für Über mich</label><select name="bio_source">{% for value, label in [('auto','Automatisch (SAL Music bevorzugt)'),('music','SAL Music'),('video','SAL Videos'),('own','Eigener Text (keine automatische Übernahme)')] %}<option value="{{ value }}" {% if bio_source == value %}selected{% endif %}>{{ label }}</option>{% endfor %}</select><button type="submit" name="sync_bio" value="1" formnovalidate>↻ Text synchronisieren</button><p>Synchronisieren ersetzt den vorhandenen Text. Eigene Texte kannst du direkt bearbeiten und speichern.</p></div>{% endif %}
            {% elif section == 'media' %}
                <h3>🖼️ Profilbild & Titelbild hochladen</h3>
                {% if user.is_page %}<input type="hidden" name="image_sync_csrf" value="{{ session.image_sync_csrf }}"><div class="form-group"><label>Synchronisationsquelle</label><select name="sync_source"><option value="auto">Automatisch (SAL Music bevorzugt)</option><option value="music">SAL Music</option><option value="video">SAL Videos</option></select></div>{% endif %}
                <div class="form-group" style="margin-top:1rem;"><label>Neues Profilbild (Avatar)</label><input type="file" name="avatar" accept="image/*">{% if user.is_page %} <button type="submit" name="sync_image" value="avatar" formnovalidate>↻ Synchronisieren</button>{% endif %}</div>
                <div class="form-group"><label>Neues Titelbild (Banner)</label><input type="file" name="cover" accept="image/*">{% if user.is_page %} <button type="submit" name="sync_image" value="cover" formnovalidate>↻ Synchronisieren</button>{% endif %}</div>
            {% elif section == 'story' %}
                <h3>📖 Meine Geschichte</h3>
                <div class="form-group" style="margin-top:1rem;">
                    <textarea name="my_story" rows="10" placeholder="Erzähle deine persönliche Geschichte...">{{ user.my_story }}</textarea>
                </div>
            {% elif section == 'badges' %}
                <h3>🏷️ Titelbild-Tags auswählen (maximal 3)</h3>
                <p style="color:var(--muted); font-size:0.86rem; margin-bottom:1rem;">Diese Buttons werden unten rechts auf deinem Titelbild angezeigt.</p>
                <div class="badge-row">
                    {% for b in available_badges %}
                        <label style="display:flex; align-items:center; gap:0.4rem; background:var(--bg); padding:0.5rem 0.9rem; border-radius:8px; border:1px solid var(--border); cursor:pointer;">
                            <input type="checkbox" name="badges" value="{{ b }}" {% if b in my_badges %}checked{% endif %} style="width:auto;">
                            <span>{{ b }}</span>
                        </label>
                    {% endfor %}
                </div>
            {% elif section == 'privacy' %}
                <h3>🛡️ Privatsphäre-Einstellungen</h3>
                <div class="form-group" style="margin-top:1rem;">
                    <label>Standard-Sichtbarkeit für meine neuen Beiträge</label>
                    <select name="default_post_visibility">
                        <option value="public" {% if user.default_post_visibility == 'public' %}selected{% endif %}>🌍 Öffentlich (auch außerhalb der Plattform)</option>
                        <option value="platform" {% if user.default_post_visibility == 'platform' %}selected{% endif %}>👥 Auf der Plattform (nur Eingeloggte)</option>
                        <option value="friends" {% if user.default_post_visibility == 'friends' %}selected{% endif %}>🤝 Nur Freunde</option>
                        <option value="private" {% if user.default_post_visibility == 'private' %}selected{% endif %}>🔒 Nur für mich</option>
                    </select>
                </div>
                <div class="form-group">
                    <label>Wer darf mein Profil in der Suche sehen?</label>
                    <select name="privacy_profile">
                        <option value="public" {% if user.privacy_profile == 'public' %}selected{% endif %}>Jeder</option>
                        <option value="registered" {% if user.privacy_profile == 'registered' %}selected{% endif %}>Nur registrierte Mitglieder</option>
                        <option value="friends" {% if user.privacy_profile == 'friends' %}selected{% endif %}>Nur meine Freunde</option>
                    </select>
                </div>
                <div class="form-group">
                    <label>Wer darf mir Chat-Nachrichten senden?</label>
                    <select name="allow_messages">
                        <option value="everyone" {% if user.allow_messages == 'everyone' %}selected{% endif %}>Jeder auf der Plattform</option>
                        <option value="friends" {% if user.allow_messages == 'friends' %}selected{% endif %}>Nur bestätigte Freunde</option>
                    </select>
                </div>
            {% elif section == 'password' %}
                <h3>🔑 Neues Passwort setzen</h3>
                <div class="form-group" style="margin-top:1rem;"><label>Neues Passwort (mind. 6 Zeichen)</label><input type="password" name="new_password" required></div>
            {% endif %}
            <button type="submit" style="margin-top:1rem;">💾 Speichern</button>
        </form>
    </div>
    """, bio_source=(db.session.get(PageBioPreference, user.id).source if user.is_page and db.session.get(PageBioPreference, user.id) else 'auto'), section=section, available_badges=AVAILABLE_BADGES, my_badges=my_badges)


# =========================================================
# MODERATIONS-PANEL (GEMELDETE BEITRÄGE BEARBEITEN / LÖSCHEN / ABLEHNEN)
# =========================================================
@app.route("/moderation", methods=["GET", "POST"])
def moderation_panel():
    u = current_user()
    if not u or not (u.is_moderator or u.is_admin):
        return redirect(url_for("index"))

    if request.method == "POST":
        rep = PostReport.query.get_or_404(int(request.form["report_id"]))
        decision = request.form.get("decision")  # delete | edit | dismiss
        mod_reason = request.form.get("mod_reason", "").strip() or "Geprüft durch Moderation."

        if decision == "delete" and rep.post:
            create_notification(rep.post.user_id, "mod_decision", f"⚖️ Dein Beitrag wurde von der Moderation entfernt. Grund: {mod_reason}")
            create_notification(rep.reporter_id, "mod_decision", f"⚖️ Deine Meldung wurde geprüft: Beitrag gelöscht ({mod_reason}).")
            db.session.delete(rep.post)
            rep.status = "resolved"
        elif decision == "edit" and rep.post:
            rep.post.content = request.form.get("edited_content", rep.post.content)
            rep.status = "resolved"
            rep.mod_reason = mod_reason
            create_notification(rep.post.user_id, "mod_decision", f"⚖️ Dein Beitrag wurde moderativ angepasst. Hinweis: {mod_reason}")
            create_notification(rep.reporter_id, "mod_decision", f"⚖️ Deine Meldung wurde bearbeitet ({mod_reason}).")
        elif decision == "dismiss":
            rep.status = "dismissed"
            rep.mod_reason = mod_reason
            create_notification(rep.reporter_id, "mod_decision", f"⚖️ Deine Meldung wurde abgelehnt/beendet. Begründung: {mod_reason}")

        db.session.commit()
        flash("Moderations-Entscheidung gespeichert!")
        return redirect(url_for("moderation_panel"))

    reports = PostReport.query.order_by(PostReport.id.desc()).all()
    return render_page("""
    <h2 style="margin-bottom:1rem;">⚖️ Moderations-Zentrale – Gemeldete Beiträge</h2>
    {% for r in reports %}
    <div class="card">
        <div style="display:flex; justify-content:space-between;">
            <strong>Meldung #{{ r.id }} • Status: {{ r.status|upper }}</strong>
            <span style="font-size:0.8rem; color:var(--muted);">Gemeldet von @{{ r.reporter.nickname }} am {{ r.created_at }}</span>
        </div>
        <p style="color:#f472b6; margin:0.4rem 0;"><strong>Meldegrund:</strong> {{ r.reason }}</p>
        {% if r.post %}
            <div style="background:var(--bg); padding:0.8rem; border-radius:8px; margin:0.6rem 0;">
                <div style="font-size:0.78rem; color:var(--muted);">Autor: {{ r.post.user.display_name }} (@{{ r.post.user.nickname }})</div>
                <div>{{ r.post.content|safe }}</div>
            </div>
            {% if r.status == 'open' %}
            <form method="post" style="margin-top:0.8rem;">
                <input type="hidden" name="report_id" value="{{ r.id }}">
                <div class="form-group">
                    <label>Optional: Beitragstext überarbeiten</label>
                    <textarea name="edited_content" rows="2">{{ r.post.content }}</textarea>
                </div>
                <div class="form-group">
                    <label>Begründung für die Entscheidung (Pflichtfeld für Rückmeldung) *</label>
                    <input type="text" name="mod_reason" placeholder="z.B. Kein Verstoß erkennbar / Text entschärft / Verstoß gegen Regeln" required>
                </div>
                <div style="display:flex; gap:0.5rem; flex-wrap:wrap;">
                    <button type="submit" name="decision" value="dismiss" class="btn-secondary">✓ Freigeben / Meldung ablehnen</button>
                    <button type="submit" name="decision" value="edit" class="btn">✏️ Überarbeiteten Beitrag speichern</button>
                    <button type="submit" name="decision" value="delete" class="btn-danger">🗑️ Beitrag komplett löschen</button>
                </div>
            </form>
            {% endif %}
        {% else %}
            <p style="color:var(--muted);">Beitrag wurde bereits gelöscht.</p>
        {% endif %}
    </div>
    {% else %}
    <div class="card"><p style="color:var(--muted);">Aktuell liegen keine gemeldeten Beiträge vor.</p></div>
    {% endfor %}
    """, reports=reports)


# =========================================================
# CHAT & GRUPPEN-CHAT API (INKL. FOTOS, VIDEOS & VOICE)
# =========================================================
def serialize_message(m, viewer_id):
    av = f"/static/uploads/{m.sender.avatar}" if m.sender and m.sender.avatar else f"https://ui-avatars.com/api/?background=ec4899&color=fff&name={m.sender.display_name if m.sender else 'U'}"
    status_icon = "✓"
    if getattr(m, "is_seen", False):
        status_icon = "👀"
    elif getattr(m, "is_delivered", False):
        status_icon = "✓✓"
    return {
        "id": m.id,
        "content": m.content,
        "media_file": m.media_file,
        "media_type": m.media_type,
        "time": m.created_at,
        "mine": (m.sender_id == viewer_id),
        "sender_name": m.sender.display_name if m.sender else "User",
        "avatar": av,
        "status": status_icon
    }


@app.route("/api/chat/<int:other_id>", methods=["GET", "POST"])
def api_chat(other_id):
    u = current_user()
    if not u:
        return jsonify({"error": "unauthenticated"}), 401
    if request.method == "POST":
        txt = (request.form.get("content") or "").strip()
        fname, mtype = save_upload(request.files.get("media"))
        if txt or fname:
            db.session.add(Message(sender_id=u.id, receiver_id=other_id, content=txt, media_file=fname, media_type=mtype))
            db.session.commit()
        return jsonify({"ok": True})

    msgs = Message.query.filter(
        Message.group_id.is_(None),
        ((Message.sender_id == u.id) & (Message.receiver_id == other_id)) |
        ((Message.sender_id == other_id) & (Message.receiver_id == u.id))
    ).order_by(Message.id.desc()).limit(60).all()
    return jsonify({"messages": [serialize_message(m, u.id) for m in reversed(msgs)]})


@app.route("/api/chat/<int:other_id>/read", methods=["POST"])
def mark_chat_read(other_id):
    u = current_user()
    if not u:
        return jsonify({"error": "unauthenticated"}), 401
    data = request.get_json(silent=True) or {}
    last_id = data.get("last_id")
    if not isinstance(last_id, int) or isinstance(last_id, bool) or last_id < 1:
        return jsonify({"error": "invalid_last_id"}), 400
    Message.query.filter(
        Message.receiver_id == u.id, Message.sender_id == other_id,
        Message.group_id.is_(None), Message.id <= last_id, Message.is_read.is_(False)
    ).update({"is_read": True}, synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/api/group-chat/<int:group_id>", methods=["GET", "POST"])
def api_group_chat(group_id):
    u = current_user()
    if not u:
        return jsonify({"error": "unauthenticated"}), 401
    if request.method == "POST":
        txt = (request.form.get("content") or "").strip()
        fname, mtype = save_upload(request.files.get("media"))
        if txt or fname:
            db.session.add(Message(sender_id=u.id, group_id=group_id, content=txt, media_file=fname, media_type=mtype))
            db.session.commit()
        return jsonify({"ok": True})

    msgs = Message.query.filter_by(group_id=group_id).order_by(Message.id.asc()).limit(80).all()
    return jsonify({"messages": [serialize_message(m, u.id) for m in msgs]})


@app.route("/chat-group/create", methods=["POST"])
def create_chat_group():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    name = request.form.get("name", "").strip()
    if name:
        grp = ChatGroup(name=name, creator_id=u.id)
        db.session.add(grp)
        db.session.commit()
        flash(f"Gruppen-Chat '{name}' wurde erstellt!")
    return redirect(request.referrer or url_for("discover"))


# =========================================================
# ALBEN, GALERIE, WEBSEITEN, IMPRESSUM & KONTAKT
# =========================================================
@app.route("/album/create", methods=["POST"])
def create_album():
    u = current_user()
    if u and request.form.get("title"):
        atype = request.form.get("album_type", "image")
        db.session.add(Album(user_id=u.id, title=request.form["title"].strip(), album_type=atype))
        db.session.commit()
        return redirect(url_for("profile_by_nick", nickname=u.nickname, tab="photos" if atype == "image" else "videos"))
    return redirect(url_for("index"))


@app.route("/media/upload-multi", methods=["POST"])
def upload_media_multi():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    album_id = request.form.get("album_id", type=int)
    expected = request.form.get("expected_type", "image")
    for f in request.files.getlist("media_files"):
        fname, mtype = save_upload(f)
        if fname:
            db.session.add(MediaItem(user_id=u.id, album_id=album_id, filename=fname, media_type=mtype))
    db.session.commit()
    return redirect(url_for("profile_by_nick", nickname=u.nickname, tab="photos" if expected == "image" else "videos"))


@app.route("/websites/add", methods=["POST"])
def add_user_website():
    u = current_user()
    if u and request.form.get("url"):
        f_url, title, desc, img = fetch_url_metadata(request.form["url"].strip())
        db.session.add(UserWebsite(user_id=u.id, url=f_url, title=title, description=desc, image=img))
        db.session.commit()
        return redirect(url_for("profile_by_nick", nickname=u.nickname, tab="sites"))
    return redirect(url_for("index"))


@app.route("/impressum")
def impressum():
    return render_page("""
    <div class="card" style="max-width:740px; margin:0 auto;">
        <h2>Impressum</h2>
        <div style="margin-top:1rem;">{{ cfg.impressum_html|safe }}</div>
        {% if cfg.donation_shop_url %}
        <div style="margin-top:1.5rem; padding:1rem; background:var(--bg); border-radius:10px; border:1px solid var(--border); text-align:center;">
            <p style="margin-bottom:0.5rem;">Du möchtest den Betrieb und die Weiterentwicklung unterstützen?</p>
            <a href="{{ cfg.donation_shop_url }}" target="_blank" class="btn">{{ cfg.donation_shop_text }}</a>
        </div>
        {% endif %}
    </div>
    """)


@app.route("/kontakt", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        ok, info = send_system_email(
            f"[SAL Social] {request.form['subject']}",
            f"Von: {request.form['name']} ({request.form['email']})\n\n{request.form['message']}",
            reply_to=request.form["email"]
        )
        flash(info)
        return redirect(url_for("contact"))
    return render_page("""
    <div class="card" style="max-width:600px; margin:0 auto;">
        <h2>✉️ Kontakt aufnehmen</h2>
        <form method="post" style="margin-top:1rem;">
            <div class="form-group"><label>Name *</label><input name="name" required></div>
            <div class="form-group"><label>E-Mail *</label><input type="email" name="email" required></div>
            <div class="form-group"><label>Betreff *</label><input name="subject" required></div>
            <div class="form-group"><label>Nachricht *</label><textarea name="message" rows="5" required></textarea></div>
            <button type="submit" style="width:100%;">Absenden</button>
        </form>
    </div>
    """)


# =========================================================
# LOGIN, REGISTRIERUNG & AUTHENTIK SSO
# =========================================================
@app.route("/internal/social-profile/<int:agency_user_id>", methods=["GET"])
def internal_social_profile(agency_user_id):
    expected_keys = [
        os.environ.get("SAL_CHAT_SOCIAL_KEY", "").strip(),
        os.environ.get("SAL_MUSIC_API_KEY", "").strip(),
    ]
    supplied = request.headers.get("Authorization", "")
    if not supplied.startswith("Bearer "):
        return jsonify({"error": "unauthorized"}), 401
    token = supplied[7:].strip()
    if not any(k and hmac.compare_digest(k, token) for k in expected_keys):
        return jsonify({"error": "unauthorized"}), 401
    link = db.session.get(SuiteAccountLink, agency_user_id)
    if not link:
        return jsonify({"pages": [], "user": None})
    owner = db.session.get(User, link.social_user_id)
    pages_out = []
    if owner:
        if hasattr(User, "owner_id") and hasattr(User, "is_page"):
            owned_pages = User.query.filter_by(owner_id=owner.id, is_page=True).all()
        else:
            owned_pages = []
        for pg in owned_pages:
            pages_out.append({
                "id": pg.id,
                "name": pg.display_name or pg.nickname,
                "handle": pg.nickname,
                "is_label": is_label_page(pg),
                "avatar": pg.avatar or "",
                "cover": pg.cover or "",
            })
    return jsonify({
        "user": {"id": owner.id, "name": owner.display_name or owner.nickname, "handle": owner.nickname} if owner else None,
        "pages": pages_out,
    })


def _check_sso_social_bearer():
    expected_keys = [
        os.environ.get("SAL_SUITE_SSO_SECRET", "").strip(),
        os.environ.get("SAL_SESSION_SECRET", "").strip(),
        os.environ.get("SECRET_SALT", "").strip(),
        os.environ.get("SAL_CHAT_SOCIAL_KEY", "").strip(),
        os.environ.get("SAL_MUSIC_API_KEY", "").strip(),
    ]
    supplied = request.headers.get("Authorization", "")
    if not supplied.startswith("Bearer "):
        return False
    token = supplied[7:].strip()
    return any(k and hmac.compare_digest(k, token) for k in expected_keys)


@app.route("/internal/sso/user-fanpages/<int:agency_user_id>", methods=["GET"])
def internal_sso_user_fanpages(agency_user_id):
    if not _check_sso_social_bearer():
        return jsonify({"error": "unauthorized"}), 401
    link = db.session.get(SuiteAccountLink, agency_user_id)
    if not link:
        return jsonify({"account_linked": False, "pages": []})
    owner = db.session.get(User, link.social_user_id)
    pages_out = []
    if owner and hasattr(User, "owner_id") and hasattr(User, "is_page"):
        pages = User.query.filter_by(owner_id=owner.id, is_page=True).order_by(User.id).all()
        page_ids = [pg.id for pg in pages]
        selections = {
            item.social_user_id: item
            for item in SuiteProfileSelection.query.filter(SuiteProfileSelection.social_user_id.in_(page_ids)).all()
        } if page_ids else {}
        music_links = {
            item.social_page_id: item
            for item in PageMusicLink.query.filter(PageMusicLink.social_page_id.in_(page_ids)).all()
        } if page_ids else {}
        label_links = {
            item.social_page_id: item
            for item in PageMusicLabelLink.query.filter(PageMusicLabelLink.social_page_id.in_(page_ids)).all()
        } if page_ids else {}
        video_links = {
            item.social_page_id: item
            for item in PageVideoLink.query.filter(PageVideoLink.social_page_id.in_(page_ids)).all()
        } if page_ids else {}
        for pg in pages:
            m_aid = music_links[pg.id].music_artist_id if pg.id in music_links else (
                selections[pg.id].music_artist_id if pg.id in selections else None
            )
            m_lid = label_links[pg.id].music_label_id if pg.id in label_links else None
            v_cid = video_links[pg.id].video_channel_id if pg.id in video_links else (
                selections[pg.id].video_channel_id if pg.id in selections else None
            )
            pages_out.append({
                "id": pg.id,
                "name": pg.display_name or pg.nickname,
                "handle": pg.nickname or "",
                "bio": pg.bio or "",
                "my_story": getattr(pg, "my_story", "") or "",
                "city": pg.city or "",
                "music_artist_id": m_aid,
                "music_label_id": m_lid,
                "video_channel_id": v_cid,
            })
    return jsonify({"account_linked": True, "pages": pages_out})


@app.route("/internal/sso/fanpages/<int:page_id>", methods=["POST"])
def internal_sso_update_fanpage(page_id):
    if not _check_sso_social_bearer():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    agency_uid = int(data.get("agency_user_id") or 0)
    is_admin = bool(data.get("is_admin"))
    pg = db.session.get(User, page_id)
    if not pg or not getattr(pg, "is_page", False):
        return jsonify({"error": "not_found"}), 404
    if not is_admin:
        link = db.session.get(SuiteAccountLink, agency_uid)
        if not link or int(getattr(pg, "owner_id", 0) or 0) != int(link.social_user_id):
            return jsonify({"error": "forbidden"}), 403
    name = str(data.get("name") or "").strip()[:100]
    if name:
        pg.display_name = name
    social_links = str(data.get("social_links") or "").strip()[:2000]
    if "bio" in data:
        bio_val = str(data.get("bio") or "").strip()[:4000]
        if social_links and social_links not in bio_val:
            bio_val = (bio_val + ("\n\n" if bio_val else "") + "Social Media & Links:\n" + social_links)[:4000]
        pg.bio = bio_val
    if "my_story" in data and hasattr(pg, "my_story"):
        pg.my_story = str(data.get("my_story") or "").strip()[:8000]
    if "city" in data:
        pg.city = str(data.get("city") or "").strip()[:100]
    expected = (os.environ.get("SAL_SUITE_SSO_SECRET") or os.environ.get("SAL_SESSION_SECRET") or os.environ.get("SECRET_SALT") or "").strip()
    for field_key, attr in (("avatar_url", "avatar"), ("cover_url", "cover")):
        img_url = str(data.get(field_key) or "").strip()
        if img_url.startswith(("http://", "https://")) and hasattr(pg, attr):
            try:
                r = requests.get(img_url, headers={"Authorization": f"Bearer {expected}"} if expected else {}, timeout=6, verify=False)
                if r.status_code == 200 and r.content and len(r.content) <= 4 * 1024 * 1024:
                    ext = os.path.splitext(urlsplit(img_url).path)[1].lower()
                    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                        fname = f"sso_page_{attr}_{pg.id}_{secrets.token_hex(8)}{ext}"
                        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
                        with open(os.path.join(app.config["UPLOAD_FOLDER"], fname), "wb") as f:
                            f.write(r.content)
                        setattr(pg, attr, fname)
            except Exception:
                pass
    db.session.commit()
    return jsonify({"ok": True})


_SAL_SSO_POLICY_CACHE = {"ts": 0.0, "enforced": False, "allow_fallback": True}


def _get_sso_policy():
    import time as _time, json as _json, urllib.request as _ureq
    now = _time.time()
    if now - float(_SAL_SSO_POLICY_CACHE["ts"]) < 5.0:
        return bool(_SAL_SSO_POLICY_CACHE["enforced"]), bool(_SAL_SSO_POLICY_CACHE["allow_fallback"])
    base = (os.environ.get("SAL_BACKEND_INTERNAL_URL") or "http://sal-backend:8000").strip().rstrip("/")
    enforced, allow_fallback = False, True
    try:
        with _ureq.urlopen(f"{base}/internal/backend/policy", timeout=1.5) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
        pol = (data or {}).get("sso_policy") or {}
        enforced = bool(pol.get("enforce_all")) or bool((pol.get("platforms") or {}).get("social"))
        allow_fallback = bool(pol.get("allow_local_admin_fallback", True))
    except Exception:
        pass
    _SAL_SSO_POLICY_CACHE.update({"ts": now, "enforced": enforced, "allow_fallback": allow_fallback})
    return enforced, allow_fallback


@app.route("/login", methods=["GET", "POST"])
def login():
    sso_enforced, allow_fallback = _get_sso_policy()
    suite_avail = bool(os.environ.get("SAL_SUITE_SSO_SECRET"))
    if request.method == "GET" and sso_enforced and suite_avail:
        if not allow_fallback or request.args.get("local_admin") != "1":
            return redirect(url_for("suite_login"), code=303)
    if request.method == "POST":
        if sso_enforced and not allow_fallback:
            flash("Anmeldung nur über SAL Login (SSO) erlaubt.")
            return redirect(url_for("suite_login") if suite_avail else url_for("login"), code=303)
        ident = request.form["username"].strip().lstrip("@").lower()
        pw = request.form["password"]
        u = User.query.filter((db.func.lower(User.username) == ident) | (db.func.lower(User.nickname) == ident)).first()
        if u and check_password_hash(u.password_hash, pw):
            if sso_enforced and allow_fallback and not bool(getattr(u, "is_admin", False)):
                flash("Anmeldung nur über SAL Login (SSO) erlaubt.")
            elif (getattr(u, "status", None) or "active") != "active":
                flash("Dieses Konto ist deaktiviert oder gesperrt.")
            else:
                session["user_id"] = u.id
                return redirect(url_for("profile_by_nick", nickname=u.nickname))
        else:
            flash("Ungültiger Login oder Passwort.")

    return render_page("""
    <div class="card" style="max-width:460px; margin:0 auto;">
        <h2 style="margin-bottom:1rem;">Login</h2>
        {% if cfg.sso_enabled == '1' %}
            <a href="{{ url_for('sso_login') }}" class="btn" style="width:100%; margin-bottom:1.2rem; background:linear-gradient(90deg, #2563eb, #7c3aed);">
                🔐 {{ cfg.sso_button_text }}
            </a>
        {% endif %}
        {% if suite_login_available %}<a href="{{ url_for('suite_login') }}" class="btn" style="display:block;width:100%;margin-bottom:1.2rem;">🔐 Mit SAL Login (SSO) anmelden</a>{% endif %}
        {% if not sso_enforced or allow_fallback %}
        <form method="post">
            <div class="form-group"><label>Account-Name oder @Nickname</label><input name="username" required></div>
            <div class="form-group"><label>Passwort</label><input type="password" name="password" required></div>
            <button type="submit" style="width:100%;">Einloggen</button>
        </form>
        {% endif %}
    </div>
    """, suite_login_available=suite_avail, sso_enforced=sso_enforced, allow_fallback=allow_fallback)


@app.route('/suite/login')
def suite_login():
    if not os.environ.get('SAL_SUITE_SSO_SECRET'):
        abort(503)
    state = secrets.token_urlsafe(32)
    session['suite_sso_state'] = state
    params = {'state': state}
    if request.headers.get('x-sal-direct-alias') == 'social' and request.host:
        params['alias'] = request.host.split(':', 1)[0].lower()
    _sso_base = (os.environ.get('SAL_SSO_URL') or '').strip().rstrip('/')
    if _sso_base.endswith('/sso'):
        _sso_base = _sso_base[:-4]
    if not _sso_base.startswith(('http://', 'https://')):
        _raw_pub = os.environ.get('SAL_SUITE_URL', 'https://sal-sys.de').rstrip('/')
        _pu = urlsplit(_raw_pub)
        _ph = (_pu.hostname or '').lower()
        for _pr in ('www.', 'agency.', 'sso.'):
            if _ph.startswith(_pr):
                _ph = _ph[len(_pr):]
                break
        _sso_base = f"{_pu.scheme or 'https'}://sso.{_ph}" + (f":{_pu.port}" if _pu.port else "") if (_ph and '.' in _ph) else _raw_pub
    return redirect(_sso_base + '/agency/social-login?' + urlencode(params), code=303)


@app.route('/suite/callback')
def suite_callback():
    state = session.pop('suite_sso_state', None)
    try:
        claims = jwt.decode(request.args.get('token', ''), os.environ['SAL_SUITE_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-social', options={'require':['exp','iat','sub','state']})
        if not state or not secrets.compare_digest(state, claims['state']):
            raise ValueError('state')
        suite_id = int(claims['sub'])
        if suite_id < 1:
            raise ValueError('id')
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        abort(403)
    link = db.session.get(SuiteAccountLink, suite_id)
    if link:
        user = db.session.get(User, link.social_user_id)
        if not user:
            abort(409)
    else:
        base = clean_nickname(str(claims.get('name', 'suite')))[:45] + '-suite-' + str(suite_id)
        name, number = base, 1
        while User.query.filter((db.func.lower(User.username) == name.lower()) | (db.func.lower(User.nickname) == name.lower())).first():
            number += 1
            name = base + '-' + str(number)
        user = User(username=name, nickname=name, password_hash=generate_password_hash(secrets.token_urlsafe(48)), display_name=str(claims.get('name', 'SAL Suite'))[:100])
        db.session.add(user)
        db.session.flush()
        db.session.add(SuiteAccountLink(suite_user_id=suite_id, social_user_id=user.id))
        db.session.commit()
    if (claims.get('role') in ('admin', 'developer') or claims.get('social_admin') is True) and not user.is_admin:
        user.is_admin = True
        user.is_moderator = True
        db.session.commit()
    session.clear()
    session['user_id'] = user.id
    return redirect(url_for('profile_by_nick', nickname=user.nickname), code=303)


def require_agency_admin():
    try:
        token = request.headers.get('Authorization', '').removeprefix('Bearer ')
        claims = jwt.decode(token, os.environ['SAL_SUITE_SSO_SECRET'], algorithms=['HS256'],
                            issuer='sal-agency', audience='sal-social-admin',
                            options={'require': ['exp', 'sub']})
        actor_id = int(claims['sub'])
        if actor_id < 1:
            raise ValueError('Ungültiger Administrator.')
        return actor_id
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        abort(403)


def require_agency_fanpage_admin():
    try:
        token = request.headers.get('Authorization', '').removeprefix('Bearer ')
        claims = jwt.decode(token, os.environ['SAL_SUITE_SSO_SECRET'], algorithms=['HS256'],
                            issuer='sal-agency', audience='sal-social-admin',
                            options={'require': ['exp', 'sub']})
        if claims.get('fanpage_admin') is not True or int(claims['sub']) < 1:
            raise ValueError('Ungültiger Administrator.')
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        abort(403)


@app.get('/internal/agency/overview')
def agency_social_overview():
    require_agency_admin()
    all_rows = User.query.order_by(User.id.asc()).all()
    owner_names = {u.id: (u.display_name or u.nickname or u.username) for u in all_rows}
    links = {link.social_page_id: link.music_artist_id for link in PageMusicLink.query.all()}
    users = []
    fanpages = []
    for u in all_rows:
        is_page = bool(getattr(u, 'is_page', False))
        st = (getattr(u, 'status', None) or 'active')
        if is_page:
            owner_id = getattr(u, 'owner_id', None)
            fanpages.append({
                'id': u.id,
                'username': u.username,
                'nickname': u.nickname,
                'display_name': u.display_name,
                'page_category': getattr(u, 'page_category', '') or '',
                'bio': u.bio or '',
                'status': st,
                'is_verified': bool(u.is_verified),
                'profile_badges': u.profile_badges or '',
                'owner_id': owner_id,
                'owner_name': owner_names.get(owner_id, '') if owner_id else '',
                'music_artist_id': links.get(u.id),
                'created_at': u.created_at or '',
            })
        else:
            users.append({
                'id': u.id,
                'username': u.username,
                'nickname': u.nickname,
                'display_name': u.display_name,
                'status': st,
                'is_admin': bool(u.is_admin),
                'is_moderator': bool(u.is_moderator),
                'is_verified': bool(u.is_verified),
                'profile_badges': u.profile_badges or '',
                'created_at': u.created_at or '',
            })
    settings = {
        'site_title': get_setting('site_title'),
        'site_description': get_setting('site_description'),
        'seo_title': get_setting('og_title') or get_setting('site_title'),
        'seo_description': get_setting('og_description') or get_setting('site_description'),
        'social_title': get_setting('site_logo_text'),
        'social_description': get_setting('meta_keywords'),
    }
    response = jsonify(users=users, fanpages=fanpages, settings=settings)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/internal/agency/users/<int:user_id>')
def agency_social_update_user(user_id):
    actor_id = require_agency_admin()
    target = db.session.get(User, user_id)
    if not target or bool(getattr(target, 'is_page', False)):
        return jsonify(error='Benutzer nicht gefunden.'), 404
    actor_link = db.session.get(SuiteAccountLink, actor_id)
    is_self = bool(actor_link and actor_link.social_user_id == user_id)
    action = (request.form.get('action') or 'save').strip()
    if action == 'delete':
        if is_self:
            return jsonify(error='Das eigene Konto kann nicht gelöscht werden.'), 422
        SuiteAccountLink.query.filter_by(social_user_id=user_id).delete()
        SuiteProfileSelection.query.filter_by(social_user_id=user_id).delete()
        if hasattr(User, 'owner_id'):
            for owned_page in User.query.filter_by(owner_id=user_id, is_page=True).all():
                owned_page.owner_id = None
        db.session.delete(target)
        db.session.commit()
        return jsonify(ok=True, deleted=True)
    status = (request.form.get('status') or getattr(target, 'status', None) or 'active').strip()
    if status not in ('active', 'inactive', 'blocked'):
        return jsonify(error='Ungültiger Status.'), 422
    if is_self and status != 'active':
        return jsonify(error='Das eigene Konto kann nicht deaktiviert werden.'), 422
    if action == 'status':
        target.status = status
        db.session.commit()
        return jsonify(ok=True, status=status)
    username = (request.form.get('username') or target.username).strip().lower()[:80]
    nickname = clean_nickname((request.form.get('nickname') or target.nickname).strip())[:80]
    display_name = (request.form.get('display_name') or target.display_name).strip()[:100]
    password = request.form.get('password') or ''
    if password and not (12 <= len(password) <= 200):
        return jsonify(error='Das Passwort muss zwischen 12 und 200 Zeichen lang sein.'), 422
    if username != target.username and User.query.filter(db.func.lower(User.username) == username, User.id != user_id).first():
        return jsonify(error='Benutzername ist bereits vergeben.'), 409
    if nickname.lower() != target.nickname.lower() and User.query.filter(db.func.lower(User.nickname) == nickname.lower(), User.id != user_id).first():
        return jsonify(error='Nickname ist bereits vergeben.'), 409
    target.username = username
    target.nickname = nickname
    target.display_name = display_name or target.display_name
    target.status = status
    if 'profile_badges' in request.form:
        target.profile_badges = request.form.get('profile_badges', '').strip()[:200]
    if 'flags_present' in request.form or 'is_verified' in request.form:
        target.is_verified = (request.form.get('is_verified') in ('1', 'true', 'on'))
    if 'flags_present' in request.form or 'is_moderator' in request.form:
        target.is_moderator = (request.form.get('is_moderator') in ('1', 'true', 'on'))
    if 'flags_present' in request.form or 'is_admin' in request.form:
        new_admin = (request.form.get('is_admin') in ('1', 'true', 'on'))
        if not is_self or new_admin:
            target.is_admin = new_admin
    if password:
        target.password_hash = generate_password_hash(password)
    db.session.commit()
    return jsonify(ok=True)


@app.post('/internal/agency/fanpages/<int:page_id>')
def agency_social_update_fanpage(page_id):
    require_agency_admin()
    page = db.session.get(User, page_id)
    if not page or not bool(getattr(page, 'is_page', False)):
        return jsonify(error='Fanpage nicht gefunden.'), 404
    action = (request.form.get('action') or 'save').strip()
    if action == 'delete':
        PageMusicLink.query.filter_by(social_page_id=page_id).delete()
        if 'PageVideoLink' in globals():
            PageVideoLink.query.filter_by(social_page_id=page_id).delete()
        if 'PageMusicLabelLink' in globals():
            PageMusicLabelLink.query.filter_by(social_page_id=page_id).delete()
        db.session.delete(page)
        db.session.commit()
        return jsonify(ok=True, deleted=True)
    status = (request.form.get('status') or getattr(page, 'status', None) or 'active').strip()
    if status not in ('active', 'inactive', 'blocked'):
        return jsonify(error='Ungültiger Status.'), 422
    if action == 'status':
        page.status = status
        db.session.commit()
        return jsonify(ok=True, status=status)
    nickname = clean_nickname((request.form.get('nickname') or page.nickname).strip())[:80]
    display_name = (request.form.get('display_name') or page.display_name).strip()[:100]
    if nickname.lower() != page.nickname.lower() and User.query.filter(db.func.lower(User.nickname) == nickname.lower(), User.id != page_id).first():
        return jsonify(error='Fanpage-Nickname ist bereits vergeben.'), 409
    page.nickname = nickname
    page.display_name = display_name or page.display_name
    if hasattr(page, 'page_category') and 'page_category' in request.form:
        page.page_category = request.form.get('page_category', '').strip()[:100]
    if 'bio' in request.form:
        page.bio = request.form.get('bio', '').strip()[:4000]
    if 'profile_badges' in request.form:
        page.profile_badges = request.form.get('profile_badges', '').strip()[:200]
    if 'flags_present' in request.form or 'is_verified' in request.form:
        page.is_verified = (request.form.get('is_verified') in ('1', 'true', 'on'))
    page.status = status
    db.session.commit()
    return jsonify(ok=True)


@app.post('/internal/agency/demo/reset')
def agency_social_demo_reset():
    require_agency_admin()
    payload = request.get_json(silent=True) or {}
    demo_admin_user = str(payload.get('demo_admin_username') or 'demo-admin').strip().lower()
    demo_admin_pass = str(payload.get('demo_admin_password') or 'DemoAdmin2026!')
    demo_user_name = str(payload.get('demo_user_username') or 'demo-user').strip().lower()
    demo_user_pass = str(payload.get('demo_user_password') or 'DemoUser2026!')
    accounts = payload.get('accounts') or []
    preserve_usernames = {str(u).strip().lower() for u in (payload.get('preserve_usernames') or [os.environ.get('SAL_ADMIN_USERNAME', 'admin')]) if str(u).strip()}

    # 1. Alte Demo-Nutzer und Demo-Fanpages sauber entfernen
    all_rows = User.query.all()
    for row in all_rows:
        uname = (row.username or '').lower()
        if uname in preserve_usernames:
            continue
        if uname in {demo_admin_user, demo_user_name} or uname.startswith('demo_') or uname.startswith('demopage_'):
            SuiteAccountLink.query.filter_by(social_user_id=row.id).delete()
            SuiteProfileSelection.query.filter_by(social_user_id=row.id).delete()
            PageMusicLink.query.filter_by(social_page_id=row.id).delete()
            db.session.delete(row)
    db.session.commit()

    # 2. Neue Demo-Konten, Fanpages und Beispiel-Beiträge anlegen
    seed_list = [
        {'username': demo_admin_user, 'password': demo_admin_pass, 'display_name': 'Demo Admin', 'is_admin': True, 'fanpage_name': 'SAL Demo Studio Official', 'category': 'Unternehmen / Marke', 'bio': 'Willkommen in der öffentlichen SAL Social Demo!'},
        {'username': demo_user_name, 'password': demo_user_pass, 'display_name': 'Demo Besucher', 'is_admin': False, 'fanpage_name': 'Demo Community Page', 'category': 'Community / Verein', 'bio': 'Beispiel-Fanpage zum Ausprobieren.'},
    ] + list(accounts)

    created_users = 0
    created_pages = 0
    created_posts = 0
    for item in seed_list:
        uname = re.sub(r'[^a-z0-9._-]', '_', str(item.get('username') or '').strip().lower())[:70]
        if not uname or uname in preserve_usernames:
            continue
        if User.query.filter(db.func.lower(User.username) == uname).first():
            continue
        pw = str(item.get('password') or demo_user_pass)
        dname = str(item.get('display_name') or item.get('channel_title') or uname).strip()[:95]
        nick = clean_nickname(uname)[:70]
        if User.query.filter(db.func.lower(User.nickname) == nick.lower()).first():
            nick = clean_nickname(f'{nick}_{secrets.token_hex(2)}')[:70]
        is_adm = bool(item.get('is_admin'))
        u = User(
            username=uname,
            nickname=nick,
            password_hash=generate_password_hash(pw),
            display_name=dname,
            bio=str(item.get('bio') or 'Automatisch erstelltes Demo-Profil.'),
            is_admin=is_adm,
            is_moderator=is_adm,
            is_verified=is_adm,
            status='active',
            profile_badges='DEMO,ADMIN' if is_adm else 'DEMO',
        )
        db.session.add(u)
        db.session.flush()
        created_users += 1

        # Beispiel-Beitrag für die Pinnwand
        post_text = str(item.get('sample_post') or f'Hallo zusammen! Ich bin {dname} in der SAL Suite Live-Demo.').strip()
        db.session.add(Post(user_id=u.id, content=post_text, visibility='public'))
        created_posts += 1

        # Zugehörige Demo-Fanpage anlegen
        fp_name = str(item.get('fanpage_name') or item.get('artist_name') or f'{dname} Official').strip()[:95]
        fp_uname = f'demopage_{re.sub(r"[^a-z0-9_]", "_", uname)}_{secrets.token_hex(2)}'[:75]
        fp_nick = clean_nickname(f'{nick}Official')[:70]
        if User.query.filter(db.func.lower(User.nickname) == fp_nick.lower()).first():
            fp_nick = clean_nickname(f'{fp_nick}_{secrets.token_hex(2)}')[:70]
        fp = User(
            username=fp_uname,
            nickname=fp_nick,
            password_hash=generate_password_hash(secrets.token_urlsafe(24)),
            display_name=fp_name,
            bio=str(item.get('bio') or f'Offizielle Demo-Fanpage von {dname}.'),
            is_verified=is_adm,
            status='active',
            profile_badges='DEMO,FANPAGE',
        )
        if hasattr(fp, 'is_page'):
            fp.is_page = True
        if hasattr(fp, 'owner_id'):
            fp.owner_id = u.id
        if hasattr(fp, 'page_category'):
            fp.page_category = str(item.get('category') or 'Künstler / Musiker')[:95]
        db.session.add(fp)
        created_pages += 1
    db.session.commit()
    return jsonify(ok=True, users=created_users, fanpages=created_pages, posts=created_posts)


@app.get('/internal/agency/fanpages')
def agency_fanpages():
    require_agency_fanpage_admin()
    pages = User.query.filter_by(is_page=True).order_by(User.display_name, User.id).all()
    links = {link.social_page_id: link.music_artist_id for link in PageMusicLink.query.all()}
    response = jsonify(pages=[{'id': page.id, 'name': page.display_name, 'nickname': page.nickname,
                               'music_artist_id': links.get(page.id)} for page in pages])
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/internal/agency/fanpage-link')
def agency_fanpage_link():
    require_agency_fanpage_admin()
    artist_id = request.form.get('music_artist_id', type=int)
    page_id = request.form.get('page_id', type=int)
    previous_id = request.form.get('previous_page_id', type=int)
    if not artist_id or artist_id < 1 or page_id is None or previous_id is None or page_id < 0 or previous_id < 0:
        return jsonify(error='Ungültige Fanpage-Zuordnung.'), 400
    if page_id:
        try:
            artists = music_artist_catalog()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('SAL-Music-Katalog konnte nicht geladen werden: %s', exc)
            return jsonify(error='SAL Music ist nicht erreichbar; die Zuordnung wurde nicht geändert.'), 503
        if not any(item['id'] == artist_id for item in artists):
            return jsonify(error='Das SAL-Music-Künstlerprofil wurde nicht gefunden.'), 404
    ids = sorted({value for value in (page_id, previous_id) if value})
    pages = User.query.filter(User.id.in_(ids), User.is_page.is_(True)).order_by(User.id).with_for_update().all()
    if len(pages) != len(ids):
        return jsonify(error='Die Fanpage wurde nicht gefunden.'), 404
    old_link = db.session.get(PageMusicLink, previous_id) if previous_id else None
    new_link = db.session.get(PageMusicLink, page_id) if page_id else None
    if previous_id and (not old_link or old_link.music_artist_id != artist_id):
        return jsonify(error='Die bisherige Zuordnung wurde zwischenzeitlich geändert. Bitte aktualisieren.'), 409
    if new_link and new_link.music_artist_id != artist_id:
        return jsonify(error='Diese Fanpage ist bereits mit einem anderen Music-Künstler verknüpft.'), 409
    if old_link and previous_id != page_id:
        db.session.delete(old_link)
    if page_id and not new_link:
        db.session.add(PageMusicLink(social_page_id=page_id, music_artist_id=artist_id))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(error='Die Fanpage-Zuordnung wurde zwischenzeitlich geändert. Bitte aktualisieren.'), 409
    return jsonify(ok=True)


@app.route("/sso/login")
def sso_login():
    params = {
        "client_id": get_setting("sso_client_id"), "response_type": "code",
        "scope": "openid profile email", "redirect_uri": url_for("sso_callback", _external=True)
    }
    return redirect(f"{get_setting('sso_auth_url')}?{urlencode(params)}")


@app.route("/sso/callback")
def sso_callback():
    code = request.args.get("code")
    if not code:
        return redirect(url_for("login"))
    try:
        token_resp = requests.post(get_setting("sso_token_url"), data={
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": url_for("sso_callback", _external=True),
            "client_id": get_setting("sso_client_id"), "client_secret": get_setting("sso_client_secret")
        }, timeout=8).json()
        uinfo = requests.get(get_setting("sso_userinfo_url"), headers={"Authorization": f"Bearer {token_resp.get('access_token')}"}, timeout=8).json()
        uname = (uinfo.get("preferred_username") or uinfo.get("email", "").split("@")[0]).lower()
        dname = uinfo.get("name") or uname
        u = User.query.filter_by(username=uname).first()
        if not u:
            u = User(username=uname, nickname=clean_nickname(uname), password_hash=generate_password_hash(uuid.uuid4().hex), display_name=dname)
            db.session.add(u)
            db.session.commit()
        session["user_id"] = u.id
        return redirect(url_for("profile_by_nick", nickname=u.nickname))
    except Exception as e:
        flash(f"SSO-Fehler: {e}")
        return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    sso_enforced, _ = _get_sso_policy()
    if sso_enforced:
        if os.environ.get("SAL_SUITE_SSO_SECRET"):
            return redirect(url_for("suite_login"), code=303)
        flash("Registrierung deaktiviert – Anmeldung nur über SAL Login (SSO) erlaubt.")
        return redirect(url_for("login"), code=303)
    if request.method == "POST":
        uname = request.form["username"].strip().lower()
        nick = clean_nickname(request.form["nickname"].strip())
        if User.query.filter_by(username=uname).first() or User.query.filter(db.func.lower(User.nickname) == nick.lower()).first():
            flash("Account-Name oder @Nickname ist bereits vergeben.")
            return redirect(url_for("register"))

        av_file, _ = save_upload(request.files.get("avatar"))
        pw_plain = request.form["password"]
        u = User(
            username=uname, nickname=nick,
            password_hash=generate_password_hash(pw_plain),
            display_name=request.form["display_name"].strip(),
            age=int(request.form["age"]), city=request.form["city"].strip(),
            plz_prefix=request.form["plz_prefix"].strip()[:2],
            looking_for=request.form["looking_for"].strip(),
            interests=request.form["interests"].strip(),
            bio=request.form["bio"].strip(), avatar=av_file
        )
        db.session.add(u)
        db.session.commit()
        session["user_id"] = u.id
        return redirect(url_for("profile_by_nick", nickname=u.nickname))

    return render_page("""
    <div class="card" style="max-width:600px; margin:0 auto;">
        <h2>Kostenlosen Account erstellen</h2>
        <form method="post" enctype="multipart/form-data" style="margin-top:1rem;">
            <div class="form-group"><label>Fester Account-Name (Login-ID) *</label><input name="username" required></div>
            <div class="form-group"><label>@Nickname für deine URL *</label><input name="nickname" required></div>
            <div class="form-group"><label>Angezeigter Spitzname *</label><input name="display_name" required></div>
            <div class="form-group"><label>Passwort *</label><input type="password" name="password" required></div>
            <div class="form-group"><label>Profilbild (optional)</label><input type="file" name="avatar" accept="image/*"></div>
            <div class="form-group"><label>Alter *</label><input type="number" name="age" min="18" max="99" required></div>
            <div class="form-group"><label>Stadt *</label><input name="city" value="Berlin" required></div>
            <div class="form-group"><label>PLZ (erste 2 Ziffern) *</label><input name="plz_prefix" maxlength="2" value="13" required></div>
            <div class="form-group"><label>Was suchst du? *</label><input name="looking_for" value="Echte Verbindung & Austausch" required></div>
            <div class="form-group"><label>Interessen (Komma-getrennt) *</label><input name="interests" placeholder="Musik, Natur, IT" required></div>
            <div class="form-group"><label>Über mich *</label><textarea name="bio" rows="3" required></textarea></div>
            <button type="submit" style="width:100%;">Registrieren</button>
        </form>
    </div>
    """)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("landing"))


# =========================================================
# ADMIN-PANEL V4 (MIT KATEGORIE-SEITENMENÜ LINKS)
# =========================================================
@app.post('/admin/page-music')
def admin_page_music():
    user = current_user()
    if not user or not user.is_admin:
        abort(403)
    token = session.get('admin_page_music_csrf', '')
    if not token or not hmac.compare_digest(token, request.form.get('csrf_token', '')):
        abort(403)
    page_id = request.form.get('page_id', type=int)
    page = User.query.filter_by(id=page_id, is_page=True).with_for_update().first() if page_id else None
    if not page or not page.is_page:
        abort(404)
    action = request.form.get('link_action')
    link = db.session.get(PageMusicLink, page.id)
    label_link = db.session.get(PageMusicLabelLink, page.id)
    if action in ('video_link', 'video_unlink'):
        video_link = db.session.get(PageVideoLink, page.id)
        if action == 'video_unlink':
            if video_link:
                db.session.delete(video_link)
        else:
            channel_id = request.form.get('channel_id', type=int)
            if not channel_id or channel_id < 1:
                abort(400)
            try:
                admin_video_profile(channel_id)
            except (requests.RequestException, ValueError, TypeError, KeyError):
                flash('SAL Videos: Kanal nicht gefunden oder nicht erreichbar. Keine Änderung.')
                return redirect(url_for('admin_panel', cat='pages'), code=303)
            if video_link:
                video_link.video_channel_id = channel_id
            else:
                db.session.add(PageVideoLink(social_page_id=page.id, video_channel_id=channel_id))
        db.session.commit()
        if action in ('link', 'video_link'):
            sync_page_images(page)
            sync_page_bio(page)
            db.session.commit()
        flash('SAL-Videos-Verknüpfung gespeichert.')
        return redirect(url_for('admin_panel', cat='pages'), code=303)
    if action == 'label_unlink':
        if label_link:
            db.session.delete(label_link)
        db.session.commit()
        flash('Label-Verknüpfung entfernt.')
        return redirect(url_for('admin_panel', cat='pages'), code=303)
    if action == 'label_link':
        label_id = request.form.get('label_id', type=int)
        try:
            labels = music_label_catalog()
        except (requests.RequestException, ValueError, KeyError, TypeError):
            flash('SAL Music ist nicht erreichbar. Die Label-Verknüpfung wurde nicht geändert.')
            return redirect(url_for('admin_panel', cat='pages'), code=303)
        if not label_id or not any(item['id'] == label_id for item in labels):
            abort(400)
        if not label_link:
            label_link = PageMusicLabelLink(social_page_id=page.id, music_label_id=label_id)
            db.session.add(label_link)
        else:
            label_link.music_label_id = label_id
        db.session.commit()
        flash('Fanpage mit SAL-Music-Label verbunden.')
        return redirect(url_for('admin_panel', cat='pages'), code=303)
    if action == 'unlink':
        if link:
            db.session.delete(link)
        db.session.commit()
        flash('Admin-Verknüpfung entfernt. Die Auswahl der Seiteninhaber gilt wieder.')
    elif action == 'link':
        if is_label_page(page):
            flash('Bitte für diese Label-Fanpage ein SAL-Music-Label auswählen.')
            return redirect(url_for('admin_panel', cat='pages'), code=303)
        artist_id = request.form.get('artist_id', type=int)
        try:
            artists = music_artist_catalog()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('SAL-Music-Katalog konnte nicht geladen werden: %s', exc)
            flash('SAL Music ist nicht erreichbar. Die Verknüpfung wurde nicht geändert.')
            return redirect(url_for('admin_panel', cat='pages'), code=303)
        if not artist_id or not any(item['id'] == artist_id for item in artists):
            abort(400)
        if not link:
            link = PageMusicLink(social_page_id=page.id, music_artist_id=artist_id)
            db.session.add(link)
        else:
            link.music_artist_id = artist_id
        db.session.commit()
        if action in ('link', 'video_link'):
            sync_page_images(page)
            sync_page_bio(page)
            db.session.commit()
        flash('Fanpage mit SAL Music verbunden.')
    else:
        abort(400)
    return redirect(url_for('admin_panel', cat='pages'), code=303)


@app.route("/admin", methods=["GET", "POST"])
def admin_panel():
    user = current_user()
    if not user or not user.is_admin:
        return redirect(url_for("index"))

    cat = request.args.get("cat", "general")

    if request.method == "POST":
        action = request.form.get("action")
        if action == "save_platform_links":
            if not secrets.compare_digest(request.form.get('csrf_token', ''), session.get('platform_links_csrf', '') or 'missing'):
                return 'Ungültiges CSRF-Token', 403
            values = {}
            for key in ('music_public_url', 'video_public_url', 'chat_public_url'):
                value = request.form.get(key, '').strip().rstrip('/')
                try:
                    parts = urlsplit(value)
                    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.path or parts.query or parts.fragment or any(c.isspace() or c in '<>"\\' for c in value) or len(value) > 500:
                        raise ValueError()
                    _ = parts.port
                except ValueError:
                    flash('Bitte gültige HTTPS-Hauptdomains ohne Pfad eingeben.')
                    return redirect(url_for('admin_panel', cat='platforms'))
                values[key] = value
            for key, value in values.items():
                set_setting(key, value)
            db.session.commit()
            flash('Plattform-Verknüpfungen gespeichert.')
        elif action == "save_settings":
            for key in DEFAULT_SETTINGS.keys():
                if key in request.form:
                    set_setting(key, request.form[key] if ("pass" in key or "secret" in key or "token" in key) else request.form[key].strip())
            logo_file, ltype = save_upload(request.files.get("logo_upload"))
            if logo_file and ltype == "image":
                set_setting("site_logo_img", logo_file)
            db.session.commit()
            flash("Einstellungen erfolgreich gespeichert!")
        elif action == "edit_user":
            u = db.session.get(User, int(request.form["uid"]))
            if u:
                u.nickname = clean_nickname(request.form["nickname"].strip())
                u.display_name = request.form["display_name"].strip()
                u.profile_badges = request.form.get("profile_badges", "").strip()
                u.is_verified = (request.form.get("is_verified") == "1")
                u.is_moderator = (request.form.get("is_moderator") == "1")
                u.is_admin = (request.form.get("is_admin") == "1")
                if request.form.get("new_password"):
                    u.password_hash = generate_password_hash(request.form["new_password"])
                db.session.commit()
                flash(f"Benutzer @{u.nickname} aktualisiert!")
        elif action == "create_user":
            uname = request.form["username"].strip().lower()
            nick = clean_nickname(request.form["nickname"].strip())
            if not User.query.filter_by(username=uname).first():
                db.session.add(User(
                    username=uname, nickname=nick,
                    password_hash=generate_password_hash(request.form["password"]),
                    display_name=request.form["display_name"].strip(),
                    is_verified=(request.form.get("is_verified") == "1"),
                    profile_badges=request.form.get("profile_badges", "")
                ))
                db.session.commit()
                flash("Benutzer angelegt!")
        return redirect(url_for("admin_panel", cat=cat))

    session.setdefault("platform_links_csrf", secrets.token_urlsafe(32))
    users = User.query.order_by(User.id.asc()).all()
    pages, page_links, music_artists, catalog_error = [], {}, [], None
    page_label_links, music_labels = {}, []
    label_page_ids, label_catalog_error = set(), None
    page_video_links = {}
    video_channels, video_catalog_error = [], None
    if cat == 'pages':
        pages = User.query.filter_by(is_page=True).order_by(User.display_name, User.id).all()
        label_page_ids = {page.id for page in pages if is_label_page(page)}
        page_links = {link.social_page_id: link.music_artist_id for link in PageMusicLink.query.all()}
        page_video_links = {link.social_page_id: link.video_channel_id for link in PageVideoLink.query.all()}
        page_label_links = {link.social_page_id: link.music_label_id for link in PageMusicLabelLink.query.all()}
        session.setdefault('admin_page_music_csrf', secrets.token_urlsafe(32))
        try:
            video_channels = video_channel_catalog()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('SAL-Videos-Katalog konnte nicht geladen werden: %s', exc)
            video_catalog_error = 'SAL Videos ist nicht erreichbar oder nicht eingerichtet. Entfernen bleibt möglich.' 
        try:
            music_artists = music_artist_catalog()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('SAL-Music-Katalog konnte nicht geladen werden: %s', exc)
            catalog_error = 'SAL Music ist nicht erreichbar oder nicht eingerichtet. Entfernen bleibt möglich.'
        try:
            music_labels = music_label_catalog()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            app.logger.warning('SAL-Music-Labelkatalog konnte nicht geladen werden: %s', exc)
            label_catalog_error = 'SAL Music: Labelkatalog konnte nicht geladen werden.'

    return render_page("""
    <h2 style="margin-bottom:1rem;">🛠️ Admin-Verwaltung V4</h2>
    <div class="split-layout">
        <!-- SEITENMENÜ LINKS -->
        <div class="side-nav">
            <a href="{{ url_for('admin_panel', cat='general') }}" class="{{ 'active' if cat == 'general' else '' }}">⚙️ Allgemein & Logo</a>
            <a href="{{ url_for('admin_panel', cat='landing') }}" class="{{ 'active' if cat == 'landing' else '' }}">🏠 Startseite anpassen</a>
            <a href="{{ url_for('admin_panel', cat='seo') }}" class="{{ 'active' if cat == 'seo' else '' }}">🔍 Meta, SEO & Social</a>
            <a href="{{ url_for('admin_panel', cat='donations') }}" class="{{ 'active' if cat == 'donations' else '' }}">☕ Footer, Impressum & Spenden</a>
            <a href="{{ url_for('admin_panel', cat='users') }}" class="{{ 'active' if cat == 'users' else '' }}">👥 Benutzer, Haken & Tags</a>
            <a href="{{ url_for('admin_panel', cat='pages') }}" class="{{ 'active' if cat == 'pages' else '' }}">🎵 Fanpages & SAL Music</a>
            <a href="{{ url_for('admin_panel', cat='platforms') }}" class="{{ 'active' if cat == 'platforms' else '' }}">🔗 Plattform-Verknüpfungen</a>
            <a href="{{ url_for('admin_panel', cat='mail') }}" class="{{ 'active' if cat == 'mail' else '' }}">📧 Mail-Server</a>
            <a href="{{ url_for('admin_panel', cat='sso') }}" class="{{ 'active' if cat == 'sso' else '' }}">🔐 Authentik SSO</a>
            <a href="{{ url_for('admin_modules_page') }}">🧩 Module &amp; Plugins</a>
        </div>

        <div>
            {% if cat == 'platforms' %}
            <div class="card"><h3>Plattform-Verknüpfungen</h3><form method="post"><input type="hidden" name="action" value="save_platform_links"><input type="hidden" name="csrf_token" value="{{ session.platform_links_csrf }}"><label>SAL Music – öffentliche URL<input type="url" name="music_public_url" required value="{{ cfg.music_public_url }}"></label><label>SAL Videos – öffentliche URL<input type="url" name="video_public_url" required value="{{ cfg.video_public_url }}"></label><label>SAL Chat – öffentliche URL<input type="url" name="chat_public_url" required value="{{ cfg.chat_public_url }}"></label><button>Speichern</button></form><p>Interne API-Adressen und Schlüssel bleiben in der Docker-Konfiguration.</p><a href="{{ cfg.music_public_url }}/login" target="_blank" rel="noopener">SAL Music öffnen</a> · <a href="{{ cfg.video_public_url }}/" target="_blank" rel="noopener">SAL Videos öffnen</a></div>
            {% elif cat == 'pages' %}
            <div class="card">
                <h3>🎵 Fanpages mit SAL Music und SAL Videos verbinden</h3>
                <p>Die Admin-Verknüpfung überlagert die Auswahl der Seiteninhaber. Nach dem Entfernen gilt deren gespeicherte Auswahl wieder. Ohne manuelle Video-Verknüpfung wird der zugehörige Video-Kanal automatisch verwendet.</p>
                {% if catalog_error %}<p role="status">{{ catalog_error }}</p>{% endif %}
                {% for page in pages %}
                <div style="padding:.8rem 0;border-bottom:1px solid var(--border);">
                    <strong>{{ page.display_name }} (@{{ page.nickname }})</strong>
                    {% if page.id in page_links %}<span> · Admin-Artist-ID: {{ page_links[page.id] }}</span>{% endif %}
                    {% if page.id not in label_page_ids and not catalog_error %}
                    <form method="post" action="{{ url_for('admin_page_music') }}" style="display:flex;gap:.5rem;flex-wrap:wrap;margin-top:.5rem;">
                        <input type="hidden" name="csrf_token" value="{{ session.admin_page_music_csrf }}">
                        <input type="hidden" name="page_id" value="{{ page.id }}">
                        <input type="hidden" name="link_action" value="link">
                        <label>SAL Music <select name="artist_id" required><option value="">Künstler auswählen</option>{% for artist in music_artists %}<option value="{{ artist.id }}" {% if page_links.get(page.id) == artist.id %}selected{% endif %}>{{ artist.name }} ({{ artist.id }})</option>{% endfor %}</select></label>
                        <button type="submit" class="btn-sm">Verbinden</button>
                    </form>
                    {% endif %}
                    {% if page.id in page_links %}
                    <form method="post" action="{{ url_for('admin_page_music') }}" style="margin-top:.5rem;">
                        <input type="hidden" name="csrf_token" value="{{ session.admin_page_music_csrf }}">
                        <input type="hidden" name="page_id" value="{{ page.id }}">
                        <input type="hidden" name="link_action" value="unlink">
                        <button type="submit" class="btn-sm">Admin-Verknüpfung entfernen</button>
                    </form>
                    {% endif %}
                    {% if label_catalog_error %}<p role="status">{{ label_catalog_error }}</p>{% else %}
                    <form method="post" action="{{ url_for('admin_page_music') }}" style="display:flex;gap:.5rem;flex-wrap:wrap;margin-top:.5rem;">
                        <input type="hidden" name="csrf_token" value="{{ session.admin_page_music_csrf }}">
                        <input type="hidden" name="page_id" value="{{ page.id }}">
                        <input type="hidden" name="link_action" value="label_link">
                        <label>{{ "SAL Music – Label" if page.id in label_page_ids else "SAL Music Label" }} <select name="label_id" required><option value="">{{ "Keine Labels verfügbar" if not music_labels else "Label auswählen" }}</option>{% for label in music_labels %}<option value="{{ label.id }}" {% if page_label_links.get(page.id) == label.id %}selected{% endif %}>{{ label.name }}</option>{% endfor %}</select></label>
                        <button type="submit" class="btn-sm">Label verbinden</button>
                    </form>{% endif %}
                    {% if page.id in page_label_links %}<form method="post" action="{{ url_for('admin_page_music') }}"><input type="hidden" name="csrf_token" value="{{ session.admin_page_music_csrf }}"><input type="hidden" name="page_id" value="{{ page.id }}"><input type="hidden" name="link_action" value="label_unlink"><button type="submit" class="btn-sm">Label-Verknüpfung entfernen</button></form>{% endif %}
                    {% if video_catalog_error %}<p role="status">{{ video_catalog_error }}</p>{% else %}
                    <form method="post" action="{{ url_for('admin_page_music') }}" style="display:flex;gap:.5rem;flex-wrap:wrap;align-items:end;margin-top:.75rem;">
                        <input type="hidden" name="csrf_token" value="{{ session.admin_page_music_csrf }}">
                        <input type="hidden" name="page_id" value="{{ page.id }}">
                        <input type="hidden" name="link_action" value="video_link">
                        <label>SAL Videos <select name="channel_id" required><option value="">Kanal auswählen</option>{% for channel in video_channels %}<option value="{{ channel.id }}" {% if page_video_links.get(page.id) == channel.id %}selected{% endif %}>{{ channel.title }} (@{{ channel.name }})</option>{% endfor %}</select></label>
                        <button type="submit" class="btn-sm">Video-Kanal verbinden</button>
                    </form>{% endif %}
                    {% if page.id in page_video_links %}<form method="post" action="{{ url_for('admin_page_music') }}"><input type="hidden" name="csrf_token" value="{{ session.admin_page_music_csrf }}"><input type="hidden" name="page_id" value="{{ page.id }}"><input type="hidden" name="link_action" value="video_unlink"><button type="submit" class="btn-sm">Video-Verknüpfung entfernen</button></form>{% endif %}
                </div>
                {% else %}<p>Keine Fanpages vorhanden.</p>{% endfor %}
            </div>
            {% elif cat == 'users' %}
            <div class="card">
                <h3>👥 Benutzer, Blauer Haken ✔️ & Banner-Tags (VIP, ARTIST, Musiker)</h3>
                <label>Benutzer suchen <input type="search" id="admin-user-filter" placeholder="Benutzername oder Anzeigename"></label>
                <div id="admin-user-list">
                {% for u in users %}
                <form method="post" data-search="{{ u.username }} {{ u.nickname }} {{ u.display_name }}" style="display:flex; gap:0.4rem; align-items:center; flex-wrap:wrap; padding:0.65rem 0; border-bottom:1px solid var(--border);">
                    <input type="hidden" name="action" value="edit_user">
                    <input type="hidden" name="uid" value="{{ u.id }}">
                    <span style="min-width:75px; font-size:0.8rem; color:var(--muted);">ID: {{ u.username }}</span>
                    <input name="nickname" value="{{ u.nickname }}" style="width:120px;" title="@Nickname">
                    <input name="display_name" value="{{ u.display_name }}" style="width:135px;" title="Spitzname">
                    <input name="profile_badges" value="{{ u.profile_badges }}" placeholder="VIP,ARTIST,Musiker" style="width:165px;" title="Max 3 Tags (Komma-getrennt)">
                    <select name="is_verified" style="width:115px;">
                        <option value="0" {% if not u.is_verified %}selected{% endif %}>Kein Haken</option>
                        <option value="1" {% if u.is_verified %}selected{% endif %}>✔️ Blauer Haken</option>
                    </select>
                    <select name="is_moderator" style="width:95px;">
                        <option value="0" {% if not u.is_moderator %}selected{% endif %}>User</option>
                        <option value="1" {% if u.is_moderator %}selected{% endif %}>⚖️ Mod</option>
                    </select>
                    <select name="is_admin" style="width:95px;">
                        <option value="0" {% if not u.is_admin %}selected{% endif %}>Kein Admin</option>
                        <option value="1" {% if u.is_admin %}selected{% endif %}>🛠️ Admin</option>
                    </select>
                    <input type="password" name="new_password" placeholder="Neues PW" style="width:110px;">
                    <button type="submit" class="btn-sm">Speichern</button>
                </form>
                {% endfor %}
                </div>
                <script>document.getElementById('admin-user-filter').addEventListener('input',function(){const q=this.value.toLocaleLowerCase();document.querySelectorAll('#admin-user-list form').forEach(row=>row.style.display=row.dataset.search.toLocaleLowerCase().includes(q)?'flex':'none');});</script>
            </div>
            {% else %}
            <form method="post" enctype="multipart/form-data" class="card">
                <input type="hidden" name="action" value="save_settings">

                {% if cat == 'general' %}
                    <h3>⚙️ Allgemeine Einstellungen & Logo</h3>
                    <div class="form-group" style="margin-top:1rem;">
                        <label>Plattform-Stil (Auswahl des Layouts & Vibes)</label>
                        <select name="platform_style">
                            <option value="community" {% if cfg.platform_style == 'community' %}selected{% endif %}>💜 Empathic Community Network (Social Network, Musik & Kultur)</option>
                            <option value="dating" {% if cfg.platform_style == 'dating' %}selected{% endif %}>❤️ Dating & Kennenlernen (Klassischer Partner-Vibe)</option>
                        </select>
                    </div>
                    <div class="form-group" style="margin-top:1rem;"><label>Seiten-Titel (Browser-Tab)</label><input name="site_title" value="{{ cfg.site_title }}"></div>
                    <div class="form-group"><label>Logo-Text im Header</label><input name="site_logo_text" value="{{ cfg.site_logo_text }}"></div>
                    <div class="form-group"><label>Logo-Bild hochladen (optional neben dem Text)</label><input type="file" name="logo_upload" accept="image/*"></div>
                    <div class="form-group"><label>Seiten-Beschreibung</label><textarea name="site_description" rows="3">{{ cfg.site_description }}</textarea></div>

                {% elif cat == 'landing' %}
                    <h3>🏠 Startseite anpassen (Warum ich diese Seite baue)</h3>
                    <div class="form-group" style="margin-top:1rem;"><label>Haupt-Überschrift (Hero)</label><input name="landing_hero_title" value="{{ cfg.landing_hero_title }}"></div>
                    <div class="form-group"><label>Untertitel</label><input name="landing_hero_sub" value="{{ cfg.landing_hero_sub }}"></div>
                    <div class="form-group"><label>Erklärungstext / Deine Geschichte auf der Startseite (HTML erlaubt)</label><textarea name="landing_story_html" rows="8">{{ cfg.landing_story_html }}</textarea></div>

                {% elif cat == 'seo' %}
                    <h3>🔍 Meta-Daten, SEO & Social Media Vorschau</h3>
                    <div class="form-group" style="margin-top:1rem;"><label>Meta Keywords</label><input name="meta_keywords" value="{{ cfg.meta_keywords }}"></div>
                    <div class="form-group"><label>Meta Author</label><input name="meta_author" value="{{ cfg.meta_author }}"></div>
                    <div class="form-group"><label>SEO Robots</label><input name="seo_robots" value="{{ cfg.seo_robots }}"></div>
                    <div class="form-group"><label>Canonical URL</label><input name="seo_canonical" value="{{ cfg.seo_canonical }}"></div>
                    <hr style="border-color:var(--border); margin:1rem 0;">
                    <div class="form-group"><label>Social Media (OpenGraph) Titel</label><input name="og_title" value="{{ cfg.og_title }}"></div>
                    <div class="form-group"><label>Social Media Beschreibung</label><input name="og_description" value="{{ cfg.og_description }}"></div>
                    <div class="form-group"><label>Social Media Vorschaubild URL (og:image)</label><input name="og_image" value="{{ cfg.og_image }}"></div>

                {% elif cat == 'donations' %}
                    <h3>☕ Footer, Impressum & Spenden-Links (PayPal & Shop)</h3>
                    <div class="form-group" style="margin-top:1rem;"><label>Footer HTML</label><input name="footer_html" value="{{ cfg.footer_html }}"></div>
                    <div class="form-group"><label>Footer Kaffee-/Spenden-Button Text</label><input name="donation_footer_text" value="{{ cfg.donation_footer_text }}"></div>
                    <div class="form-group"><label>Footer PayPal / Spenden-URL</label><input name="donation_paypal_url" value="{{ cfg.donation_paypal_url }}"></div>
                    <hr style="border-color:var(--border); margin:1rem 0;">
                    <div class="form-group"><label>Impressum HTML</label><textarea name="impressum_html" rows="5">{{ cfg.impressum_html }}</textarea></div>
                    <div class="form-group"><label>Impressum Shop-Spenden-Button Text</label><input name="donation_shop_text" value="{{ cfg.donation_shop_text }}"></div>
                    <div class="form-group"><label>Impressum Shop-Spenden-Link URL</label><input name="donation_shop_url" value="{{ cfg.donation_shop_url }}"></div>

                {% elif cat == 'mail' %}
                    <h3>📧 Mail-Server & Kontaktformular</h3>
                    <div class="grid" style="margin-top:1rem;">
                        <div class="form-group"><label>Mail-Versand aktiv?</label><select name="mail_enabled"><option value="1" {% if cfg.mail_enabled == '1' %}selected{% endif %}>Aktiv</option><option value="0" {% if cfg.mail_enabled == '0' %}selected{% endif %}>Aus</option></select></div>
                        <div class="form-group"><label>Modus</label><select name="mail_mode"><option value="local" {% if cfg.mail_mode == 'local' %}selected{% endif %}>Lokaler Mailer</option><option value="smtp" {% if cfg.mail_mode == 'smtp' %}selected{% endif %}>SMTP-Server</option></select></div>
                        <div class="form-group"><label>Empfänger (Kontaktformular)</label><input name="contact_recipient" value="{{ cfg.contact_recipient }}"></div>
                        <div class="form-group"><label>Absender</label><input name="smtp_sender" value="{{ cfg.smtp_sender }}"></div>
                        <div class="form-group"><label>SMTP Host</label><input name="smtp_host" value="{{ cfg.smtp_host }}"></div>
                        <div class="form-group"><label>SMTP Port</label><input name="smtp_port" value="{{ cfg.smtp_port }}"></div>
                        <div class="form-group"><label>SMTP User</label><input name="smtp_user" value="{{ cfg.smtp_user }}"></div>
                        <div class="form-group"><label>SMTP Passwort</label><input type="password" name="smtp_pass" value="{{ cfg.smtp_pass }}"></div>
                    </div>

                {% elif cat == 'sso' %}
                    <h3>🔐 Authentik SSO (SAL Login)</h3>
                    <div class="grid" style="margin-top:1rem;">
                        <div class="form-group"><label>SAL Login aktiv?</label><select name="sso_enabled"><option value="0" {% if cfg.sso_enabled == '0' %}selected{% endif %}>Aus</option><option value="1" {% if cfg.sso_enabled == '1' %}selected{% endif %}>✅ Aktiv</option></select></div>
                        <div class="form-group"><label>Button-Text</label><input name="sso_button_text" value="{{ cfg.sso_button_text }}"></div>
                        <div class="form-group"><label>Authorize URL</label><input name="sso_auth_url" value="{{ cfg.sso_auth_url }}"></div>
                        <div class="form-group"><label>Token URL</label><input name="sso_token_url" value="{{ cfg.sso_token_url }}"></div>
                        <div class="form-group"><label>Userinfo URL</label><input name="sso_userinfo_url" value="{{ cfg.sso_userinfo_url }}"></div>
                        <div class="form-group"><label>Client ID</label><input name="sso_client_id" value="{{ cfg.sso_client_id }}"></div>
                        <div class="form-group"><label>Client Secret</label><input type="password" name="sso_client_secret" value="{{ cfg.sso_client_secret }}"></div>
                    </div>
                {% endif %}

                <button type="submit" style="width:100%; margin-top:1rem;">💾 Einstellungen in dieser Kategorie speichern</button>
            </form>
            {% if cat == 'seo' %}
            <div style="margin-top:1.5rem;">{{ seo_suite_html|safe }}</div>
            {% endif %}
            {% endif %}
        </div>
    </div>
    """, cat=cat, users=users, pages=pages, page_links=page_links, seo_suite_html=(SOCIAL_SEO_HANDLE["render_embedded_admin"]() if cat == 'seo' and "SOCIAL_SEO_HANDLE" in globals() and SOCIAL_SEO_HANDLE else ""),
         music_artists=music_artists, music_labels=music_labels, label_page_ids=label_page_ids, label_catalog_error=label_catalog_error, video_channels=video_channels, video_catalog_error=video_catalog_error, page_video_links=page_video_links, page_label_links=page_label_links, catalog_error=catalog_error)


from v5_features import LiveStream
import v5_features
import v5_1_mobile_live
from module_manager import install_social_module_system
install_social_module_system(app, db, current_user, render_page)
from social_seo import install_social_seo
SOCIAL_SEO_HANDLE = install_social_seo(app, db, Setting, current_user)


# ==============================================================================
# SAL Suite - Lizenzgesteuerter Pflicht-Footer & Sicherheits-Wartungsmodus
# ==============================================================================
def _sal_read_suite_version(fallback: str = "2.0.0") -> str:
    from pathlib import Path as _Path
    for _p in ("/workspace/VERSION", "/app/VERSION"):
        try:
            _fp = _Path(_p)
            if _fp.is_file():
                _v = _fp.read_text(encoding="utf-8").strip().lstrip("vV")
                if _v:
                    return _v[:32]
        except Exception:
            continue
    return fallback


_SAL_FOOTER_CACHE = {"ts": 0.0, "show": True, "maint": False, "maint_msg": "", "min_ver": "", "html": (
    '<div class="sal-official-footer" style="margin-top:16px;padding:12px 16px;'
    'border-top:1px solid rgba(148,163,184,0.28);display:flex;flex-wrap:wrap;'
    'gap:12px 18px;align-items:center;justify-content:center;font-size:12.5px;color:#94a3b8">'
    f'<span>Powered by <strong>SAL Suite</strong> v{_sal_read_suite_version()}</span>'
    '<a href="https://github.com/xXSandro1994Xx/SAL-SUITE/" target="_blank" rel="noopener noreferrer" '
    'style="color:#60a5fa;font-weight:700;text-decoration:none">💻 GitHub (SAL-SUITE)</a>'
    '<a href="https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY" target="_blank" rel="noopener noreferrer" '
    'style="display:inline-flex;align-items:center;gap:5px;padding:5px 11px;border-radius:999px;'
    'background:#0070ba;color:#fff;font-weight:700;text-decoration:none">❤️ Spenden (PayPal)</a>'
    '</div>'
)}


def _sal_refresh_license_cache() -> dict:
    import time as _t, urllib.request as _ur, json as _j
    now = _t.monotonic()
    if now - _SAL_FOOTER_CACHE["ts"] > 60:
        _SAL_FOOTER_CACHE["ts"] = now
        try:
            with _ur.urlopen("http://suite:8081/internal/license/footer", timeout=1.5) as _r:
                _d = _j.loads(_r.read(16384))
                if isinstance(_d, dict):
                    _SAL_FOOTER_CACHE["show"] = bool(_d.get("show_footer", True))
                    _SAL_FOOTER_CACHE["maint"] = bool(_d.get("security_maintenance", False))
                    _SAL_FOOTER_CACHE["maint_msg"] = str(_d.get("security_message") or "")
                    _SAL_FOOTER_CACHE["min_ver"] = str(_d.get("min_safe_version") or "")
                    if _d.get("html"):
                        _SAL_FOOTER_CACHE["html"] = str(_d["html"])
        except Exception:
            pass
    return _SAL_FOOTER_CACHE


@app.before_request
def _sal_security_maintenance_before_request():
    st = _sal_refresh_license_cache()
    if st["maint"] and not request.path.startswith(("/internal/", "/static/")):
        from html import escape as _esc
        msg = _esc(st["maint_msg"] or "Aus Sicherheitsgründen ist diese veraltete Instanz im Wartungsmodus. Bitte ./update.sh ausführen.")
        return (
            f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Sicherheits-Wartungsmodus · SAL Suite</title></head>"
            f"<body style='font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px'>"
            f"<div style='max-width:520px;background:#1e293b;border:1px solid #f59e0b;border-radius:14px;padding:26px'>"
            f"<h1 style='margin-top:0;color:#fcd34d'>🛠️ Sicherheits-Wartungsmodus</h1><p>{msg}</p>"
            f"<p style='font-size:13px;color:#94a3b8'>Bitte führe <code>./update.sh</code> auf dem Server aus.</p></div></body></html>",
            503,
        )


@app.after_request
def _sal_official_footer_after_request(response):
    try:
        ctype = (response.content_type or "").lower()
        if response.status_code == 200 and "text/html" in ctype and not request.path.startswith("/internal/"):
            st = _sal_refresh_license_cache()
            footer_html = st["html"] if st["show"] else ""
            if footer_html:
                body = response.get_data(as_text=True)
                if "sal-official-footer" not in body and "</body>" in body.lower():
                    idx = body.lower().rfind("</body>")
                    response.set_data(body[:idx] + footer_html + body[idx:])
    except Exception:
        pass
    return response
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)


@app.route("/inbox")
def inbox():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    received_msgs = Message.query.filter_by(receiver_id=u.id).order_by(Message.id.desc()).all()
    return render_page("""
    <div class="card" style="max-width:750px; margin:0 auto;">
        <h2>✉️ Nachrichten-Postfach</h2>
        <p style="color:var(--muted); font-size:0.88rem; margin-bottom:1rem;">Übersicht aller eingegangenen Direktnachrichten.</p>
        {% for m in received_msgs %}
        <div style="padding:0.75rem; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center;">
            <div>
                <strong>{{ m.sender.display_name if m.sender else 'Unbekannt' }}</strong>: {{ m.content }}
                <div style="font-size:0.72rem; color:var(--muted);">{{ m.created_at }}</div>
            </div>
            <button class="btn btn-sm" onclick="openMiniChat({{ m.sender_id }}, '{{ m.sender.display_name if m.sender else 'Chat' }}', false)">Antworten</button>
        </div>
        {% else %}
        <p style="color:var(--muted);">Keine Nachrichten im Postfach.</p>
        {% endfor %}
    </div>
    """)


def _social_profile_cors_allowed(origin: str) -> bool:
    if not origin:
        return False
    try:
        p = urlsplit(origin)
    except ValueError:
        return False
    if p.scheme != "https" or not p.hostname:
        return False
    host = p.hostname.lower().rstrip(".")
    if host == "sal-sys.de" or host.endswith(".sal-sys.de"):
        return True
    for env_key in ("SAL_PUBLIC_URL", "SAL_MUSIC_PUBLIC_URL", "SAL_VIDEO_PUBLIC_URL", "SAL_SSO_URL", "CHAT_PUBLIC_URL"):
        val = (os.environ.get(env_key) or "").strip().rstrip("/")
        if val and origin.rstrip("/") == val:
            return True
    return False


@app.before_request
def _social_profile_cors_preflight():
    if request.method == "OPTIONS" and request.path in ("/api/profile/fanpage-choices", "/api/profile/fanpage-select"):
        origin = request.headers.get("Origin", "")
        if _social_profile_cors_allowed(origin):
            resp = app.make_response(("", 204))
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Requested-With, Accept"
            resp.headers["Vary"] = "Origin"
            return resp


@app.after_request
def _social_profile_cors_headers(response):
    if request.path in ("/api/profile/fanpage-choices", "/api/profile/fanpage-select"):
        origin = request.headers.get("Origin", "")
        if _social_profile_cors_allowed(origin):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Requested-With, Accept"
            response.headers.add("Vary", "Origin")
    return response


@app.post("/internal/sso/profile-sync")
def internal_sso_profile_sync():
    if not _check_sso_social_bearer():
        return jsonify(error="Unauthorized"), 401
    expected = (os.environ.get("SAL_SUITE_SSO_SECRET") or os.environ.get("SAL_SESSION_SECRET") or os.environ.get("SECRET_SALT") or "").strip()
    data = request.get_json(silent=True) or {}
    agency_uid = int(data.get("agency_user_id") or 0)
    if agency_uid < 1:
        return jsonify(error="Invalid user"), 422
    link = db.session.get(SuiteAccountLink, agency_uid)
    if not link:
        return jsonify(error="Account not linked yet"), 404
    u = db.session.get(User, link.social_user_id)
    if not u:
        return jsonify(error="User not found"), 404
    display_name = str(data.get("display_name") or "").strip()
    short_bio = str(data.get("short_bio") or "").strip()
    about_me = str(data.get("about_me") or "").strip()
    my_story = str(data.get("my_story") or "").strip()
    social_links = str(data.get("social_links") or "").strip()[:2000]
    if display_name:
        u.display_name = display_name[:80]
    bio_parts = [p for p in (short_bio, about_me) if p]
    if social_links:
        bio_parts.append("Social Media & Links:\n" + social_links)
    if bio_parts:
        u.bio = "\n\n".join(bio_parts)[:4000]
    if my_story:
        u.my_story = my_story[:8000]
    for field_key, attr in (("avatar_url", "avatar"), ("cover_url", "cover")):
        img_url = str(data.get(field_key) or "").strip()
        if img_url.startswith(("http://", "https://")):
            try:
                r = requests.get(img_url, headers={"Authorization": f"Bearer {expected}"}, timeout=6, verify=False)
                if r.status_code == 200 and r.content and len(r.content) <= 4 * 1024 * 1024:
                    ext = os.path.splitext(urlsplit(img_url).path)[1].lower()
                    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                        fname = f"sso_{attr}_{u.id}_{secrets.token_hex(8)}{ext}"
                        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
                        with open(os.path.join(app.config["UPLOAD_FOLDER"], fname), "wb") as f:
                            f.write(r.content)
                        setattr(u, attr, fname)
            except Exception:
                pass
    db.session.commit()
    return jsonify(ok=True, detail="Profil, Bio, Story & Bilder synchronisiert")
